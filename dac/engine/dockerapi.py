"""도커 Engine API 클라이언트 (표준 라이브러리만, 유닉스 소켓).

- 접속할 때 /version 으로 서버 API 버전을 확인하고, 1.44 미만이면 거부한다.
- 로그는 follow 스트림을 읽는다. TTY 가 없는 컨테이너는 8바이트 머리말이 붙은 다중 스트림이다.
- 도커에 닿지 못하면 DockerUnavailable (설치되지 않았거나 멈춤).
"""
import http.client
import json
import socket
import struct
import urllib.parse

MIN_API = (1, 44)
CLIENT_MAX_API = (1, 44)   # 시험한 버전으로 고정해 말한다. 서버가 더 낮으면 거부.
DEFAULT_SOCK = "/var/run/docker.sock"


class DockerError(Exception):
    def __init__(self, status, message):
        super().__init__(f"{status}: {message}")
        self.status = status
        self.message = message


class DockerUnavailable(DockerError):
    """도커에 연결하지 못함. reason: not_found(소켓 없음) | stopped | denied"""

    def __init__(self, exc):
        super().__init__(0, str(exc))
        self.reason = ("not_found" if isinstance(exc, FileNotFoundError)
                       else "denied" if isinstance(exc, PermissionError) else "stopped")


def _ver(s):
    try:
        a, b = str(s).split(".")[:2]
        return int(a), int(b)
    except ValueError:
        return 0, 0


