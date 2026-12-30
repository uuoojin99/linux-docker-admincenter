"""컨테이너 작업. 표준 라이브러리만 사용.

- 금지 설정(privileged, 호스트 네트워크, 도커 소켓 등)이 있는 컨테이너는 조회와 중지만 할 수 있고 켤 수 없다.
- 환경변수 값, 실행 인자는 비밀값일 수 있어 응답에 넣지 않는다.
"""
import re

from . import compose_text, policy
from .dockerapi import DockerError
from .params import CONTAINER_RE, RESTART, STACK_RE, ActionError, choice, integer, is_image, number, only, text

ENV_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
KEY_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
TARGET_RE = re.compile(r"(?:/[A-Za-z0-9_.@+-]{1,100}){1,20}")
HEALTH_RE = re.compile(r"\((healthy|unhealthy|health: starting)\)")
PROJECT = "com.docker.compose.project"
MB = 2 ** 20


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


def container_rename(ctx, p):
    only(p, ["container", "name"])
    new = text(p, "name", CONTAINER_RE)
    c, name = _get(ctx, p)
    if ((c.get("Config") or {}).get("Labels") or {}).get(PROJECT):   # 이름이 바뀌면 묶음(compose)이 찾지 못한다
        raise ActionError("container_in_stack", name)
    try:
        ctx.docker.container_post(c["Id"], "rename", {"name": new})
    except DockerError as e:
        if e.status == 409:
            raise ActionError("name_in_use", new) from None
        raise
    return {"data": {"name": new}, "commands": [f"docker rename {name} {new}"]}


def container_update(ctx, p):
    """실행 중에 바꿀 수 있는 것만. None 은 그대로 둔다는 뜻이다."""
    only(p, ["container", "memory_mb", "cpus", "restart"])
    body, flags = _limits(p)
    if p.get("restart") is not None:
        body["RestartPolicy"] = {"Name": choice(p, "restart", RESTART)}
        flags.append(f"--restart {p['restart']}")
    if not body:
        raise ActionError("invalid_param", "nothing to change")
    c, name = _get(ctx, p)
    ctx.docker.container_post(c["Id"], "update", body=body)
    return {"data": {"name": name}, "commands": [" ".join(["docker update", *flags, name])]}


def _limits(p):
    body, flags = {}, []
    if p.get("memory_mb") is not None:
        mem = integer(p, "memory_mb", 6, 4 * 2 ** 20, None)
        body.update(Memory=mem * MB, MemorySwap=2 * mem * MB)   # 도커 기본과 같게 스왑 포함 두 배
        flags.append(f"--memory {mem}m --memory-swap {2 * mem}m")
    if p.get("cpus") is not None:
        cpus = number(p, "cpus", 0.01, 1024)
        body["NanoCpus"] = round(cpus * 1e9)
        flags.append(f"--cpus {cpus:g}")
    return body, flags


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


# ---------------- 만들기 ----------------
def _rows(p, key, fields, limit=50):
    v = p.get(key, [])
    if not isinstance(v, list) or len(v) > limit or any(not isinstance(r, dict) or set(r) != set(fields) for r in v):
        raise ActionError("invalid_param", key)
    return v


