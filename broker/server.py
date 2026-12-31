"""DAC 중개 서비스 (root 로 실행, systemd dac-broker.service).

- 유닉스 소켓으로 JSON 한 줄 요청을 받는다: {"action", "params", "actor": {"user", "source"}}
- 접속한 프로세스의 계정을 SO_PEERCRED 로 확인하고, dac 계정이 아니면 거부한다.
- 등록된 작업(dac.engine.actions.REGISTRY)만 실행한다. 명령이나 도커 API 경로를 그대로 전달하지 않는다.
- 거부와 실패는 항상 표준 오류(journald, root 소유)에 기록한다. dac 계정은 이 기록을 고칠 수 없다.
- actor 는 웹이 알려 준 로그인 사용자다. 기록에만 쓰고 권한 판단에는 쓰지 않는다.

- 중앙 서버가 SSH 로 보낸 요청은 dac-node 계정으로 온다 (broker/relay.py). /etc/dac/node-readonly 가 있으면 조회만 받는다.

실행: python3 -m broker --allow-user dac [--allow-node dac-node]
"""
import argparse
import json
import os
import pwd
import re
import socket
import socketserver
import sqlite3
import struct
import sys
import threading
from datetime import datetime

from dac.engine import actions, metrics, updates
from dac.engine.dockerapi import Docker, DockerError, DockerUnavailable
from dac.engine.hostinfo import Host
from dac.engine.jobs import Store

MAX_REQUEST = 4 * 1024 * 1024
REQUEST_TIMEOUT = 10
MAX_CONNECTIONS = 64
ACTOR_RE = {"user": re.compile(r"[a-z_][a-z0-9_-]{0,31}"), "source": re.compile(r"[0-9A-Za-z:.%_-]{1,64}")}


def peer_cred(sock):
    pid, uid, _gid = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
    return pid, uid


def _user_name(uid):
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


def resolve_user(name):
    """허용할 계정 이름 → pwd 항목. root 와 없는 계정은 받지 않는다."""
    try:
        pw = pwd.getpwnam(name)
    except KeyError:
        raise SystemExit(f"dac-broker: 계정이 없습니다: {name}") from None
    if pw.pw_uid == 0:
        raise SystemExit("dac-broker: root 는 허용 계정으로 쓸 수 없습니다")
    return pw


class Journal:
    """작업 기록. 필드는 LAC lac/core/audit.py 와 같다."""

    def __init__(self, stream=sys.stderr):
        self.stream = stream
        self.lock = threading.Lock()
        self.entries = []   # 최근 것만 (시험·점검용)

    def record(self, *, action, result, uid, pid, actor=None, target=None, params=None, message=None):
        actor = actor or {}
        entry = {
            "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
            "host": "local", "user": actor.get("user"), "os_user": _user_name(uid), "sudo_user": None,
            "interface": "broker", "source": actor.get("source") or f"pid:{pid}", "action": action,
            "target": target, "params": params or None, "command": None, "result": result, "message": message,
        }
        with self.lock:
            self.entries = (self.entries + [entry])[-200:]
            if self.stream:
                print(json.dumps(entry, ensure_ascii=False), file=self.stream, flush=True)
        return entry


NODE_READONLY = "/etc/dac/node-readonly"
NODE_INFO = "docker_node.info"
READS = ("docker_container.logs", "docker_log.read", NODE_INFO)   # 이것과 조회(quiet)만 '보기만' 노드에서 받는다


def node_readonly(host):
    """확인할 수 없으면 보기만으로 본다."""
    try:
        os.lstat(host.path(NODE_READONLY))
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return True


