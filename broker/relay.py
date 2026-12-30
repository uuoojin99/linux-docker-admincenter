"""dac-relay (노드 쪽). authorized_keys 의 강제 명령으로만 실행된다. 표준 라이브러리만 사용.

    restrict,command="/usr/bin/python3 -I -S /opt/dac/broker/relay.py" ssh-ed25519 ...

- 받은 첫 줄(요청)만 중개 서비스에 넘기고, 답을 그대로 돌려준다. 내용은 해석하지 않는다 (검사는 중개 서비스가 한다).
- SSH_ORIGINAL_COMMAND(접속한 쪽이 적은 명령)는 읽지 않는다.
- 첫 줄 뒤에 오는 것은 '아직 보고 있다'는 신호일 뿐이라 버린다. IDLE 초 동안 신호가 없으면 끝낸다
  (케이블이 빠지거나 중앙이 멈추면 끊겼다는 소식이 오지 않는다).
"""
import os
import select
import socket
import sys
import time

SOCK = "/run/dac/broker.sock"
IDLE = 45
MAX_REQUEST = 4 * 1024 * 1024


def fail(code):
    os.write(1, b'{"ok": false, "code": "%s", "detail": null, "event": "error"}\n' % code)
    return 1


def main(path=SOCK, idle=IDLE):
    buf, end = bytearray(), time.monotonic() + idle
    while b"\n" not in buf:
        if len(buf) > MAX_REQUEST:
            return fail(b"request_too_large")
        if not select.select([0], [], [], max(0, end - time.monotonic()))[0]:
            return 1
        part = os.read(0, 65536)
        if not part:
            return 1
        buf += part
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(10)
    try:
        s.connect(path)
        s.sendall(bytes(buf[:buf.index(b"\n") + 1]))
    except (BrokenPipeError, ConnectionResetError):
        pass            # 중개 서비스가 먼저 거부하고 닫음: 이유를 읽어서 돌려준다
    except OSError:
        return fail(b"broker_unavailable")
    os.set_blocking(1, False)   # 받는 쪽이 멈춰도 여기서 갇히지 않게
    out, last, done = b"", time.monotonic(), False
    while out or not done:
        left = last + idle - time.monotonic()
        if left <= 0:
            return 1
        r, w, _ = select.select([0] if out or done else [0, s], [1] if out else [], [], left)
        if 0 in r:
            if not os.read(0, 65536):
                return 0        # 중앙이 끊음
            last = time.monotonic()
        if s in r:
            try:
                out = s.recv(65536)
            except ConnectionResetError:
                out = b""
            done = not out
        if w:
            try:
                out = out[os.write(1, out):]
            except BlockingIOError:
                pass
    return 0


if __name__ == "__main__":
    try:
        a = sys.argv[1:]        # 시험용: 소켓 경로, 기다리는 시간. 접속한 쪽은 바꿀 수 없다
        code = main(a[0] if a else SOCK, float(a[1]) if len(a) > 1 else IDLE)
    except OSError:
        code = 1
    os._exit(code)