def container_create(ctx, p):
    """만들고 바로 켠다. 켜지지 않으면 만든 것을 지우고 이유를 알린다."""
    only(p, ["name", "image", "ports", "exposure", "env", "volumes", "restart", "memory_mb", "cpus"])
    name = text(p, "name", STACK_RE)
    image = p.get("image")
    if not is_image(image):
        raise ActionError("invalid_param", "image")
    exposure = choice(p, "exposure", ("local", "internet"))
    restart = choice(p, "restart", RESTART)
    limits, limit_flags = _limits(p)
    host_ip = "127.0.0.1" if exposure == "local" else "0.0.0.0"
    cmd = ["docker run -d", f"--name {name}", f"--restart {restart}", *limit_flags]

    ports = {}
    for r in _rows(p, "ports", ("host", "container", "proto")):
        key = f"{integer(r, 'container', 1, 65535, None)}/{choice(r, 'proto', ('tcp', 'udp'))}"
        bind = {"HostIp": host_ip, "HostPort": str(integer(r, "host", 1, 65535, None))}
        if bind in ports.setdefault(key, []):
            raise ActionError("invalid_param", "ports")
        ports[key].append(bind)
        cmd.append(f"-p {host_ip}:{r['host']}:{key}")
    env = {}
    for r in _rows(p, "env", ("name", "value"), 200):
        value = r["value"]
        if not isinstance(value, str) or len(value) > 32768 or "\0" in value:
            raise ActionError("invalid_param", "env")
        env[text(r, "name", ENV_RE)] = value
    cmd += [f"-e {k}=***" for k in env]
    volumes = {}
    for r in _rows(p, "volumes", ("key", "target")):
        target = text(r, "target", TARGET_RE)
        if {".", ".."} & set(target.split("/")) or target in volumes.values():
            raise ActionError("invalid_param", "target")
        volumes[text(r, "key", KEY_RE)] = target
    cmd += [f"-v {name}_{k}:{t}" for k, t in volumes.items()]

    # 화면에서 고를 수 있는 것은 모두 안전한 것뿐이지만, 배포와 같은 정책을 한 번 더 거친다
    res = policy.check_compose({"name": name, "services": {name: {
        "image": image, "restart": restart, "environment": env, "mem_limit": limits.get("Memory"),
        "ports": [{"target": k, "published": b["HostPort"], "host_ip": b["HostIp"]} for k, bs in ports.items() for b in bs],
        "volumes": [{"type": "volume", "source": k, "target": t} for k, t in volumes.items()]}},
        "volumes": {k: {} for k in volumes}}, name, stacks_dir=ctx.settings["stacks_dir"], exposure=exposure)
    if not res["ok"]:
        raise ActionError("policy_denied", res["violations"])
    _check_volumes(ctx, [f"{name}_{k}" for k in volumes])

    body = {"Image": image, "Env": [f"{k}={v}" for k, v in env.items()], "Labels": {"dac.managed": "true"},
            "ExposedPorts": {k: {} for k in ports},
            "HostConfig": {"PortBindings": ports, "RestartPolicy": {"Name": restart}, **limits,
                           "Mounts": [{"Type": "volume", "Source": f"{name}_{k}", "Target": t,
                                       "VolumeOptions": {"Labels": {"dac.managed": "true"}}} for k, t in volumes.items()]}}
    try:
        cid = ctx.docker.container_create(name, body)["Id"]
    except DockerError as e:
        code = {404: "image_not_found", 409: "name_in_use"}.get(e.status)
        if code:
            raise ActionError(code, image if e.status == 404 else name) from None
        raise
    try:
        ctx.docker.container_post(cid, "start")
    except DockerError:
        ctx.docker.container_delete(cid)
        raise
    return {"data": {"name": name, "id": cid[:12], "warnings": res["warnings"]}, "commands": [" ".join([*cmd, image])]}


def _check_volumes(ctx, names):
    """같은 이름의 볼륨이 이미 있으면 DAC 가 만든 보통 볼륨일 때만 쓴다 (호스트 폴더를 가리키는 볼륨일 수 있다)."""
    out = []
    for n in names:
        try:
            v = ctx.docker.volume(n)
        except DockerError as e:
            if e.status == 404:
                continue
            raise
        opts = v.get("Options") or {}
        if "device" in opts or "bind" in str(opts.get("o", "")).split(","):
            out.append({"code": "volume_driver_opts", "service": None, "detail": n})
        elif (v.get("Labels") or {}).get("dac.managed") != "true" or v.get("Driver") != "local":
            out.append({"code": "volume_external", "service": None, "detail": n})
    if out:
        raise ActionError("policy_denied", out)


# 이름: (종류, 함수, 기록할 값, 자주 부르는 조회인가). 환경변수는 기록하지 않는다
ACTIONS = {
    "docker_container.list": ("call", container_list, (), True),
    "docker_container.inspect": ("call", container_inspect, ("container",), True),
    "docker_container.yaml": ("call", container_yaml, ("container",), True),
    "docker_container.logs": ("stream", container_logs, ("container", "tail"), False),
    **{f"docker_container.{op}": ("call", _power(op), ("container",), False)
       for op in ("start", "stop", "restart", "pause", "unpause", "kill")},
    "docker_container.rename": ("call", container_rename, ("container", "name"), False),
    "docker_container.update": ("call", container_update, ("container", "memory_mb", "restart"), False),
    "docker_container.remove": ("call", container_remove, ("container",), False),
    "docker_container.create": ("call", container_create, ("name", "image", "exposure", "restart", "memory_mb"), False),
}
