"""0단계 웹 시제품: SSE 실시간 로그와 터미널 (Flask + waitress).

도커 소켓에 닿지 않는다. 모든 도커 작업은 중개 서비스(broker)를 거친다.
실행: python3 -m experiments.web.app   (root 로는 실행하지 않는다)
"""
import base64
import json
import os
import sys
import threading
import time

from flask import Flask, Response, jsonify, render_template, request, send_from_directory

from experiments.broker import client

HERE = os.path.dirname(os.path.abspath(__file__))
MOCKUP = os.path.join(os.path.dirname(HERE), "mockup")
MAX_SSE = 12
THREADS = 32

CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "object-src 'none'; frame-ancestors 'none'; form-action 'self'; report-uri /api/csp-report")


def create_app(broker_sock=None, heartbeat=15.0, max_sse=MAX_SSE):
    app = Flask(__name__, template_folder=os.path.join(HERE, "templates"),
                static_folder=os.path.join(HERE, "static"))
    app.config["BROKER_SOCK"] = broker_sock or os.environ.get("DAC_BROKER_SOCK", client.DEFAULT_SOCK)
    app.config["HEARTBEAT"] = heartbeat
    slots = threading.BoundedSemaphore(max_sse)
    stats = {"sse_open": 0, "sse_closed": 0, "csp_reports": [], "selftest": []}
    lock = threading.Lock()
    app.extensions["dac_stats"] = stats

    def bump(key, d):
        with lock:
            stats[key] += d

    @app.after_request
    def headers(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "same-origin"
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["Content-Security-Policy"] = CSP
        return resp

    def require_post_header():
        # 0단계: CSRF 대신 사용자 정의 헤더 (다른 출처에서는 사전 요청 없이 보낼 수 없음). 1단계에서 LAC CSRF 로 바꾼다.
        return request.headers.get("X-DAC") == "1"

    def broker_call(action, params=None):
        try:
            return client.call(action, params, path=app.config["BROKER_SOCK"])
        except client.BrokerUnavailable as e:
            return {"ok": False, "code": "broker_unavailable", "detail": str(e)}

    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/logs")
    def logs_page():
        return render_template("logs.html")

    @app.get("/terminal")
    def terminal_page():
        return render_template("terminal.html")

    @app.get("/mockup/")
    @app.get("/mockup/<path:name>")
    def mockup(name="index.html"):
        return send_from_directory(MOCKUP, name)

    @app.get("/api/containers")
    def containers():
        return jsonify(broker_call("docker_container.list"))

    @app.get("/api/version")
    def version():
        return jsonify(broker_call("docker_engine.version"))

    def sse(action, params):
        if not slots.acquire(blocking=False):
            return jsonify({"ok": False, "code": "too_many_streams", "detail": MAX_SSE}), 503
        try:
            st = client.StreamCall(action, params, path=app.config["BROKER_SOCK"], idle=app.config["HEARTBEAT"])
        except client.BrokerUnavailable as e:
            slots.release()
            return jsonify({"ok": False, "code": "broker_unavailable", "detail": str(e)}), 503
        bump("sse_open", 1)

        def gen():
            try:
                yield "retry: 3000\n\n"
                for ev in st.events():
                    if ev is None:
                        yield ": ping\n\n"   # 끊긴 브라우저를 알아채기 위한 빈 줄
                        continue
                    if "t" not in ev:
                        ev["t"] = time.time()
                    yield "data: " + json.dumps(ev, ensure_ascii=False) + "\n\n"
                yield 'data: {"event": "closed"}\n\n'
            finally:
                st.close()
                slots.release()
                bump("sse_open", -1)
                bump("sse_closed", 1)

        return Response(gen(), mimetype="text/event-stream",
                        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.get("/api/logs/<container>/stream")
    def logs_stream(container):
        tail = request.args.get("tail", "100")
        return sse("docker_container.logs", {"container": container, "tail": int(tail) if tail.isdigit() else -1})

    @app.get("/api/term/<container>/stream")
    def term_stream(container):
        def num(key, d):
            v = request.args.get(key, str(d))
            return int(v) if v.isdigit() else -1
        return sse("docker_exec.attach", {"container": container, "rows": num("rows", 24), "cols": num("cols", 80)})

    @app.post("/api/term/input")
    def term_input():
        if not require_post_header():
            return jsonify({"ok": False, "code": "csrf"}), 403
        body = request.get_json(silent=True) or {}
        return jsonify(broker_call("docker_exec.input", {"session": body.get("session"), "data": body.get("data")}))

    @app.post("/api/term/resize")
    def term_resize():
        if not require_post_header():
            return jsonify({"ok": False, "code": "csrf"}), 403
        body = request.get_json(silent=True) or {}
        return jsonify(broker_call("docker_exec.resize", {"session": body.get("session"),
                                                          "rows": body.get("rows"), "cols": body.get("cols")}))

    # ---- 0단계 확인용: 브라우저가 보낸 CSP 위반과 자체 점검 결과 ----
    @app.post("/api/csp-report")
    def csp_report():
        raw = request.get_data(as_text=True)[:4000]
        with lock:
            stats["csp_reports"] = (stats["csp_reports"] + [raw])[-50:]
        return "", 204

    @app.post("/api/selftest")
    def selftest_post():
        if not require_post_header():
            return jsonify({"ok": False, "code": "csrf"}), 403
        with lock:
            stats["selftest"] = (stats["selftest"] + [request.get_json(silent=True)])[-20:]
        return jsonify({"ok": True})

    @app.get("/api/selftest")
    def selftest_get():
        with lock:
            return jsonify({"ok": True, "data": {k: stats[k] for k in stats}})

    return app


def main():
    if os.geteuid() == 0:
        print("dac-web: root 로 실행하지 않습니다", file=sys.stderr)
        return 2
    from waitress import serve
    port = int(os.environ.get("DAC_PORT", "5100"))
    serve(create_app(), host="127.0.0.1", port=port, threads=THREADS, ident="dac",
          clear_untrusted_proxy_headers=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
