"""중개 서비스가 실행할 수 있는 작업 목록 (0단계 시제품).

여기 없는 작업은 실행하지 않는다. 각 작업은 값을 다시 검사한 뒤에만 도커를 부른다.
응답 형식은 LAC 와 같다: 성공 {"ok", "data", "commands"}, 실패 {"ok": false, "code", "detail"}.
"""
import base64
import json
import os
import re
import secrets
import socket
import subprocess
import threading
import time

from . import policy
from .dockerapi import DockerError

DOCKER_BIN = "/usr/bin/docker"
FIXED_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
             "DOCKER_HOST": "unix:///var/run/docker.sock", "HOME": "/root"}

CONTAINER_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")
STACK_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
TERMINAL_SHELL = ("/bin/sh",)
MAX_INPUT = 64 * 1024


class ActionError(Exception):
    def __init__(self, code, detail=None):
        super().__init__(code)
        self.code = code
        self.detail = detail


# ---------------- 값 검사 ----------------

def _only(params, allowed):
    extra = set(params) - set(allowed)
    if extra:
        raise ActionError("invalid_param", f"unknown: {sorted(extra)}")


def _str(params, key, regex, required=True):
    v = params.get(key)
    if v is None and not required:
        return None
    if not isinstance(v, str) or not regex.match(v):
        raise ActionError("invalid_param", key)
    return v


def _int(params, key, lo, hi, default):
    v = params.get(key, default)
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise ActionError("invalid_param", key)
    return v


# ---------------- 실행 맥락 ----------------

class Context:
    """한 요청의 맥락. cancel() 은 접속이 끊겼을 때 중개 서비스가 부른다."""

    def __init__(self, docker, settings, peer_uid, sessions):
        self.docker = docker
        self.settings = settings
        self.peer_uid = peer_uid
        self.sessions = sessions
        self.cancelled = threading.Event()
        self._closers = []
        self._lock = threading.Lock()

    def on_cancel(self, fn):
        with self._lock:
            if self.cancelled.is_set():
                fn()
            else:
                self._closers.append(fn)

    def cancel(self):
        with self._lock:
            self.cancelled.set()
            closers, self._closers = self._closers, []
        for fn in closers:
            try:
                fn()
            except Exception:  # noqa: BLE001 - 정리는 끝까지 한다
                pass


class Sessions:
    """터미널 세션: id → (소유 uid, 원시 소켓, exec id)."""

    def __init__(self):
        self._d = {}
        self._lock = threading.Lock()

    def add(self, uid, sock, exec_id):
        sid = secrets.token_urlsafe(24)
        with self._lock:
            self._d[sid] = {"uid": uid, "sock": sock, "exec": exec_id}
        return sid

    def get(self, sid, uid):
        with self._lock:
            s = self._d.get(sid)
        if not s or s["uid"] != uid:
            raise ActionError("no_session")
        return s

    def remove(self, sid):
        with self._lock:
            s = self._d.pop(sid, None)
        if s:
            # 다른 스레드가 recv 중이어도 깨우려면 close 전에 shutdown 해야 한다
            for fn in (lambda: s["sock"].shutdown(socket.SHUT_RDWR), s["sock"].close):
                try:
                    fn()
                except OSError:
                    pass

    def count(self):
        with self._lock:
            return len(self._d)


# ---------------- 작업 ----------------

def engine_version(ctx, p):
    _only(p, [])
    return {"data": ctx.docker.negotiate(), "commands": ["docker version"]}


def container_list(ctx, p):
    _only(p, [])
    rows = []
    for c in ctx.docker.containers(all=True):
        labels = c.get("Labels") or {}
        rows.append({
            "id": c.get("Id", "")[:12],
            "name": (c.get("Names") or ["?"])[0].lstrip("/"),
            "image": c.get("Image"),
            "state": c.get("State"),
            "status": c.get("Status"),
            "stack": labels.get("com.docker.compose.project"),
            "managed": labels.get("dac.managed") == "true",
        })
    return {"data": rows, "commands": ["docker ps -a"]}


def container_logs(ctx, p):
    _only(p, ["container", "tail"])
    ref = _str(p, "container", CONTAINER_RE)
    tail = _int(p, "tail", 0, 5000, 100)
    stream, tty = ctx.docker.logs_stream(ref, tail=tail, follow=True)
    ctx.on_cancel(stream.close)
    yield {"event": "start", "commands": [f"docker logs -f --tail {tail} {ref}"]}
    try:
        for name, line in ctx.docker.iter_log_lines(stream, tty):
            yield {"event": "line", "stream": name, "line": line}
    finally:
        stream.close()


def exec_attach(ctx, p):
    _only(p, ["container", "rows", "cols"])
    ref = _str(p, "container", CONTAINER_RE)
    rows = _int(p, "rows", 5, 300, 24)
    cols = _int(p, "cols", 10, 500, 80)
    danger = policy.check_container(ctx.docker.inspect(ref))
    if danger:
        raise ActionError("policy_denied", danger)
    if ctx.sessions.count() >= ctx.settings.get("max_terminals", 4):
        raise ActionError("too_many_sessions")
    exec_id = ctx.docker.exec_create(ref, TERMINAL_SHELL)
    sock, early = ctx.docker.exec_start_hijack(exec_id)
    sid = ctx.sessions.add(ctx.peer_uid, sock, exec_id)
    ctx.on_cancel(lambda: ctx.sessions.remove(sid))
    try:
        try:
            ctx.docker.exec_resize(exec_id, rows, cols)
        except DockerError:
            pass
        yield {"event": "session", "session": sid, "commands": [f"docker exec -it {ref} {' '.join(TERMINAL_SHELL)}"]}
        if early:
            yield {"event": "out", "data": base64.b64encode(early).decode()}
        while True:
            try:
                chunk = sock.recv(65536)
            except OSError:
                break
            if not chunk:
                break
            yield {"event": "out", "data": base64.b64encode(chunk).decode()}
        yield {"event": "exit"}
    finally:
        ctx.sessions.remove(sid)