def parse_request(line):
    """요청 한 줄 → (action, params, actor). 모양이 다르면 ValueError."""
    req = json.loads(line)
    if not isinstance(req, dict) or set(req) - {"action", "params", "actor"}:
        raise ValueError("shape")
    action, params, actor = req.get("action"), req.get("params", {}), req.get("actor") or {}
    if not isinstance(action, str) or not isinstance(params, dict) or not isinstance(actor, dict):
        raise ValueError("shape")
    for k, v in actor.items():
        if k not in ACTOR_RE or (v is not None and not (isinstance(v, str) and ACTOR_RE[k].fullmatch(v))):
            raise ValueError("actor")
    return action, params, actor


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        srv = self.server
        try:
            self.pid, self.uid = peer_cred(self.request)
        except OSError:
            return
        self.request.settimeout(REQUEST_TIMEOUT)
        if self.uid not in srv.allowed_uids:
            self._deny(None, "forbidden_peer")
            return
        if not srv.slots.acquire(blocking=False):
            self._deny(None, "busy")
            return
        try:
            self._serve()
        finally:
            srv.slots.release()

    def _send(self, obj):
        try:
            self.request.sendall((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8", "replace"))
            return True
        except OSError:
            return False

    def _record(self, **kw):
        self.server.journal.record(uid=self.uid, pid=self.pid, **kw)

    def _deny(self, action, code):
        self._record(action=action, result="denied", message=code)
        self._send({"ok": False, "code": code, "detail": None})

    def _read_line(self):
        """(줄, 오류 코드)"""
        buf = bytearray()
        while b"\n" not in buf:
            part = self.request.recv(65536)
            if not part:
                return None, "bad_request" if buf else "empty_request"
            buf += part
            if len(buf) > MAX_REQUEST:
                return None, "request_too_large"
        line, rest = bytes(buf).split(b"\n", 1)
        return (None, "bad_request") if rest.strip() else (line, None)

    def _serve(self):
        srv = self.server
        try:
            line, err = self._read_line()
            if not err:
                name, params, actor = parse_request(line)
        except (OSError, ValueError, RecursionError):   # JSON·UTF-8 오류는 ValueError
            err = "bad_request"
        if err:
            self._deny(None, err)
            return
        act = actions.REGISTRY.get(name)
        if act is None:
            self._record(action=name[:100], result="denied", actor=actor, message="unknown_action")
            self._send({"ok": False, "code": "unknown_action", "detail": None})
            return
        if self.uid == srv.node_uid and not (act.quiet is True or name in READS) and node_readonly(srv.host):
            self._record(action=name, result="denied", actor=actor, message="node_readonly")
            self._send({"ok": False, "code": "node_readonly", "detail": None})
            return
        logged = {k: params[k] if isinstance(params[k], int) else params[k][:200]
                  for k in act.logged if isinstance(params.get(k), (str, int))}
        rec = dict(action=name, actor=actor, params=logged, target=logged.get("container") or logged.get("image") or logged.get("network") or logged.get("volume") or logged.get("name"))
        ctx = actions.Context(srv.docker, srv.settings, host=srv.host, jobs=srv.jobs, actor=actor, readonly=self.uid == srv.node_uid and node_readonly(srv.host))
        try:
            if act.kind == "call":
                res = act.fn(ctx, params)
                if not act.quiet:   # 응답보다 먼저 기록한다
                    self._record(result="success", **rec)
                self._send({"ok": True, "data": res.get("data"), "commands": res.get("commands", [])})
            else:
                self._stream(ctx, act.fn, params, rec)
        except actions.ActionError as e:
            denied = e.code in ("invalid_param", "policy_denied")
            why = ""
            if e.code == "policy_denied":   # 값 원문은 비밀값일 수 있어 이유 코드만 남긴다
                why = ": " + ",".join(sorted({v["code"] for v in e.detail}))
            self._record(result="denied" if denied else "failure", message=e.code + why, **rec)
            self._fail(e.code, e.detail)
        except DockerUnavailable as e:
            self._record(result="failure", message=f"docker_unavailable: {e.reason}", **rec)
            self._fail("docker_unavailable", e.reason)
        except DockerError as e:
            self._record(result="failure", message=f"docker_error: {e.status}", **rec)
            self._fail("docker_error", {"status": e.status, "message": e.message})
        except Exception as e:  # noqa: BLE001 - 모르는 오류도 응답한다. 내용은 비밀값일 수 있어 종류만 남긴다
            self._record(result="failure", message=f"internal_error: {type(e).__name__}", **rec)
            self._fail("internal_error", type(e).__name__)
        finally:
            ctx.cancel()

    def _fail(self, code, detail):
        self._send({"ok": False, "code": code, "detail": detail, "event": "error"})

    def _stream(self, ctx, fn, params, rec):
        srv = self.server
        gen = fn(ctx, params)
        first = next(gen, None)   # 검사 오류는 여기서 나온다
        self.request.settimeout(None)

        def watch():   # 요청 뒤에는 아무것도 오지 않아야 한다. EOF 나 오류 = 상대가 끊음
            try:
                while not ctx.cancelled.is_set() and self.request.recv(1024):
                    pass
            except OSError:
                pass
            ctx.cancel()

        threading.Thread(target=watch, daemon=True).start()
        srv.count_stream(+1)
        self._record(result="success", message="stream opened", **rec)
        try:
            if first is not None and self._send(first):
                for ev in gen:
                    if ctx.cancelled.is_set() or not self._send(ev):
                        break
                else:
                    self._send({"event": "end", "ok": True})
        finally:
            ctx.cancel()
            gen.close()
            srv.count_stream(-1)


class BrokerServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, path, *, allowed_uids, docker, settings, journal=None, group=None, host=None, jobs=None, node_uid=None):
        if os.path.exists(path):
            os.unlink(path)
        old = os.umask(0o177)   # 만드는 순간부터 다른 계정이 접속하지 못하게
        try:
            super().__init__(path, Handler)
        finally:
            os.umask(old)
        if group is not None:
            os.chown(path, 0, group)
            os.chmod(path, 0o660)
        self.allowed_uids = set(allowed_uids) | ({node_uid} - {None})
        self.node_uid = node_uid   # 중앙 서버의 요청을 넘기는 계정 (dac-node)
        self.docker = docker
        self.settings = settings
        self.host = host or Host(docker=docker)
        self.jobs = jobs
        self.journal = journal or Journal()
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self.streams_open = 0
        self._count_lock = threading.Lock()

    def count_stream(self, delta):
        with self._count_lock:
            self.streams_open += delta


def main(argv=None):
    ap = argparse.ArgumentParser(prog="dac-broker", description="DAC broker")
    ap.add_argument("--socket", default="/run/dac/broker.sock")
    ap.add_argument("--allow-user", required=True)
    ap.add_argument("--allow-node", help="중앙 서버가 SSH 로 접속하는 계정. 없는 계정이면 받지 않는다")
    ap.add_argument("--docker-sock", default="/var/run/docker.sock")
    ap.add_argument("--stacks-dir", default="/srv/dac/stacks")
    ap.add_argument("--jobs-dir", default="/var/lib/dac-broker/jobs")
    ap.add_argument("--metrics-db", default=metrics.DB)
    a = ap.parse_args(argv)
    if os.geteuid() != 0:
        print("dac-broker: root 로 실행해야 합니다", file=sys.stderr)
        return 2
    pw = resolve_user(a.allow_user)
    try:
        pwd.getpwnam(a.allow_node or "")
        node = resolve_user(a.allow_node).pw_uid
    except KeyError:      # 노드로 등록하지 않은 서버
        node = None
    srv = BrokerServer(a.socket, allowed_uids=[pw.pw_uid], docker=Docker(a.docker_sock),
                       settings={"stacks_dir": a.stacks_dir, "metrics_db": a.metrics_db}, group=pw.pw_gid, jobs=Store(a.jobs_dir), node_uid=node)
    print(f"dac-broker: {a.socket} 에서 {pw.pw_name}({pw.pw_uid}) 계정의 요청만 받습니다{' (중앙 서버 연결 허용)' if node else ''}", file=sys.stderr, flush=True)
    try:   # 지표를 쓰지 못해도 (디스크가 가득 참 등) 중개 서비스는 일해야 한다
        metrics.Collector(srv.host, Docker(a.docker_sock), metrics.Store(a.metrics_db)).start()
    except (OSError, sqlite3.Error) as e:
        print(f"dac-broker: 지표를 모으지 않습니다: {e}", file=sys.stderr, flush=True)
    updates.Checker(srv.host, Docker(a.docker_sock)).start()
    try:
        srv.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0
