"""중개 서비스가 실행할 수 있는 작업의 전체 목록.

여기 없는 작업은 실행하지 않는다. 각 작업은 웹의 검사를 믿지 않고 값을 다시 검사한 뒤에만 도커를 부른다.
오래 걸리는 작업은 여기서 직접 하지 않고 요청만 남긴다 (jobs.py). 새 작업은 화면이 생기는 단계에서 등록한다.
"""
import socket
import threading
import time
from collections import namedtuple

from dac import VERSION

from . import container_actions, hostinfo, image_actions, jobkinds, logs, metrics, network_actions, overview, policy, registry_auth, schedule, security, stack_backup, stack_import, stack_jobs, transfer, trouble, updates, volume_files
from .dockerapi import DockerError, DockerUnavailable
from .jobs import SHORT, JobError
from .params import STACK_RE, ActionError, integer, only, text


class Context:
    """한 요청의 맥락. cancel() 은 접속이 끊겼을 때 중개 서비스가 부른다."""

    def __init__(self, docker, settings, *, host=None, jobs=None, actor=None, readonly=False):
        self.docker = docker
        self.settings = settings
        self.host = host
        self.jobs = jobs
        self.actor = actor or {}
        self.readonly = readonly   # 이 요청은 조회만 할 수 있다 ('보기만' 노드)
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
    only(p, [])
    return {"data": {"time": time.time()}, "commands": []}


def node_info(ctx, p):
    """중앙 서버가 연결을 확인할 때. 버전이 다르면 중앙은 보기만 한다."""
    only(p, [])
    return {"data": {"version": VERSION, "readonly": ctx.readonly, "hostname": socket.gethostname().split(".")[0]}, "commands": []}


def engine_status(ctx, p):
    """도커가 없거나 멈춘 것은 오류가 아니라 상태로 돌려준다 (화면이 다음 할 일을 안내)."""
    only(p, [])
    try:
        info = ctx.docker.negotiate()
    except DockerUnavailable as e:
        reason = e.reason if e.reason == "denied" else "stopped" if ctx.host.has_dockerd() else "not_found"
        return {"data": {"running": False, "reason": reason}, "commands": ["docker version"]}
    return {"data": {"running": True, **info}, "commands": ["docker version"]}


def engine_check(ctx, p):
    """설치 상태와, 도커가 다시 시작될 때 잠시 멈추는 컨테이너."""
    only(p, [])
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
            jobkinds.validate(kind, p)
            return {"data": {"job": ctx.jobs.submit(kind, p, ctx.actor)}, "commands": []}
        except JobError as e:
            raise ActionError(e.code, e.detail) from None
    return fn


def job_get(ctx, p):
    only(p, ["id", "offset"])
    offset = integer(p, "offset", 0, 2 ** 31, 0)
    try:
        data = ctx.jobs.get(p.get("id"))
        data["log"], data["offset"] = ctx.jobs.log(p["id"], offset)
    except JobError as e:
        raise ActionError(e.code, e.detail) from None
    return {"data": data, "commands": []}


def job_list(ctx, p):
    only(p, [])
    return {"data": [j for j in ctx.jobs.latest(10) if j["kind"] not in SHORT], "commands": []}


def stack_check(ctx, p):
    """펼친 compose 설정을 정책과 대조한다. 저장하거나 실행하지 않는다."""
    only(p, ["name", "config", "exposure"])
    name = text(p, "name", STACK_RE)
    exposure = p.get("exposure", "local")
    if not isinstance(exposure, str) or exposure not in policy.EXPOSURES:
        raise ActionError("invalid_param", "exposure")
    res = policy.check_compose(p.get("config"), name, stacks_dir=ctx.settings["stacks_dir"], exposure=exposure)
    if not res["ok"]:
        raise ActionError("policy_denied", res["violations"])
    return {"data": {"warnings": res["warnings"]}, "commands": []}


# kind: call(응답 하나) | stream(이벤트 여러 개)
# logged: 기록에 남길 매개변수. config 처럼 비밀값이 들어갈 수 있는 것은 넣지 않는다.
# quiet: 화면이 자주 부르는 조회. 성공은 기록하지 않는다 (거부·실패는 항상 기록). "guarded" 는 기록만 줄이고 '보기만' 노드에서는 거부한다.
Action = namedtuple("Action", "kind fn logged quiet")

REGISTRY = {
    "docker_broker.ping": Action("call", ping, (), True),
    "docker_node.info": Action("call", node_info, (), True),
    "docker_engine.status": Action("call", engine_status, (), True),
    "docker_engine.check": Action("call", engine_check, (), True),
    **{k: Action("call", _submit(k), tuple(s for s in spec if s not in ("confirm", "text", "secrets")), False) for k, spec in jobkinds.SPEC.items()},
    "docker_job.get": Action("call", job_get, ("id",), True),
    "docker_job.list": Action("call", job_list, (), True),
    **{k: Action(*v) for k, v in {**container_actions.ACTIONS, **image_actions.ACTIONS, **registry_auth.ACTIONS, **logs.ACTIONS, **network_actions.ACTIONS, **stack_jobs.ACTIONS, **stack_backup.ACTIONS, **stack_import.ACTIONS, **metrics.ACTIONS, **overview.ACTIONS, **trouble.ACTIONS, **security.ACTIONS, **schedule.ACTIONS, **updates.ACTIONS, **volume_files.ACTIONS, **transfer.ACTIONS}.items()},
    "docker_stack.check": Action("call", stack_check, ("name", "exposure"), False),
}