def exec_input(ctx, p):
    _only(p, ["session", "data"])
    sid = _str(p, "session", SESSION_RE)
    data = p.get("data")
    if not isinstance(data, str):
        raise ActionError("invalid_param", "data")
    try:
        raw = base64.b64decode(data, validate=True)
    except ValueError:
        raise ActionError("invalid_param", "data") from None
    if len(raw) > MAX_INPUT:
        raise ActionError("invalid_param", "data too large")
    s = ctx.sessions.get(sid, ctx.peer_uid)
    s["sock"].sendall(raw)
    return {"data": {"sent": len(raw)}, "commands": []}


def exec_resize(ctx, p):
    _only(p, ["session", "rows", "cols"])
    sid = _str(p, "session", SESSION_RE)
    rows = _int(p, "rows", 5, 300, 24)
    cols = _int(p, "cols", 10, 500, 80)
    s = ctx.sessions.get(sid, ctx.peer_uid)
    ctx.docker.exec_resize(s["exec"], rows, cols)
    return {"data": {"rows": rows, "cols": cols}, "commands": []}


def _stack_paths(ctx, name):
    state = os.path.join(ctx.settings["state_dir"], name)
    return state, os.path.join(state, "compose.json"), os.path.join(state, "compose.prev.json")


def _run_compose(name, saved, args, timeout=600):
    cmd = [DOCKER_BIN, "compose", "-p", name, "-f", saved, *args]
    r = subprocess.run(cmd, shell=False, env=dict(FIXED_ENV), capture_output=True, text=True,
                       timeout=timeout, cwd="/")
    return r.returncode, (r.stdout + r.stderr)[-4000:]


def stack_deploy(ctx, p):
    _only(p, ["name", "config", "exposure"])
    name = _str(p, "name", STACK_RE)
    exposure = p.get("exposure", "local")
    if exposure not in policy.EXPOSURES:
        raise ActionError("invalid_param", "exposure")
    cfg = p.get("config")
    res = policy.check_compose(cfg, name, stacks_dir=ctx.settings["stacks_dir"], exposure=exposure)
    if not res["ok"]:
        raise ActionError("policy_denied", res["violations"])
    # DAC 가 만든 것임을 표시한다 (일괄 삭제 등에서 '외부'와 구분)
    for svc in cfg["services"].values():
        labels = svc.get("labels")
        if isinstance(labels, list):
            labels = dict(x.split("=", 1) if "=" in x else (x, "") for x in labels)
        labels = dict(labels or {})
        labels["dac.managed"] = "true"
        svc["labels"] = labels
    state, saved, prev = _stack_paths(ctx, name)
    os.makedirs(state, mode=0o700, exist_ok=True)
    os.chmod(state, 0o700)
    if os.path.exists(saved):
        os.replace(saved, prev)
    tmp = saved + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(cfg, f)
    os.replace(tmp, saved)
    # 검사한 뒤 저장한 결과로 실행한다. 원본 파일은 쓰지 않는다.
    rc, out = _run_compose(name, saved, ["up", "-d", "--remove-orphans"])
    data = {"returncode": rc, "output": out, "warnings": res["warnings"]}
    if rc != 0:
        raise ActionError("compose_failed", data)
    return {"data": data, "commands": [f"docker compose -p {name} -f <saved> up -d --remove-orphans"]}


def stack_remove(ctx, p):
    _only(p, ["name"])
    name = _str(p, "name", STACK_RE)
    state, saved, prev = _stack_paths(ctx, name)
    if not os.path.exists(saved):
        raise ActionError("not_found", name)
    # 저장 데이터(볼륨)는 남긴다: -v 를 쓰지 않는다
    rc, out = _run_compose(name, saved, ["down", "--remove-orphans"])
    if rc != 0:
        raise ActionError("compose_failed", {"returncode": rc, "output": out})
    return {"data": {"returncode": rc, "output": out, "volumes_kept": True},
            "commands": [f"docker compose -p {name} down --remove-orphans"]}


def ping(ctx, p):
    _only(p, [])
    return {"data": {"time": time.time()}, "commands": []}


# 이름 → (종류, 함수, 감사 기록에 남길 매개변수 이름)
REGISTRY = {
    "docker_broker.ping": ("call", ping, []),
    "docker_engine.version": ("call", engine_version, []),
    "docker_container.list": ("call", container_list, []),
    "docker_container.logs": ("stream", container_logs, ["container", "tail"]),
    "docker_exec.attach": ("stream", exec_attach, ["container"]),
    "docker_exec.input": ("call", exec_input, []),          # 입력 내용은 기록하지 않는다
    "docker_exec.resize": ("call", exec_resize, ["rows", "cols"]),
    "docker_stack.deploy": ("call", stack_deploy, ["name", "exposure"]),  # config 에는 비밀값이 있다
    "docker_stack.remove": ("call", stack_remove, ["name"]),
}
