"""웹(dac-web)이 중개 서비스를 부르는 쪽. 표준 라이브러리만 사용."""
import json
import socket

DEFAULT_SOCK = "/run/dac/broker.sock"


class BrokerUnavailable(Exception):
    pass


def _connect(path, timeout):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(path)
    except OSError as e:
        s.close()
        raise BrokerUnavailable(str(e)) from None
    return s


def call(action, params=None, *, path=DEFAULT_SOCK, timeout=660):
    s = _connect(path, timeout)
    try:
        try:
            s.sendall((json.dumps({"action": action, "params": params or {}}) + "\n").encode())
        except (BrokenPipeError, ConnectionResetError):
            pass   # 중개 서비스가 먼저 거부하고 닫음: 보낸 이유를 읽는다
        f = s.makefile("rb")
        line = f.readline()
    finally:
        s.close()
    if not line:
        raise BrokerUnavailable("no response")
    return json.loads(line)


class StreamCall:
    """스트림 작업. events() 는 이벤트 dict 를, idle 초 동안 아무것도 없으면 None 을 낸다."""

    def __init__(self, action, params=None, *, path=DEFAULT_SOCK, idle=15):
        self.sock = _connect(path, 10)
        self.sock.sendall((json.dumps({"action": action, "params": params or {}}) + "\n").encode())
        self.sock.settimeout(idle)
        self.buf = b""
        self.closed = False

    def events(self):
        while not self.closed:
            while b"\n" in self.buf:
                line, self.buf = self.buf.split(b"\n", 1)
                ev = json.loads(line)
                yield ev
                if ev.get("event") in ("end", "error") or ev.get("ok") is False:
                    return
            try:
                part = self.sock.recv(65536)
            except socket.timeout:
                yield None
                continue
            except OSError:
                return
            if not part:
                return
            self.buf += part

    def close(self):
        if not self.closed:
            self.closed = True
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self.sock.close()