def _message(raw):
    """오류 응답의 본문 → 도커가 준 문구"""
    try:
        return json.loads(raw).get("message", "")
    except (ValueError, AttributeError):
        return raw.decode(errors="replace")


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout=None):
        super().__init__("localhost", timeout=timeout)
        self.unix_path = path

    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        if self.timeout is not None:
            s.settimeout(self.timeout)
        try:
            s.connect(self.unix_path)
        except OSError as e:
            s.close()
            raise DockerUnavailable(e) from None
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
        except (OSError, AttributeError):   # 응답이 Connection: close 면 sock 이 이미 없다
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

    def request(self, method, path, *, query=None, body=None, versioned=True, timeout="default"):
        conn = self._conn(timeout)
        try:
            headers = {"Host": "docker"}
            data = None
            if body is not None:
                data = json.dumps(body).encode()
                headers["Content-Type"] = "application/json"
            conn.request(method, self._path(path, query, versioned), body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
        except (OSError, http.client.HTTPException) as e:
            raise DockerUnavailable(e) from None
        finally:
            conn.close()
        if resp.status >= 400:
            raise DockerError(resp.status, _message(raw))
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

    def info(self):
        return self.request("GET", "/info")

    def start(self, ref):
        self.container_post(ref, "start")

    # ---------- 컨테이너 ----------
    def container_post(self, ref, op, query=None, body=None):
        """op 는 코드에 적힌 것만 온다 (container_actions.py). 멈추는 데 시간이 걸릴 수 있어 넉넉히 기다린다."""
        return self.request("POST", f"/containers/{urllib.parse.quote(ref, safe='')}/{op}", query=query, body=body,
                            timeout=max(self.timeout, 75))

    def container_create(self, name, body):
        return self.request("POST", "/containers/create", query={"name": name}, body=body)

    def container_delete(self, ref):
        self.request("DELETE", f"/containers/{urllib.parse.quote(ref, safe='')}", query={"v": "0", "force": "0"})

    def networks(self):
        return self.request("GET", "/networks")

    def volumes(self):
        return self.request("GET", "/volumes").get("Volumes") or []

    def disk_usage(self):
        return self.request("GET", "/system/df", timeout=80)

    def delete(self, kind, ref, query=None):
        """kind: networks | volumes"""
        self.request("DELETE", f"/{kind}/{urllib.parse.quote(ref, safe='')}", query=query)

    def volume(self, name):
        return self.request("GET", f"/volumes/{urllib.parse.quote(name, safe='')}")

    # ---------- 이미지 (이름은 params.is_image 를 통과한 것) ----------
    def images(self):
        return self.request("GET", "/images/json")

    def image(self, ref):
        return self.request("GET", f"/images/{urllib.parse.quote(ref, safe='/:@')}/json")

    def image_history(self, ref):
        return self.request("GET", f"/images/{urllib.parse.quote(ref, safe='/:@')}/history")

    def image_tag(self, ref, repo, tag):
        self.request("POST", f"/images/{urllib.parse.quote(ref, safe='/:@')}/tag", query={"repo": repo, "tag": tag})

    def image_delete(self, ref):
        self.request("DELETE", f"/images/{urllib.parse.quote(ref, safe='/:@')}", query={"force": "0", "noprune": "0"})

    def distribution(self, ref):
        return self.request("GET", f"/distribution/{urllib.parse.quote(ref, safe='/:@')}/json")

    def stats(self, ref):
        """지금 값 한 번. one-shot 이면 도커가 1초 동안 기다리지 않는다."""
        return self.request("GET", f"/containers/{urllib.parse.quote(ref, safe='')}/stats", query={"stream": "0", "one-shot": "1"}, timeout=5)

    def events(self, since, names):
        """컨테이너 이벤트를 계속 낸다. 연결이 끊기면 끝난다."""
        conn = self._conn(timeout=None)
        try:
            q = {"since": f"{since:.9f}", "filters": json.dumps({"type": ["container"], "event": list(names)})}
            conn.request("GET", self._path("/events", q), headers={"Host": "docker"})
            resp = conn.getresponse()
            if resp.status >= 400:
                raise DockerError(resp.status, _message(resp.read()))
            for line in resp:
                if line.strip():
                    yield json.loads(line)
        except (OSError, http.client.HTTPException, ValueError) as e:
            raise DockerUnavailable(e) from None
        finally:
            conn.close()

    def pull(self, name, tag):
        """진행 상황(JSON 한 줄씩)을 낸다. 5분 동안 아무 소식이 없으면 실패로 본다."""
        conn = self._conn(timeout=300)
        try:
            conn.request("POST", self._path("/images/create", {"fromImage": name, "tag": tag}), headers={"Host": "docker"})
            resp = conn.getresponse()
            if resp.status >= 400:
                raise DockerError(resp.status, _message(resp.read()))
            for line in resp:
                if line.strip():
                    yield json.loads(line)
        except (OSError, http.client.HTTPException, ValueError) as e:
            raise DockerUnavailable(e) from None
        finally:
            conn.close()

    def save(self, ref, out, limit):
        """이미지를 파일로 내보낸다 (docker save). limit 바이트를 넘으면 그만둔다."""
        conn = self._conn(timeout=300)
        try:
            conn.request("GET", self._path(f"/images/{urllib.parse.quote(ref, safe=':')}/get"), headers={"Host": "docker"})
            resp = conn.getresponse()
            if resp.status >= 400:
                raise DockerError(resp.status, _message(resp.read()))
            while True:
                part = resp.read(2 ** 20)
                if not part:
                    return
                limit -= len(part)
                if limit < 0:
                    raise DockerError(0, "image too large")
                out.write(part)
        except http.client.HTTPException as e:
            raise DockerUnavailable(e) from None
        finally:
            conn.close()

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
            raise DockerError(resp.status, _message(raw))
        return Stream(conn, resp), tty

    @staticmethod
    def iter_log_lines(stream, tty):
        """(이름, 줄) 을 낸다. 이름은 stdout/stderr. 스트림이 닫히면 끝난다."""
        buf = {"stdout": b"", "stderr": b""}
        pending = b""
        while True:
            try:
                chunk = stream.read1(65536)
            except (OSError, ValueError, AttributeError, http.client.HTTPException):
                chunk = b""   # 읽는 중에 다른 스레드가 닫으면 http.client 가 AttributeError 를 낸다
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
