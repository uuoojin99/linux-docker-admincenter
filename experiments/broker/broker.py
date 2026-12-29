"""DAC 중개 서비스 시제품 (root 로 실행).

- 유닉스 소켓으로 JSON 한 줄 요청을 받는다: {"action": "...", "params": {...}}
- 접속한 프로세스의 uid 를 SO_PEERCRED 로 확인하고, 허용된 uid 가 아니면 거부한다.
- 등록된 작업(experiments.engine.actions.REGISTRY)만 실행한다. 웹의 검사를 믿지 않는다.
- 스트림 작업은 JSON 줄을 계속 보내고, 상대가 끊으면 도커 쪽 연결도 닫는다.

실행: sudo python3 -m experiments.broker.broker --allow-uid 1000
"""
import argparse
import grp
import json
import os
import pwd
import socket
import socketserver
import struct
import sys
import threading
import time
from datetime import datetime

from experiments.engine import actions
from experiments.engine.dockerapi import Docker, DockerError

MAX_REQUEST = 4 * 1024 * 1024
REQUEST_TIMEOUT = 10
MAX_CONNECTIONS = 64


def peer_cred(sock):
    data = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    pid, uid, gid = struct.unpack("3i", data)
    return pid, uid, gid


def _user(uid):
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


class Audit:
    """중개 서비스의 작업 기록. 필드는 LAC lac/core/audit.py 와 같은 이름을 쓴다."""

    def __init__(self, path=None, stream=sys.stderr):
        self.path = path
        self.stream = stream
        self.lock = threading.Lock()
        self.entries = []   # 시험용 (최근 것만)

    def record(self, *, action, result, os_user, peer_pid, target=None, params=None, code=None, message=None):
        entry = {
            "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
            "host": "local", "user": None, "os_user": os_user, "sudo_user": None,
            "interface": "broker", "source": f"pid:{peer_pid}", "action": action, "target": target,
            "params": params or None, "command": None, "result": result,
            "message": message if message is not None else code,
        }
        line = json.dumps(entry, ensure_ascii=False)
        with self.lock:
            self.entries = (self.entries + [entry])[-200:]
            if self.stream:
                print("dac-broker " + line, file=self.stream, flush=True)
            if self.path:
                fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                with os.fdopen(fd, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
        return entry


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        srv = self.server
        sock = self.request
        try:
            pid, uid, _gid = peer_cred(sock)
        except OSError:
            return
        who = _user(uid)
        if uid not in srv.allowed_uids:
            srv.audit.record(action=None, result="denied", os_user=who, peer_pid=pid, code="forbidden_peer")
            self._send({"ok": False, "code": "forbidden_peer", "detail": None})
            return
        if not srv.slots.acquire(blocking=False):
            self._send({"ok": False, "code": "busy", "detail": None})
            return
        try:
            self._serve(sock, pid, uid, who)
        finally:
            srv.slots.release()

    def _send(self, obj):
        try:
            self.request.sendall((json.dumps(obj, ensure_ascii=False) + "\n").encode())
            return True
        except OSError:
            return False

    def _read_request(self, sock):
        sock.settimeout(REQUEST_TIMEOUT)
        buf = b""
        while b"\n" not in buf:
            part = sock.recv(65536)
            if not part:
                return None, "empty_request"
            buf += part
            if len(buf) > MAX_REQUEST:
                return None, "request_too_large"
        line, rest = buf.split(b"\n", 1)
        if rest.strip():
            return None, "bad_request"
        try:
            req = json.loads(line)
        except ValueError:
            return None, "bad_request"
        if (not isinstance(req, dict) or set(req) - {"action", "params"}
                or not isinstance(req.get("action"), str) or not isinstance(req.get("params", {}), dict)):
            return None, "bad_request"
        return req, None

    def _serve(self, sock, pid, uid, who):
        srv = self.server
        try:
            req, err = self._read_request(sock)
        except (OSError, socket.timeout):
            req, err = None, "bad_request"
        if err:
            srv.audit.record(action=None, result="denied", os_user=who, peer_pid=pid, code=err)
            self._send({"ok": False, "code": err, "detail": None})
            return
        name, params = req["action"], req.get("params", {})
        entry = actions.REGISTRY.get(name)
        if entry is None:
            srv.audit.record(action=name[:100], result="denied", os_user=who, peer_pid=pid, code="unknown_action")
            self._send({"ok": False, "code": "unknown_action", "detail": None})
            return
        kind, fn, logged = entry
        log_params = {k: params[k] for k in logged if k in params and isinstance(params[k], (str, int))}
        target = log_params.get("container") or log_params.get("name")
        ctx = actions.Context(srv.docker, srv.settings, uid, srv.sessions)
        rec = dict(action=name, os_user=who, peer_pid=pid, target=target, params=log_params)
        sock.settimeout(None)
        try:
            if kind == "call":
                result = fn(ctx, params)
                self._send({"ok": True, "data": result.get("data"), "commands": result.get("commands", [])})
                srv.audit.record(result="success", **rec)
            else:
                self._stream(sock, ctx, fn, params, rec)
        except actions.ActionError as e:
            res = "denied" if e.code in ("invalid_param", "policy_denied", "no_session") else "failure"
            srv.audit.record(result=res, code=e.code, **rec)
            self._send({"ok": False, "code": e.code, "detail": e.detail, "event": "error"})
        except DockerError as e:
            srv.audit.record(result="failure", code="docker_error", message=f"docker {e.status}", **rec)
            self._send({"ok": False, "code": "docker_error", "detail": {"status": e.status, "message": e.message},
                        "event": "error"})
        except Exception as e:  # noqa: BLE001 - 알 수 없는 오류도 응답한다 (원문 그대로)
            srv.audit.record(result="failure", code="internal_error", message=type(e).__name__, **rec)
            self._send({"ok": False, "code": "internal_error", "detail": f"{type(e).__name__}: {e}",
                        "event": "error"})
        finally:
            ctx.cancel()

    def _stream(self, sock, ctx, fn, params, rec):
        srv = self.server
        gen = fn(ctx, params)
        first = next(gen, None)   # 검사 오류는 여기서 ActionError 로 나온다

        def watch():
            # 요청 뒤에는 아무것도 오지 않아야 한다. EOF 나 오류 = 상대가 끊음.
            try:
                while not ctx.cancelled.is_set():
                    if not sock.recv(1024):
                        break
            except OSError:
                pass
            ctx.cancel()

        threading.Thread(target=watch, daemon=True).start()
        srv.count_stream(+1)
        sent = 0
        try:
            if first is not None:
                if not self._send(first):
                    raise BrokenPipeError
            for ev in gen:
                if ctx.cancelled.is_set() or not self._send(ev):
                    break
                sent += 1
            else:
                self._send({"event": "end", "ok": True})
        except BrokenPipeError:
            pass
        finally:
            ctx.cancel()
            gen.close()
            srv.audit.record(result="success", message=f"stream closed after {sent} events", **rec)
            srv.count_stream(-1)


class BrokerServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64   # 기본 5개면 동시에 여러 화면이 접속할 때 바로 거부된다

    def __init__(self, path, *, allowed_uids, docker, settings, audit=None):
        if os.path.exists(path):
            os.unlink(path)
        super().__init__(path, Handler)
        self.allowed_uids = set(allowed_uids)
        self.docker = docker
        self.settings = settings
        self.audit = audit or Audit()
        self.sessions = actions.Sessions()
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self.streams_open = 0
        self.streams_closed = 0
        self._count_lock = threading.Lock()

    def count_stream(self, delta):
        with self._count_lock:
            self.streams_open += delta
            if delta < 0:
                self.streams_closed += 1


def main(argv=None):
    ap = argparse.ArgumentParser(description="DAC broker prototype (phase 0)")
    ap.add_argument("--socket", default="/run/dac/broker.sock")
    ap.add_argument("--allow-uid", type=int, action="append", required=True)
    ap.add_argument("--docker-sock", default="/var/run/docker.sock")
    ap.add_argument("--stacks-dir", default="/srv/dac/stacks")
    ap.add_argument("--state-dir", default="/var/lib/dac-broker/stacks")
    ap.add_argument("--audit", default=None, help="감사 기록 파일 (없으면 표준 오류 = journal)")
    a = ap.parse_args(argv)
    if os.geteuid() != 0:
        print("dac-broker: root 로 실행해야 합니다", file=sys.stderr)
        return 2
    if 0 in a.allow_uid:
        print("dac-broker: root(uid 0)는 허용 목록에 넣지 않습니다", file=sys.stderr)
        return 2
    os.umask(0o077)
    os.makedirs(os.path.dirname(a.socket), mode=0o755, exist_ok=True)
    for d in (a.stacks_dir, a.state_dir):
        os.makedirs(d, mode=0o755 if d == a.stacks_dir else 0o700, exist_ok=True)
    docker = Docker(a.docker_sock)
    info = docker.negotiate()
    print(f"dac-broker: docker {info}", file=sys.stderr, flush=True)
    srv = BrokerServer(a.socket, allowed_uids=a.allow_uid, docker=docker,
                       settings={"stacks_dir": a.stacks_dir, "state_dir": a.state_dir, "max_terminals": 4},
                       audit=Audit(a.audit))
    gid = pwd.getpwuid(a.allow_uid[0]).pw_gid
    os.chown(a.socket, 0, gid)
    os.chmod(a.socket, 0o660)
    print(f"dac-broker: listening on {a.socket} (group {grp.getgrgid(gid).gr_name}, allow uid {a.allow_uid})",
          file=sys.stderr, flush=True)
    try:
        srv.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        try:
            os.unlink(a.socket)
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
