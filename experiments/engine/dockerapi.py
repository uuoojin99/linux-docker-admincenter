"""도커 Engine API 클라이언트 (표준 라이브러리만, 유닉스 소켓).

- 접속할 때 /version 으로 서버 API 버전을 확인하고, 1.44 미만이면 거부한다.
- 로그는 follow 스트림을 읽는다. TTY 가 없는 컨테이너는 8바이트 머리말이 붙은 다중 스트림이다.
- exec 는 HTTP 업그레이드(hijack) 후 원시 소켓으로 입출력한다.
"""
import http.client
import json
import socket
import struct
import urllib.parse

MIN_API = (1, 44)
CLIENT_MAX_API = (1, 44)   # 0단계는 최소 버전으로 고정해 말한다. 서버가 더 낮으면 거부.
DEFAULT_SOCK = "/var/run/docker.sock"


class DockerError(Exception):
    def __init__(self, status, message):
        super().__init__(f"{status}: {message}")
        self.status = status
        self.message = message


def _ver(s):
    a, b = str(s).split(".")[:2]
    return int(a), int(b)


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout=None):
        super().__init__("localhost", timeout=timeout)
        self.unix_path = path

    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        if self.timeout is not None:
            s.settimeout(self.timeout)
        s.connect(self.unix_path)
        self.sock = s


class Stream:
    """끝없는 응답 스트림. close() 는 다른 스레드에서 불러도 읽기를 깨운다."""

    def __init__(self, conn, resp):
        self.conn = conn
        self.resp = resp
        self.closed = False

    def read1(self, n=65536):
        return self.resp.read1(n)

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.conn.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.conn.close()
        except OSError:
            pass


class Docker:
    def __init__(self, sock=DEFAULT_SOCK, timeout=30):
        self.sock = sock
        self.timeout = timeout
        self.api = None

    # ---------- 기본 요청 ----------
    def _conn(self, timeout="default"):
        return UnixHTTPConnection(self.sock, timeout=self.timeout if timeout == "default" else timeout)

    def _path(self, path, query=None, versioned=True):
        if versioned:
            if self.api is None:
                self.negotiate()
            path = f"/v{self.api[0]}.{self.api[1]}{path}"
        if query:
            path += "?" + urllib.parse.urlencode(query)
        return path

    def request(self, method, path, *, query=None, body=None, versioned=True):
        conn = self._conn()
        try:
            headers = {"Host": "docker"}
            data = None
            if body is not None:
                data = json.dumps(body).encode()
                headers["Content-Type"] = "application/json"
            conn.request(method, self._path(path, query, versioned), body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
        finally:
            conn.close()
        if resp.status >= 400:
            try:
                msg = json.loads(raw).get("message", "")
            except ValueError:
                msg = raw.decode(errors="replace")
            raise DockerError(resp.status, msg)
        if not raw:
            return None
        if resp.getheader("Content-Type", "").startswith("application/json"):
            return json.loads(raw)
        return raw

    def negotiate(self):
        info = self.request("GET", "/version", versioned=False)
        server = _ver(info.get("ApiVersion", "0.0"))
        server_min = _ver(info.get("MinAPIVersion", "0.0"))
        use = min(server, CLIENT_MAX_API)
        if use < MIN_API or use < server_min:
            raise DockerError(0, f"unsupported API version: server {server} (min {server_min}), need >= {MIN_API}")
        self.api = use
        return {"engine": info.get("Version"), "api_server": info.get("ApiVersion"),
                "api_min": info.get("MinAPIVersion"), "api_used": f"{use[0]}.{use[1]}"}

    # ---------- 조회 ----------
    def containers(self, all=True):
        return self.request("GET", "/containers/json", query={"all": "1" if all else "0"})

    def inspect(self, ref):
        return self.request("GET", f"/containers/{urllib.parse.quote(ref, safe='')}/json")

    # ---------- 로그 ----------
    def logs_stream(self, ref, *, tail=100, follow=True):
        info = self.inspect(ref)
        tty = bool((info.get("Config") or {}).get("Tty"))
        conn = self._conn(timeout=None)
        q = {"stdout": "1", "stderr": "1", "follow": "1" if follow else "0", "tail": str(tail)}
        conn.request("GET", self._path(f"/containers/{urllib.parse.quote(ref, safe='')}/logs", q),
                     headers={"Host": "docker"})
        resp = conn.getresponse()
        if resp.status >= 400:
            raw = resp.read()
            conn.close()
            try:
                msg = json.loads(raw).get("message", "")
            except ValueError:
                msg = raw.decode(errors="replace")
            raise DockerError(resp.status, msg)
        return Stream(conn, resp), tty

    @staticmethod
    def iter_log_lines(stream, tty):
        """(이름, 줄) 을 낸다. 이름은 stdout/stderr. 스트림이 닫히면 끝난다."""
        buf = {"stdout": b"", "stderr": b""}
        pending = b""
        while True:
            try:
                chunk = stream.read1(65536)
            except (OSError, ValueError, http.client.HTTPException):
                chunk = b""
            if not chunk:
                break
            if tty:
                frames = [("stdout", chunk)]
            else:
                pending += chunk
                frames = []
                while len(pending) >= 8:
                    kind, size = struct.unpack(">BxxxL", pending[:8])
                    if len(pending) < 8 + size:
                        break
                    frames.append(("stderr" if kind == 2 else "stdout", pending[8:8 + size]))
                    pending = pending[8 + size:]
            for name, data in frames:
                buf[name] += data
                *lines, buf[name] = buf[name].split(b"\n")
                for ln in lines:
                    yield name, ln.decode("utf-8", errors="replace")
        for name, rest in buf.items():
            if rest:
                yield name, rest.decode("utf-8", errors="replace")

    # ---------- exec (터미널) ----------
    def exec_create(self, ref, cmd):
        body = {"AttachStdin": True, "AttachStdout": True, "AttachStderr": True, "Tty": True,
                "Cmd": list(cmd), "Env": ["TERM=xterm-256color"]}
        return self.request("POST", f"/containers/{urllib.parse.quote(ref, safe='')}/exec", body=body)["Id"]

    def exec_start_hijack(self, exec_id):
        """업그레이드된 원시 소켓과, 머리말 뒤에 이미 받은 바이트를 돌려준다."""
        body = json.dumps({"Detach": False, "Tty": True}).encode()
        path = self._path(f"/exec/{urllib.parse.quote(exec_id, safe='')}/start")
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self.sock)
        req = (f"POST {path} HTTP/1.1\r\nHost: docker\r\nContent-Type: application/json\r\n"
               f"Connection: Upgrade\r\nUpgrade: tcp\r\nContent-Length: {len(body)}\r\n\r\n").encode() + body
        s.sendall(req)
        head = b""
        while b"\r\n\r\n" not in head:
            part = s.recv(4096)
            if not part:
                s.close()
                raise DockerError(0, "exec start: connection closed")
            head += part
            if len(head) > 65536:
                s.close()
                raise DockerError(0, "exec start: header too large")
        header, rest = head.split(b"\r\n\r\n", 1)
        status_line = header.split(b"\r\n", 1)[0].decode(errors="replace")
        parts = status_line.split(" ", 2)
        code = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        if code not in (101, 200):
            s.close()
            raise DockerError(code, status_line)
        s.settimeout(None)
        return s, rest

    def exec_resize(self, exec_id, rows, cols):
        self.request("POST", f"/exec/{urllib.parse.quote(exec_id, safe='')}/resize",
                     query={"h": str(rows), "w": str(cols)})
