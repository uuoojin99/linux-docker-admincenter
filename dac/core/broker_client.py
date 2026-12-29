"""웹(dac-web)이 중개 서비스를 부르는 쪽. 표준 라이브러리만 사용. 변경은 dac.core.ops.perform() 을 거친다."""
import json
import os
import socket

DEFAULT_SOCK = "/run/dac/broker.sock"


def default_path():
    return os.environ.get("DAC_BROKER_SOCK") or DEFAULT_SOCK


def _line(action, params, actor):
    req = {"action": action, "params": params or {}}
    if actor:
        req["actor"] = actor
    return (json.dumps(req) + "\n").encode()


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


def call(action, params=None, *, actor=None, path=None, timeout=90):
    s = _connect(path or default_path(), timeout)
    try:
        try:
            s.sendall(_line(action, params, actor))
        except (BrokenPipeError, ConnectionResetError):
            pass   # 중개 서비스가 먼저 거부하고 닫음: 보낸 이유를 읽는다
        with s.makefile("rb") as f:
            line = f.readline()
    except OSError as e:
        raise BrokerUnavailable(str(e)) from None
    finally:
        s.close()
    if not line:
        raise BrokerUnavailable("no response")
    try:
        return json.loads(line)
    except ValueError:
        raise BrokerUnavailable("bad response") from None


class StreamCall:
    """스트림 작업. events() 는 이벤트 dict 를, idle 초 동안 아무것도 없으면 None 을 낸다."""

    def __init__(self, action, params=None, *, actor=None, path=None, idle=15):
        self.sock = _connect(path or default_path(), 10)
        self.sock.sendall(_line(action, params, actor))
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
