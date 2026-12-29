"""중개 서비스가 실행할 수 있는 작업의 전체 목록.

여기 없는 작업은 실행하지 않는다. 각 작업은 웹의 검사를 믿지 않고 값을 다시 검사한 뒤에만 도커를 부른다.
오래 걸리는 작업은 여기서 직접 하지 않고 요청만 남긴다 (jobs.py). 새 작업은 화면이 생기는 단계에서 등록한다.
"""
import re
import threading
import time
from collections import namedtuple

from . import engine_jobs, hostinfo, policy
from .dockerapi import DockerError, DockerUnavailable
from .jobs import JobError

# 정규식은 fullmatch 로 쓴다 ($ 는 끝의 줄바꿈을 허용하므로)
CONTAINER_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}")
STACK_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")


class ActionError(Exception):
    def __init__(self, code, detail=None):
        super().__init__(code)
        self.code = code
        self.detail = detail


# ---------------- 값 검사 ----------------
def _only(params, allowed):
    extra = set(params) - set(allowed)
    if extra:
        raise ActionError("invalid_param", f"unknown: {sorted(extra)}"[:200])


def _str(params, key, regex):
    v = params.get(key)
    if not isinstance(v, str) or not regex.fullmatch(v):
        raise ActionError("invalid_param", key)
    return v


def _int(params, key, lo, hi, default):
    v = params.get(key, default)
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise ActionError("invalid_param", key)
    return v


class Context:
    """한 요청의 맥락. cancel() 은 접속이 끊겼을 때 중개 서비스가 부른다."""

    def __init__(self, docker, settings, *, host=None, jobs=None, actor=None):
        self.docker = docker
        self.settings = settings
        self.host = host
        self.jobs = jobs
        self.actor = actor or {}
        self.cancelled = threading.Event()
        self._closers = []
        self._lock = threading.Lock()

    def on_cancel(self, fn):
        with self._lock:
            if not self.cancelled.is_set():
                self._closers.append(fn)
                return
        fn()

    def cancel(self):
        with self._lock:
            self.cancelled.set()
            closers, self._closers = self._closers, []
        for fn in closers:
            try:
                fn()
            except Exception:  # noqa: BLE001 - 정리는 끝까지 한다
                pass


# ---------------- 작업 ----------------
def ping(ctx, p):
    _only(p, [])
    return {"data": {"time": time.time()}, "commands": []}


def engine_status(ctx, p):
    """도커가 없거나 멈춘 것은 오류가 아니라 상태로 돌려준다 (화면이 다음 할 일을 안내)."""
    _only(p, [])
    try:
        info = ctx.docker.negotiate()
    except DockerUnavailable as e:
        reason = e.reason if e.reason == "denied" else "stopped" if ctx.host.has_dockerd() else "not_found"
        return {"data": {"running": False, "reason": reason}, "commands": ["docker version"]}
    return {"data": {"running": True, **info}, "commands": ["docker version"]}


def engine_check(ctx, p):
    """설치 상태와, 도커가 다시 시작될 때 잠시 멈추는 컨테이너."""
    _only(p, [])
    data = hostinfo.check(ctx.host)
    try:
        data["running"] = sorted((c.get("Names") or ["?"])[0].lstrip("/") for c in ctx.docker.containers()
                                 if c.get("State") == "running")
    except DockerError:
        data["running"] = []
    return {"data": data, "commands": ["apt-cache madison docker-ce"]}


def _submit(kind):
    def fn(ctx, p):
        try:
            engine_jobs.validate(kind, p)
            return {"data": {"job": ctx.jobs.submit(kind, p, ctx.actor)}, "commands": []}
        except JobError as e:
            raise ActionError(e.code, e.detail) from None
    return fn


def job_get(ctx, p):
    _only(p, ["id", "offset"])
    offset = _int(p, "offset", 0, 2 ** 31, 0)
    try:
        data = ctx.jobs.get(p.get("id"))
        data["log"], data["offset"] = ctx.jobs.log(p["id"], offset)
    except JobError as e:
        raise ActionError(e.code, e.detail) from None
    return {"data": data, "commands": []}


def job_list(ctx, p):
    _only(p, [])
    return {"data": [ctx.jobs.get(j) for j in ctx.jobs.ids()[:10]], "commands": []}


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
    try:
        yield {"event": "start", "commands": [f"docker logs -f --tail {tail} {ref}"]}
        for name, line in ctx.docker.iter_log_lines(stream, tty):
            yield {"event": "line", "stream": name, "line": line}
    finally:
        stream.close()


def stack_check(ctx, p):
    """펼친 compose 설정을 정책과 대조한다. 저장하거나 실행하지 않는다."""
    _only(p, ["name", "config", "exposure"])
    name = _str(p, "name", STACK_RE)
    exposure = p.get("exposure", "local")
    if not isinstance(exposure, str) or exposure not in policy.EXPOSURES:
        raise ActionError("invalid_param", "exposure")
    res = policy.check_compose(p.get("config"), name, stacks_dir=ctx.settings["stacks_dir"], exposure=exposure)
    if not res["ok"]:
        raise ActionError("policy_denied", res["violations"])
    return {"data": {"warnings": res["warnings"]}, "commands": []}


# kind: call(응답 하나) | stream(이벤트 여러 개)
# logged: 기록에 남길 매개변수. config 처럼 비밀값이 들어갈 수 있는 것은 넣지 않는다.
# quiet: 화면이 자주 부르는 조회. 성공은 기록하지 않는다 (거부·실패는 항상 기록).
Action = namedtuple("Action", "kind fn logged quiet")

REGISTRY = {
    "docker_broker.ping": Action("call", ping, (), True),
    "docker_engine.status": Action("call", engine_status, (), True),
    "docker_engine.check": Action("call", engine_check, (), True),
    **{k: Action("call", _submit(k), tuple(s for s in spec if s != "confirm"), False) for k, spec in engine_jobs.SPEC.items()},
    "docker_job.get": Action("call", job_get, ("id",), True),
    "docker_job.list": Action("call", job_list, (), True),
    "docker_container.list": Action("call", container_list, (), True),
    "docker_container.logs": Action("stream", container_logs, ("container", "tail"), False),
    "docker_stack.check": Action("call", stack_check, ("name", "exposure"), False),
}
