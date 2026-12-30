"""문제 해결: 서비스마다 원인과 고칠 방법을 찾고, 기록을 보여 준다 (중개 서비스에서 조회만). 표준 라이브러리만 사용.

아는 원인만 말한다. 모르는 것은 unknown 으로 알리고 기록 원문을 보여 준다.
"""
import re
import time

from . import hostinfo, schedule, stack_jobs as sj
from .dockerapi import Docker, DockerError
from .params import STACK_RE, ActionError, only, text

PROBLEMS = {"failed", "stopped", "crashed", "oom", "restarting", "unhealthy", "address_changed", "no_lan", "missing", "disk_low", "memory_low", "backup_failed", "backup_late"}
LOW_MEMORY = 200 * 1024 * 1024
LOG_LINES = 80


def _of(ctx, meta, cs):
    """(문제 코드, 고칠 작업 이름)"""
    if meta["status"] == "failed":
        return "failed", None
    up = [c for c in cs if c.get("State") == "running"]
    down = [c for c in cs if c.get("State") in ("exited", "dead")]
    state = [ctx.docker.inspect(c["Id"])["State"] for c in down] if down else []
    if any(s.get("OOMKilled") for s in state):
        return "oom", "restart"
    if any(c.get("State") == "restarting" for c in cs):
        return "restarting", "restart"
    if up and meta["exposure"] == "lan":
        now = sj.server_lan_ip(ctx.host)
        if now != meta["ip"]:
            return ("address_changed", "restart") if now else ("no_lan", None)
    if not up:   # 직접 멈춘 것(0, 137, 143)과 스스로 꺼진 것을 구분한다
        return ("crashed" if any(s.get("ExitCode") not in (0, 137, 143, None) for s in state) else "stopped" if cs else "missing"), "start"
    if len(up) < sj._count(ctx.host, meta["name"]):
        return "crashed", "restart"
    if any("(unhealthy)" in (c.get("Status") or "") for c in up):
        return "unhealthy", "restart"
    return None, None


def diagnose(ctx, p):
    only(p, [])
    groups = {}
    for c in ctx.docker.containers():
        groups.setdefault(sj._project_of(c), []).append(c)
    rows, count = [], 0
    for m in sj.all_meta(ctx.host):
        if m["status"] in ("removed", "creating"):
            continue
        count += 1
        try:
            code, fix = _of(ctx, m, groups.get(m["name"], []))
        except DockerError:   # 보는 사이에 지워짐
            continue
        if code:
            rows.append({"name": m["name"], "code": code, "fix": fix})
    rows += [{"name": n, "code": c, "fix": None} for c, n in sorted(schedule.warnings(ctx.host, time.time()))]
    if ctx.host.free_bytes() < hostinfo.MIN_FREE:
        rows.append({"name": None, "code": "disk_low", "fix": None})
    mem = re.search(r"^MemAvailable:\s+(\d+)", sj._read(ctx.host, "/proc/meminfo"), re.M)
    if mem and int(mem[1]) * 1024 < LOW_MEMORY:
        rows.append({"name": None, "code": "memory_low", "fix": None})
    return {"data": {"problems": rows, "checked": count}, "commands": []}


def stack_log(ctx, p):
    only(p, ["name"])
    name = text(p, "name", STACK_RE)
    meta = sj.load_meta(ctx.host, name)
    if not meta or meta["status"] == "removed":
        raise ActionError("stack_not_found", name)
    out = []
    for c in ctx.docker.containers():
        if sj._project_of(c) != name:
            continue
        stream, tty = ctx.docker.logs_stream(c["Id"], tail=LOG_LINES, follow=False)
        try:
            lines = [ln[:1000] for _src, ln in Docker.iter_log_lines(stream, tty)][-LOG_LINES:]
        finally:
            stream.close()
        out.append({"container": (c.get("Names") or [""])[0].lstrip("/"), "lines": lines})
    return {"data": out, "commands": [f"docker compose -p {name} logs --tail {LOG_LINES}"]}


ACTIONS = {
    "docker_stack.diagnose": ("call", diagnose, (), True),
    "docker_stack.log": ("call", stack_log, ("name",), True),
}
