"""구성도: 컨테이너, 네트워크, 볼륨, 열린 포트의 연결. 조회만 한다. 표준 라이브러리만 사용.

선은 '같은 네트워크라 연결할 수 있음'을 뜻한다. 실제로 통신했다는 뜻이 아니다.
라벨과 환경변수에는 비밀값이 있을 수 있어 필요한 라벨 세 개만 읽는다.
"""
import ipaddress

from .container_actions import HEALTH_RE, PROJECT
from .params import only

TIERS = ("web", "app", "db")
DB_PORTS = {5432, 3306, 6379, 27017, 1433, 1521, 9200, 11211}
RISKS = {"db_open", "docker_socket", "host_network"}
SOCKETS = ("/var/run/docker.sock", "/run/docker.sock")
MAX = 200


def _scope(ip):
    """누가 접속할 수 있는가. 모르는 값이면 가장 넓게 본다."""
    try:
        a = ipaddress.ip_address(ip or "0.0.0.0")
    except ValueError:
        return "internet"
    return "local" if a.is_loopback else "lan" if a.is_private and not a.is_unspecified else "internet"


def _tier(labels, ports):
    """(역할, 추정인가)"""
    if labels.get("dac.tier") in TIERS:
        return labels["dac.tier"], False
    if {p.get("PrivatePort") for p in ports} & DB_PORTS:
        return "db", True
    return ("web" if any(p.get("PublicPort") for p in ports) else "app"), True


def _node(c):
    labels, ports = c.get("Labels") or {}, c.get("Ports") or []
    tier, guessed = _tier(labels, ports)
    nets = sorted((c.get("NetworkSettings") or {}).get("Networks") or {})
    mode = (c.get("HostConfig") or {}).get("NetworkMode")
    mounts = c.get("Mounts") or []
    opened = sorted({(p["PublicPort"], p.get("PrivatePort"), p.get("Type"), _scope(p.get("IP"))) for p in ports if p.get("PublicPort")}, key=str)
    health = HEALTH_RE.search(c.get("Status") or "")
    risks = []
    if tier == "db" and any(o[3] == "internet" for o in opened):
        risks.append("db_open")
    if any(m.get("Source") in SOCKETS for m in mounts):
        risks.append("docker_socket")
    if mode == "host" or "host" in nets:
        risks.append("host_network")
    return {"id": c["Id"][:12], "name": (c.get("Names") or ["?"])[0].lstrip("/"), "stack": labels.get(PROJECT), "service": labels.get("com.docker.compose.service"),
            "image": (c.get("Image") or "").split("@")[0], "state": c.get("State"), "health": health[1].replace("health: ", "") if health else None,
            "tier": tier, "guessed": guessed, "networks": nets, "ports": [dict(zip(("public", "private", "proto", "scope"), o)) for o in opened],
            "volumes": sorted({m["Name"] for m in mounts if m.get("Type") == "volume" and m.get("Name")}), "risks": risks}


def links(nodes):
    """같은 네트워크에 있는 컨테이너 쌍. 앞 역할 → 뒤 역할 방향으로 한 번씩만."""
    out = []
    order = {t: i for i, t in enumerate(TIERS)}
    for i, a in enumerate(nodes):
        for b in nodes[i + 1:]:
            both = sorted((set(a["networks"]) & set(b["networks"])) - {"none"})
            if both:
                x, y = sorted((a, b), key=lambda n: order[n["tier"]])
                out.append({"from": x["id"], "to": y["id"], "networks": both})
    return out


def topology(ctx, p):
    only(p, [])
    rows = sorted((_node(c) for c in ctx.docker.containers()), key=lambda n: n["name"])
    nets = {n["Name"]: bool(n.get("Internal")) for n in ctx.docker.networks()}
    nodes = rows[:MAX]
    return {"data": {"containers": nodes, "links": links(nodes), "networks": [{"name": k, "internal": v} for k, v in sorted(nets.items())],
                     "hidden": len(rows) - len(nodes)}, "commands": ["docker ps -a", "docker network ls"]}


ACTIONS = {"docker_topology.get": ("call", topology, (), True)}
