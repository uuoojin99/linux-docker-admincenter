"""첫 화면: 상자와 묶음, 서버 상태에 필요한 것을 한 번에 돌려준다. 조회만 한다. 표준 라이브러리만 사용.

화면이 5초마다 부른다. 컨테이너마다 자세한 정보를 읽는 일은 상태가 바뀌었거나 30초가 지난 것만 한다.
연결은 '같은 네트워크라 연결할 수 있음'을 뜻하며 화면이 networks 를 보고 그린다. 실제로 통신했다는 뜻이 아니다.
라벨과 환경변수에는 비밀값이 있을 수 있어 필요한 라벨만 읽고 값은 응답에 넣지 않는다.
"""
import re
import time

from . import hostinfo, metrics, problems, security, stack_jobs as sj, updates
from .container_actions import PROJECT
from .params import ActionError, only

TIERS = ("web", "app", "db")
HOST_WARNINGS = ("disk_low", "memory_low")
LOW_MEMORY = 200 * 1024 * 1024
HISTORY = 240    # 초. 상자의 작은 그래프


def _box(c, fact, seen, since, update):
    """문제의 화면 문구는 problem.<코드> 와 problem.<코드>.body. since: {(코드, 이름): 알림이 시작된 때}"""
    labels, ports = c.get("Labels") or {}, c.get("Ports") or []
    opened = sorted({(p["PublicPort"], p.get("PrivatePort"), p.get("Type"), security.scope(p.get("IP"))) for p in ports if p.get("PublicPort")}, key=str)
    is_db = bool({p.get("PrivatePort") for p in ports} & security.DB_PORTS)
    tier = labels.get("dac.tier") if labels.get("dac.tier") in TIERS else "db" if is_db else "web" if opened else "app"
    name, code = problems.name_of(c), problems.judge(c, fact, seen)
    problem = {"code": code, "level": problems.level(code), "since": since.get((code, name))} if code else None
    return {"id": c["Id"][:12], "name": name, "stack": labels.get(PROJECT), "service": labels.get("com.docker.compose.service"),
            "image": (fact["image"] or c.get("Image") or "").split("@")[0], "update": update, "state": c.get("State"), "health": problems.health(c), "since": fact["since"], "exit": fact["exit"], "limit": fact["limit"],
            "tier": tier, "networks": sorted((c.get("NetworkSettings") or {}).get("Networks") or {}),
            "ports": [dict(zip(("public", "private", "proto", "scope"), o)) for o in opened],
            "volumes": sorted({m["Name"] for m in c.get("Mounts") or [] if m.get("Type") == "volume" and m.get("Name")}),
            "managed": labels.get("dac.managed") == "true", "restricted": bool(fact["risks"]), "problem": problem}


def _numbers(ctx):
    """({이름: (cpu, mem, disk)}, {이름: [최근 cpu]}, 최근 일, {(알림, 이름): 시작}). 수집이 멈췄으면 옛 값을 지금 값처럼 보이지 않게 비운다."""
    try:
        with metrics.reading(ctx) as db:
            last = db.execute("SELECT MAX(ts) FROM raw WHERE name=?", (metrics.HOST,)).fetchone()[0]
            if not last or time.time() - last > 6 * metrics.STEP:
                return {}, {}, problems.NONE, {}
            now = {r[0]: r[1:] for r in db.execute("SELECT name, cpu, mem, disk FROM raw WHERE ts=?", (last,))}
            past = {}
            for name, cpu in db.execute("SELECT name, cpu FROM raw WHERE ts>? AND cpu IS NOT NULL ORDER BY ts", (last - HISTORY,)):
                past.setdefault(name, []).append(round(cpu, 1))
            since = {(c, n): at for c, n, at in db.execute("SELECT code, name, started FROM alerts WHERE ended IS NULL")}
            return now, past, problems.recent(db, last), since
    except ActionError:
        return {}, {}, problems.NONE, {}


def _host(ctx, now):
    mem = {k: int(v) * 1024 for k, v in re.findall(r"^(MemTotal|MemAvailable):\s+(\d+)", sj._read(ctx.host, "/proc/meminfo"), re.M)}
    free = mem.get("MemAvailable")
    warnings = [w for w, on in zip(HOST_WARNINGS, (ctx.host.free_bytes() < hostinfo.MIN_FREE, free is not None and free < LOW_MEMORY)) if on]
    cpu, used, disk = now.get(metrics.HOST, (None, None, None))
    return {"cpu": cpu, "mem": used, "mem_total": mem.get("MemTotal"), "disk": disk, "lan_ip": sj.server_lan_ip(ctx.host), "warnings": warnings}


def overview(ctx, p):
    only(p, [])
    rows = ctx.docker.containers()
    shown = problems.shown(rows)
    facts = problems.facts(ctx.host, ctx.docker, shown)
    now, past, seen, since = _numbers(ctx)
    boxes, state, built = [], updates.load(ctx.host), {}
    for c in shown:
        if c["Id"] in facts:
            b = _box(c, facts[c["Id"]], seen, since, updates.newer(ctx.host, ctx.docker, c, facts[c["Id"]]["image"], state, built))
            cpu, mem, _disk = now.get(b["name"], (None,) * 3) if b["state"] == "running" else (None,) * 3
            boxes.append({**b, "cpu": cpu, "mem": mem, "history": past.get(b["name"], []) if b["state"] == "running" else []})
    host = _host(ctx, now)
    stacks = [{**s, "problem": code, "backup": late} for s, code, late in problems.stacks(ctx.host, rows, host["lan_ip"], time.time())]
    return {"data": {"containers": boxes, "hidden": len(rows) - len(shown), "stacks": stacks, "host": host, "updates": updates.brief(state)}, "commands": ["docker ps -a"]}


ACTIONS = {"docker_container.overview": ("call", overview, (), True)}
