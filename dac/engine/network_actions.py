"""네트워크·볼륨·자원 정리. 표준 라이브러리만 사용.

정리는 미리보기만 여기서 만든다. 지우기는 항목마다 삭제 작업을 따로 부르므로 그때 쓰고 있는지 다시 확인하고,
미리보기에 없던 것이 함께 지워지지 않는다 (도커의 일괄 prune 은 쓰지 않는다).
"""
import ipaddress
import re

from .container_actions import _get as _container
from .dockerapi import DockerError
from .image_actions import _tags
from .params import CONTAINER_RE, STACK_RE, ActionError, only, text

SYSTEM = ("bridge", "host", "none")
CIDR_RE = re.compile(r"[0-9.]{7,15}/[0-9]{1,2}")
LABELS = {"dac.managed": "true"}
net = ipaddress.ip_network


def parse_routes(content):
    """/proc/net/route → 이 서버가 쓰는 대역 (기본 경로 제외)"""
    out = []
    for line in content.splitlines()[1:]:
        f = line.split()
        dest, mask = (int.from_bytes(bytes.fromhex(f[i])[::-1], "big") for i in (1, 7))
        if mask:
            out.append(net((dest, bin(mask).count("1")), strict=False))
    return out


def host_routes():
    try:
        with open("/proc/net/route", encoding="ascii") as f:
            return parse_routes(f.read())
    except (OSError, ValueError, IndexError):
        return []


def _name(c):
    return (c.get("Names") or ["?"])[0].lstrip("/")


def _users(ctx):
    """({네트워크: [컨테이너]}, {볼륨: [컨테이너]}, 컨테이너 목록). 멈춘 컨테이너도 쓰는 것으로 본다."""
    nets, vols = {}, {}
    rows = ctx.docker.containers(all=True)
    for c in rows:
        for n in (c.get("NetworkSettings") or {}).get("Networks") or {}:
            nets.setdefault(n, []).append(_name(c))
        for m in c.get("Mounts") or []:
            if m.get("Type") == "volume":
                vols.setdefault(m.get("Name"), []).append(_name(c))
    return nets, vols, rows


def _subnets(n):
    return [c["Subnet"] for c in (n.get("IPAM") or {}).get("Config") or [] if c.get("Subnet")]


# ---------------- 네트워크 ----------------
def network_list(ctx, p):
    only(p, [])
    used = _users(ctx)[0]
    rows = [{"name": n["Name"], "driver": n.get("Driver"), "subnets": _subnets(n), "internal": bool(n.get("Internal")),
             "system": n["Name"] in SYSTEM, "containers": sorted(used.get(n["Name"], [])),
             "stack": (n.get("Labels") or {}).get("com.docker.compose.project")} for n in ctx.docker.networks()]
    return {"data": sorted(rows, key=lambda r: (r["system"], r["name"])), "commands": ["docker network ls"]}


def _network(ctx, p):
    ref = text(p, "network", CONTAINER_RE)
    n = next((x for x in ctx.docker.networks() if x["Name"] == ref), None)
    if n is None:
        raise ActionError("network_not_found", ref)
    return n


def network_create(ctx, p):
    only(p, ["name", "subnet", "internal"])
    name = text(p, "name", STACK_RE)
    if not isinstance(p.get("internal"), bool):
        raise ActionError("invalid_param", "internal")
    subnet = p.get("subnet")
    if subnet is not None:
        text(p, "subnet", CIDR_RE)
        try:
            want = net(subnet)
        except ValueError:
            raise ActionError("invalid_param", "subnet") from None
        if not want.is_private or not 16 <= want.prefixlen <= 29:
            raise ActionError("invalid_param", "subnet")
    existing = ctx.docker.networks()
    if any(n["Name"] == name for n in existing):   # 도커는 같은 이름을 여러 개 허용한다
        raise ActionError("name_in_use", name)
    if subnet is not None:
        clash = [f"{n['Name']} {s}" for n in existing for s in _subnets(n) if ":" not in s and want.overlaps(net(s, strict=False))]
        clash = clash or [str(r) for r in host_routes() if want.overlaps(r)]
        if clash:
            raise ActionError("subnet_conflict", ", ".join(clash))
    body = {"Name": name, "Driver": "bridge", "Internal": p["internal"], "Labels": LABELS}
    if subnet:
        body["IPAM"] = {"Config": [{"Subnet": subnet}]}
    ctx.docker.request("POST", "/networks/create", body=body)
    flags = (" --internal" if p["internal"] else "") + (f" --subnet {subnet}" if subnet else "")
    return {"data": {"name": name}, "commands": [f"docker network create{flags} {name}"]}


def network_remove(ctx, p):
    only(p, ["network", "confirm"])
    if p.get("confirm") != text(p, "network", CONTAINER_RE):
        raise ActionError("invalid_param", "confirm")
    n = _network(ctx, p)
    name = n["Name"]
    if name in SYSTEM:
        raise ActionError("network_system", name)
    users = _users(ctx)[0].get(name)
    if users:
        raise ActionError("network_in_use", ", ".join(sorted(users)))
    ctx.docker.delete("networks", n["Id"])
    return {"data": {"name": name}, "commands": [f"docker network rm {name}"]}


def _attach(op):
    def fn(ctx, p):
        only(p, ["network", "container"])
        text(p, "container", CONTAINER_RE)
        n = _network(ctx, p)
        if op == "connect" and n.get("Driver") != "bridge":   # host, none, macvlan(서버 랜카드에 직접 연결) 등
            code = "host_network" if n.get("Driver") == "host" else "network_driver"
            raise ActionError("policy_denied", [{"code": code, "service": None, "detail": n["Name"]}])
        c, cname = _container(ctx, p)
        ctx.docker.request("POST", f"/networks/{n['Id']}/{op}", body={"Container": c["Id"]})
        return {"data": {"name": cname}, "commands": [f"docker network {op} {n['Name']} {cname}"]}
    return fn


