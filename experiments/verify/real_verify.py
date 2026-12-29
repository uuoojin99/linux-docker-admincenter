"""0단계 실제 확인 (일반 계정으로 실행; run_real.sh 가 부른다).

중개 서비스(root)는 run_real.sh 가 띄운다. 이 스크립트는 도커 소켓에 닿지 않는다.
만드는 것은 모두 dacverify- 로 시작하고, 정리는 run_real.sh 가 한다.
"""
import argparse
import base64
import json
import os
import socket
import sys
import threading
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from waitress.server import create_server  # noqa: E402

from experiments.broker import client  # noqa: E402
from experiments.web import stackflow  # noqa: E402
from experiments.web.app import create_app  # noqa: E402

NAME = "dacverify-web"
URL = "http://127.0.0.1:18080/"
results = []


def check(label, ok, detail=""):
    results.append((label, bool(ok)))
    print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f" - {detail}" if detail else ""), flush=True)
    return ok


def http_get(url, timeout=3):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.read().decode()
    except OSError as e:
        return f"ERROR {e}"


def wait_http(text, limit=60):
    end = time.time() + limit
    body = ""
    while time.time() < end:
        body = http_get(URL)
        if text in body:
            return body
        time.sleep(1)
    return body


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sock", required=True)
    ap.add_argument("--stacks", required=True)
    a = ap.parse_args()
    sd = os.path.join(a.stacks, NAME)

    def call(action, params=None):
        return client.call(action, params, path=a.sock)

    # 0. 도커 소켓에 직접 닿을 수 없는지 (dac-web 과 같은 조건)
    try:
        s = socket.socket(socket.AF_UNIX)
        s.connect("/var/run/docker.sock")
        s.close()
        check("이 계정은 도커 소켓에 직접 접속할 수 없다", False, "접속됨: docker 그룹 확인 필요")
    except OSError as e:
        check("이 계정은 도커 소켓에 직접 접속할 수 없다", True, str(e))

    v = call("docker_engine.version")
    check("중개 서비스 경유 엔진 버전", v.get("ok"), json.dumps(v.get("data")))

    # 1. 정책: 실제 compose config 결과로 거부
    r = stackflow.deploy(sd, NAME, "compose.bad.yaml", sock=a.sock)
    check("금지 설정(privileged, 도커 소켓) 배포 거부", r.get("code") == "policy_denied",
          ",".join(sorted({x["code"] for x in r.get("detail") or []})))

    # 2. 배포 (펼친 결과 → 정책 → 저장 → 저장한 결과로 실행)
    t0 = time.time()
    r = stackflow.deploy(sd, NAME, "compose.yaml", sock=a.sock)
    check("배포", r.get("ok"), (r.get("detail") if not r.get("ok") else f"{time.time() - t0:.1f}s"))
    if not r.get("ok"):
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return finish()
    check("경고 표시(root 실행 등)", r["data"]["warnings"] is not None,
          ",".join(sorted({w["code"] for w in r["data"]["warnings"]})))
    body = wait_http("dacverify v1")
    check("배포 후 127.0.0.1:18080 응답 = v1", "dacverify v1" in body, body.strip()[:60])

    rows = call("docker_container.list")["data"]
    mine = [c for c in rows if c["stack"] == NAME]
    check("컨테이너에 dac.managed 표시", mine and all(c["managed"] for c in mine), str(mine))
    web = next((c["name"] for c in mine), None)

    # 3. 실시간 로그: 웹(waitress 32 스레드) → 중개 서비스 → 도커
    app = create_app(broker_sock=a.sock, heartbeat=2)
    srv = create_server(app, host="127.0.0.1", port=0, threads=32, clear_untrusted_proxy_headers=True)
    port = srv.socket.getsockname()[1]
    threading.Thread(target=srv.run, daemon=True).start()
    b = socket.create_connection(("127.0.0.1", port), timeout=10)
    b.sendall(f"GET /api/logs/{web}/stream?tail=0 HTTP/1.1\r\nHost: x\r\n\r\n".encode())
    buf = b""
    while b'"event": "start"' not in buf:
        buf += b.recv(65536)
    latencies = []
    for i in range(5):
        sent = time.time()
        http_get(URL + f"?dacverify-probe-{i}")
        while f"dacverify-probe-{i}".encode() not in buf:
            buf += b.recv(65536)
        latencies.append((time.time() - sent) * 1000)
    check("SSE 로그: 요청 5개가 모두 화면 쪽에 도착", True,
          "지연(ms) " + ", ".join(f"{x:.0f}" for x in latencies))
    b.close()
    ok = False
    for _ in range(50):
        if app.extensions["dac_stats"]["sse_open"] == 0:
            ok = True
            break
        time.sleep(0.1)
    check("브라우저 연결을 닫으면 웹 쪽 SSE 정리", ok)

    # 4. 터미널
    st = client.StreamCall("docker_exec.attach", {"container": web, "rows": 24, "cols": 80}, path=a.sock)
    it = st.events()
    ev = next(e for e in it if e)
    sid = ev.get("session")
    check("터미널 세션 열림", sid, ev.get("code", ""))
    out = b""
    if sid:
        call("docker_exec.input", {"session": sid, "data": base64.b64encode(b"echo dacverify-$((6*7))\n").decode()})
        end = time.time() + 5
        for e in it:
            if e and e.get("event") == "out":
                out += base64.b64decode(e["data"])
            if b"dacverify-42" in out or time.time() > end:
                break
        check("터미널 입력·출력 (echo 결과 42)", b"dacverify-42" in out)
    st.close()

    # 5. 업데이트: 새 파일로 다시 배포 → v2
    r = stackflow.deploy(sd, NAME, "compose.v2.yaml", sock=a.sock)
    check("업데이트 배포", r.get("ok"), r.get("code", ""))
    body = wait_http("dacverify v2")
    check("업데이트 후 응답 = v2", "dacverify v2" in body, body.strip()[:60])

    # 6. 삭제 (저장 데이터는 남김: run_real.sh 가 볼륨이 남았는지 확인)
    r = call("docker_stack.remove", {"name": NAME})
    check("삭제", r.get("ok"), r.get("code", ""))
    time.sleep(1)
    check("삭제 후 접속 안 됨", "ERROR" in http_get(URL))
    rows = call("docker_container.list")["data"]
    check("삭제 후 스택 컨테이너 없음", not [c for c in rows if c["stack"] == NAME])
    srv.close()
    return finish()


def finish():
    failed = [lbl for lbl, ok in results if not ok]
    print(f"\n결과: {len(results) - len(failed)}/{len(results)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
