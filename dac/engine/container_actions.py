"""컨테이너 작업. 표준 라이브러리만 사용.

- 금지 설정(privileged, 호스트 네트워크, 도커 소켓 등)이 있는 컨테이너는 조회와 중지만 할 수 있고 켤 수 없다.
- 환경변수 값, 실행 인자는 비밀값일 수 있어 응답에 넣지 않는다.
"""
import re

from . import compose_text, policy
from .dockerapi import DockerError
from .params import CONTAINER_RE, ActionError, integer, only, text

HEALTH_RE = re.compile(r"\((healthy|unhealthy|health: starting)\)")
PROJECT = "com.docker.compose.project"


def _ports(c):
    seen = {}
    for p in c.get("Ports") or []:
        if p.get("PublicPort"):
            row = {"ip": p.get("IP"), "public": p["PublicPort"], "private": p.get("PrivatePort"), "proto": p.get("Type")}
            seen[tuple(row.values())] = row
    return list(seen.values())


def container_list(ctx, p):
    only(p, [])
    rows = []
    for c in ctx.docker.containers(all=True):
        labels = c.get("Labels") or {}
        health = HEALTH_RE.search(c.get("Status") or "")
        rows.append({
            "id": c.get("Id", "")[:12],
            "name": (c.get("Names") or ["?"])[0].lstrip("/"),
            "image": c.get("Image"),
            "state": c.get("State"),
            "status": c.get("Status"),
            "health": health[1].replace("health: ", "") if health else None,
            "ports": _ports(c),
            "created": c.get("Created"),
            "stack": labels.get(PROJECT),
            "managed": labels.get("dac.managed") == "true",
        })
    return {"data": rows, "commands": ["docker ps -a"]}


def _get(ctx, p):
    """(inspect 결과, 이름). 이후 요청은 여기서 얻은 전체 ID 로 한다 (그사이 같은 이름으로 새로 만든 것을 건드리지 않게)."""
    ref = text(p, "container", CONTAINER_RE)
    try:
        c = ctx.docker.inspect(ref)
    except DockerError as e:
        if e.status == 404:
            raise ActionError("container_not_found", ref) from None
        raise
    return c, (c.get("Name") or ref).lstrip("/")


def container_inspect(ctx, p):
    only(p, ["container"])
    c, name = _get(ctx, p)
    cfg, hc, st = c.get("Config") or {}, c.get("HostConfig") or {}, c.get("State") or {}
    labels = cfg.get("Labels") or {}
    nets = (c.get("NetworkSettings") or {}).get("Networks") or {}
    ports = [{"ip": b.get("HostIp"), "public": int(b["HostPort"]) if str(b.get("HostPort")).isdigit() else None,
              "private": int(k.split("/")[0]), "proto": k.split("/")[-1]}
             for k, bs in (hc.get("PortBindings") or {}).items() for b in bs or []]
    data = {
        "id": c["Id"][:12], "name": name, "image": cfg.get("Image"), "created": c.get("Created"),
        "state": st.get("Status"), "exit_code": st.get("ExitCode"), "error": st.get("Error") or None,
        "oom": bool(st.get("OOMKilled")), "started": st.get("StartedAt"), "finished": st.get("FinishedAt"),
        "health": (st.get("Health") or {}).get("Status"), "restarts": c.get("RestartCount"),
        "restart": (hc.get("RestartPolicy") or {}).get("Name") or "no",
        "memory": hc.get("Memory") or None, "cpus": (hc.get("NanoCpus") or 0) / 1e9 or None,
        "ports": ports, "env": [str(e).split("=", 1)[0] for e in cfg.get("Env") or []],
        "mounts": [{"type": m.get("Type"), "source": m.get("Name") or m.get("Source"), "target": m.get("Destination"),
                    "writable": bool(m.get("RW"))} for m in c.get("Mounts") or []],
        "networks": [{"name": n, "ip": (v or {}).get("IPAddress") or None} for n, v in nets.items()],
        "stack": labels.get(PROJECT), "managed": labels.get("dac.managed") == "true",
        "restricted": sorted({v["code"] for v in policy.check_container(c)}),
    }
    return {"data": data, "commands": [f"docker inspect {name}"]}


def container_yaml(ctx, p):
    """실제 설정을 Compose 글로 (보기 전용). 비밀로 보이는 값은 가린다."""
    only(p, ["container"])
    c, name = _get(ctx, p)
    try:
        image = ctx.docker.image(c["Image"])
    except DockerError:
        image = None
    return {"data": {"text": compose_text.from_inspect(c, image)}, "commands": [f"docker inspect {name}"]}


def container_logs(ctx, p):
    only(p, ["container", "tail"])
    ref = text(p, "container", CONTAINER_RE)
    tail = integer(p, "tail", 0, 5000, 100)
    try:
        stream, tty = ctx.docker.logs_stream(ref, tail=tail, follow=True)
    except DockerError as e:
        if e.status == 404:
            raise ActionError("container_not_found", ref) from None
        raise
    ctx.on_cancel(stream.close)
    try:
        yield {"event": "start", "commands": [f"docker logs -f --tail {tail} {ref}"]}
        for name, line in ctx.docker.iter_log_lines(stream, tty):
            yield {"event": "line", "stream": name, "line": line}
    finally:
        stream.close()


def _power(op):
    def fn(ctx, p):
        only(p, ["container"])
        c, name = _get(ctx, p)
        if op in ("start", "restart"):
            risky = policy.check_container(c)
            if risky:
                raise ActionError("policy_denied", risky)
        ctx.docker.container_post(c["Id"], op)
        return {"data": {"name": name}, "commands": [f"docker {op} {name}"]}
    return fn


def container_remove(ctx, p):
    """멈춘 컨테이너만 지운다. 저장 데이터(볼륨)는 남긴다."""
    only(p, ["container", "confirm"])
    c, name = _get(ctx, p)
    if p.get("confirm") != name:
        raise ActionError("invalid_param", "confirm")
    if (c.get("State") or {}).get("Status") in ("running", "paused", "restarting"):
        raise ActionError("container_running", name)
    ctx.docker.container_delete(c["Id"])
    return {"data": {"name": name}, "commands": [f"docker rm {name}"]}


# 이름: (종류, 함수, 기록할 값, 자주 부르는 조회인가)
ACTIONS = {
    "docker_container.list": ("call", container_list, (), True),
    "docker_container.inspect": ("call", container_inspect, ("container",), True),
    "docker_container.yaml": ("call", container_yaml, ("container",), True),
    "docker_container.logs": ("stream", container_logs, ("container", "tail"), False),
    **{f"docker_container.{op}": ("call", _power(op), ("container",), False)
       for op in ("start", "stop", "restart", "unpause")},
    "docker_container.remove": ("call", container_remove, ("container",), False),
}