# ---------------- 볼륨 ----------------
def volume_list(ctx, p):
    only(p, [])
    used = _users(ctx)[1]
    rows = [{"name": v["Name"], "driver": v.get("Driver"), "created": v.get("CreatedAt"), "containers": sorted(used.get(v["Name"], [])),
             "managed": (v.get("Labels") or {}).get("dac.managed") == "true",
             "stack": (v.get("Labels") or {}).get("com.docker.compose.project")} for v in ctx.docker.volumes()]
    return {"data": sorted(rows, key=lambda r: r["name"]), "commands": ["docker volume ls"]}


def volume_sizes(ctx, p):
    """크기 계산은 오래 걸릴 수 있어 목록과 따로 부른다."""
    only(p, [])
    return {"data": _volume_sizes(ctx.docker.disk_usage()), "commands": ["docker system df -v"]}


def _volume_sizes(df):
    out = {}
    for v in df.get("Volumes") or []:
        size = (v.get("UsageData") or {}).get("Size", -1)
        out[v["Name"]] = size if size >= 0 else None   # -1 은 모른다는 뜻
    return out


def volume_create(ctx, p):
    """드라이버와 옵션은 고를 수 없다 (옵션으로 서버 폴더를 연결할 수 있다)."""
    only(p, ["name"])
    name = text(p, "name", STACK_RE)
    try:
        ctx.docker.volume(name)
        raise ActionError("name_in_use", name)
    except DockerError as e:
        if e.status != 404:
            raise
    ctx.docker.request("POST", "/volumes/create", body={"Name": name, "Driver": "local", "Labels": LABELS})
    return {"data": {"name": name}, "commands": [f"docker volume create {name}"]}


def volume_remove(ctx, p):
    only(p, ["volume", "confirm"])
    name = text(p, "volume", CONTAINER_RE)
    if p.get("confirm") != name:
        raise ActionError("invalid_param", "confirm")
    users = _users(ctx)[1].get(name)
    if users:
        raise ActionError("volume_in_use", ", ".join(sorted(users)))
    try:
        ctx.docker.delete("volumes", name, {"force": "0"})
    except DockerError as e:
        code = {404: "volume_not_found", 409: "volume_in_use"}.get(e.status)
        if code:
            raise ActionError(code, e.message[:300]) from None
        raise
    return {"data": {"name": name}, "commands": [f"docker volume rm {name}"]}


# ---------------- 자원 정리 ----------------
def cleanup_preview(ctx, p):
    """지금 아무도 쓰지 않는 것. 멈춘 컨테이너가 쓰는 이미지·볼륨·네트워크는 쓰는 것으로 본다."""
    only(p, [])
    nets, vols, rows = _users(ctx)
    df = ctx.docker.disk_usage()
    rw = {c["Id"]: c.get("SizeRw") or 0 for c in df.get("Containers") or []}
    sizes = _volume_sizes(df)
    images_used = {c.get("ImageID") for c in rows}
    images = []
    for i in df.get("Images") or []:
        if i["Id"] in images_used:
            continue
        own = max(0, (i.get("Size") or 0) - max(0, i.get("SharedSize") or 0))   # 다른 이미지와 함께 쓰는 부분은 남는다
        tags = sorted(_tags(i))
        images += [{"name": t, "size": own if n == 0 else 0, "untagged": False} for n, t in enumerate(tags)] \
            or [{"name": i["Id"], "size": own, "untagged": True}]
    data = {
        "containers": [{"id": c["Id"][:12], "name": _name(c), "size": rw.get(c["Id"], 0), "status": c.get("Status")}
                       for c in rows if c.get("State") in ("exited", "created", "dead")],
        "images": images,
        "networks": [{"name": n["Name"], "size": 0} for n in ctx.docker.networks() if n["Name"] not in SYSTEM and n["Name"] not in nets],
        "volumes": [{"name": v["Name"], "size": sizes.get(v["Name"])} for v in ctx.docker.volumes() if v["Name"] not in vols],
        "cache": sum(b.get("Size") or 0 for b in df.get("BuildCache") or [] if not b.get("InUse") and not b.get("Shared")),
    }
    return {"data": data, "commands": ["docker system df -v"]}


def prune_cache(ctx, p):
    only(p, [])
    r = ctx.docker.request("POST", "/build/prune", query={"all": "1"}, timeout=80) or {}
    return {"data": {"reclaimed": r.get("SpaceReclaimed") or 0}, "commands": ["docker builder prune -a"]}


ACTIONS = {
    "docker_network.list": ("call", network_list, (), True),
    "docker_network.create": ("call", network_create, ("name", "subnet", "internal"), False),
    "docker_network.remove": ("call", network_remove, ("network",), False),
    "docker_network.connect": ("call", _attach("connect"), ("network", "container"), False),
    "docker_network.disconnect": ("call", _attach("disconnect"), ("network", "container"), False),
    "docker_volume.list": ("call", volume_list, (), True),
    "docker_volume.sizes": ("call", volume_sizes, (), True),
    "docker_volume.create": ("call", volume_create, ("name",), False),
    "docker_volume.remove": ("call", volume_remove, ("volume",), False),
    "docker_system.cleanup_preview": ("call", cleanup_preview, (), True),
    "docker_system.prune_cache": ("call", prune_cache, (), False),
}
