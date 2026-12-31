"""시험용 가짜 도커 데몬 (유닉스 소켓 HTTP). 실제 시스템을 바꾸지 않는다."""
import http.server
import json
import os
import re
import socketserver
import struct
import threading
import time
import urllib.parse


def frame(kind, data):
    return struct.pack(">BxxxL", kind, len(data)) + data


class FakeDocker:
    def __init__(self, path, api="1.57", min_api="1.40"):
        self.path = path
        self.api = api
        self.min_api = min_api
        self.containers = {
            "web1": {"Id": "a" * 64, "Name": "/web1", "Config": {"Tty": False, "Image": "nginx:1.27"},
                     "HostConfig": {"Privileged": False, "NetworkMode": "bridge"}, "Mounts": [],
                     "State": {"Status": "running"}},
            "tty1": {"Id": "b" * 64, "Name": "/tty1", "Config": {"Tty": True, "Image": "alpine:3.20"},
                     "HostConfig": {}, "Mounts": [], "State": {"Status": "running"}},
            "priv1": {"Id": "c" * 64, "Name": "/priv1", "Config": {"Tty": False, "Image": "x:1"},
                      "HostConfig": {"Privileged": True}, "Mounts": [], "State": {"Status": "running"}},
        }
        self.log_streams_open = 0
        self.log_streams_closed = 0
        self.exec_sessions_closed = 0
        self.requests = []
        self.lock = threading.Lock()
        fake = self

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def address_string(self):
                return "unix"

            def _json(self, code, obj):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _body(self):
                n = int(self.headers.get("Content-Length") or 0)
                return json.loads(self.rfile.read(n)) if n else None

            def do_GET(self):
                with fake.lock:
                    fake.requests.append(("GET", self.path))
                if self.path == "/version":
                    return self._json(200, {"Version": "29.10.2", "ApiVersion": fake.api,
                                            "MinAPIVersion": fake.min_api})
                m = re.match(r"^/v(\d+\.\d+)(/.*?)(\?.*)?$", self.path)
                if not m:
                    return self._json(404, {"message": "page not found"})
                p = m.group(2)
                if self._extra("GET", p, m.group(3)):
                    return None
                if p == "/containers/json":
                    rows = [{"Id": c["Id"], "Names": [c["Name"]], "Image": c["Config"]["Image"],
                             "State": c["State"]["Status"], "Status": "Up", "Labels": {}}
                            for c in fake.containers.values()]
                    return self._json(200, rows)
                m2 = re.match(r"^/containers/([^/]+)/(json|logs)$", p)
                if m2:
                    c = fake.find(m2.group(1))
                    if not c:
                        return self._json(404, {"message": f"No such container: {m2.group(1)}"})
                    if m2.group(2) == "json":
                        return self._json(200, c)
                    return self._logs(c)
                return self._json(404, {"message": "page not found"})

            def _logs(self, c):
                tty = c["Config"]["Tty"]
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.docker.raw-stream" if tty
                                 else "application/vnd.docker.multiplexed-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                with fake.lock:
                    fake.log_streams_open += 1
                try:
                    if "_tlog" in c:   # 시각이 있는 로그: [(나노초, 1|2, 줄)]. 시험이 도중에 더할 수 있다
                        return self._timed(c, dict(urllib.parse.parse_qsl(self.path.partition("?")[2])))
                    if "_log" in c:   # 시험이 정한 로그
                        self.wfile.write(b"".join(x.encode() + b"\n" if tty else frame(2, x.encode() + b"\n") for x in c["_log"]))
                    elif tty:
                        self.wfile.write(b"tty line 1\ntty li")
                        self.wfile.write(b"ne 2\n")
                    else:
                        self.wfile.write(frame(1, b"out line 1\n") + frame(2, b"err line 1\n"))
                        # 한 줄이 두 프레임으로 나뉘는 경우
                        self.wfile.write(frame(1, b"out sp"))
                        self.wfile.write(frame(1, b"lit\n"))
                    self.wfile.flush()
                    i = 0
                    while "follow=0" not in self.path:   # 상대가 끊을 때까지 계속 보낸다
                        time.sleep(0.05)
                        i += 1
                        data = f"tick {i}\n".encode()
                        self.wfile.write(data if tty else frame(1, data))
                        self.wfile.flush()
                except OSError:
                    pass
                finally:
                    with fake.lock:
                        fake.log_streams_open -= 1
                        fake.log_streams_closed += 1

            def _timed(self, c, q):
                sec, _, nano = q.get("since", "0").partition(".")
                since = int(sec) * 10 ** 9 + int(nano or 0)
                rows = [r for r in list(c["_tlog"]) if r[0] >= since]
                sent = rows if q["tail"] == "all" else rows[len(rows) - min(len(rows), int(q["tail"])):]
                seen = len(c["_tlog"])
                while True:
                    for ns, kind, text in sent:
                        at = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ns // 10 ** 9)) + f".{ns % 10 ** 9:09d}Z " if q.get("timestamps") == "1" else ""
                        self.wfile.write(frame(kind, (at + text + "\n").encode()))
                    self.wfile.flush()
                    if q["follow"] == "0" or c["State"]["Status"] != "running":
                        return
                    time.sleep(.02)
                    self.connection.settimeout(.001)   # 상대가 끊었으면 그만둔다
                    try:
                        if self.connection.recv(1) == b"":
                            return
                    except TimeoutError:
                        pass
                    self.connection.settimeout(None)
                    sent, seen = c["_tlog"][seen:], len(c["_tlog"])

            def _extra(self, method, p, query):
                """하위 클래스의 handle() 이 (코드, 내용) 을 돌려주면 그것으로 답한다. 내용이 bytes 면 그대로 보낸다."""
                r = fake.handle(method, urllib.parse.unquote(p), dict(urllib.parse.parse_qsl((query or "")[1:])),
                                self._body() if method == "POST" and hasattr(fake, "stateful") else None)
                if r is None:
                    return False
                code, obj = r
                if code in (204, 304):
                    self.send_response(code)
                    self.end_headers()
                elif isinstance(obj, bytes):
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(obj)))
                    self.end_headers()
                    self.wfile.write(obj)
                else:
                    self._json(code, obj)
                return True

            def do_DELETE(self):
                with fake.lock:
                    fake.requests.append(("DELETE", self.path))
                m = re.match(r"^/v(\d+\.\d+)(/.*?)(\?.*)?$", self.path)
                if not (m and self._extra("DELETE", m.group(2), m.group(3))):
                    self._json(404, {"message": "page not found"})

            def do_POST(self):
                with fake.lock:
                    fake.requests.append(("POST", self.path))
                m = re.match(r"^/v(\d+\.\d+)(/.*?)(\?.*)?$", self.path)
                p = m.group(2) if m else ""
                if self._extra("POST", p, m.group(3) if m else ""):
                    return None
                m2 = re.match(r"^/containers/([^/]+)/exec$", p)
                if m2:
                    self._body()
                    if m2.group(1) not in fake.containers:
                        return self._json(404, {"message": "No such container"})
                    return self._json(201, {"Id": "e" * 64})
                if re.match(r"^/exec/[^/]+/resize$", p):
                    self.send_response(200)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return None
                if re.match(r"^/exec/[^/]+/start$", p):
                    self._body()
                    self.wfile.write(b"HTTP/1.1 101 UPGRADED\r\nContent-Type: application/vnd.docker.raw-stream"
                                     b"\r\nConnection: Upgrade\r\nUpgrade: tcp\r\n\r\n$ ")
                    self.wfile.flush()
                    self.close_connection = True
                    try:
                        while True:
                            data = self.connection.recv(4096)
                            if not data:
                                break
                            self.connection.sendall(b"echo:" + data)
                    except OSError:
                        pass
                    with fake.lock:
                        fake.exec_sessions_closed += 1
                    return None
                return self._json(404, {"message": "page not found"})

        class S(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
            daemon_threads = True
            request_queue_size = 64

        if os.path.exists(path):
            os.unlink(path)
        self.server = S(path, H)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05},
                                       daemon=True)

    def find(self, ref):
        return self.containers.get(ref) or next((c for c in self.containers.values() if c["Id"] == ref), None)

    def handle(self, method, path, query, body):
        return None

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


def wait_until(fn, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.02)
    return fn()
