"""첫 화면: 상자와 묶음, 서버 상태에 필요한 것을 한 번에 돌려준다. 조회만 한다. 표준 라이브러리만 사용.

화면이 5초마다 부른다. 컨테이너마다 자세한 정보를 읽는 일은 상태가 바뀌었거나 30초가 지난 것만 한다.
연결은 '같은 네트워크라 연결할 수 있음'을 뜻하며 화면이 networks 를 보고 그린다. 실제로 통신했다는 뜻이 아니다.
라벨과 환경변수에는 비밀값이 있을 수 있어 필요한 라벨만 읽고 값은 응답에 넣지 않는다.
"""
import re
import time
from concurrent.futures import ThreadPoolExecutor

from . import hostinfo, metrics, policy, schedule, security, stack_jobs as sj
from .container_actions import HEALTH_RE, PROJECT
from .dockerapi import DockerError
from .params import ActionError, only

TIERS = ("web", "app", "db")
# 코드 → bad(고장) | warn(살펴볼 것). 화면 문구는 problem.<코드> 와 problem.<코드>.body
PROBLEMS = {"restarting": "bad", "oom": "bad", "crashed": "bad", "unhealthy": "bad"}
STACK_PROBLEMS = ("failed", "missing", "address_changed", "no_lan", "backup_failed", "backup_late")
HOST_WARNINGS = ("disk_low", "memory_low")
RISKS = ("docker_socket", "privileged", "db_open", "host_network")   # 여러 개면 앞의 것을 상자에 보인다
LOW_MEMORY = 200 * 1024 * 1024
MAX = 300
KEEP = 30        # 초. 상태가 그대로여도 이만큼 지나면 다시 읽는다 (밖에서 메모리 제한을 바꾼 것 등)
HISTORY = 240    # 초. 상자의 작은 그래프
EXIT_RE = re.compile(r"\((\d+)\)")


def _facts(ctx, rows):
    """{ID: 자세한 정보에서 꺼낸 것}. 그대로인 것은 앞에서 읽은 것을 쓴다."""
    old, now, new, todo = ctx.host.__dict__.get("seen", {}), time.monotonic(), {}, []
    for i, c in enumerate(rows):
        key = (c.get("State"), (EXIT_RE.findall(c.get("Status") or "") or [None])[0], (c.get("Names") or [None])[0])
        had = old.get(c["Id"])
        if had and had[0] == key and had[1] > now:
            new[c["Id"]] = had
        else:
            todo.append((c["Id"], key, now + KEEP * (1 if had else 0.5 + (i % 10) / 20)))   # 한꺼번에 다시 읽지 않게 나눈다

    def read(job):
        cid, key, until = job
        try:
            return cid, (key, until, _fact(ctx.docker.inspect(cid)))
        except DockerError as e:
            if e.status == 404:   # 보는 사이에 지워짐
                return cid, None
            raise
    if len(todo) > 8:
        with ThreadPoolExecutor(8) as pool:
            got = list(pool.map(read, todo))
    else:
        got = [read(j) for j in todo]
    new.update({cid: v for cid, v in got if v})
    ctx.host.seen = new
    return {cid: v[2] for cid, v in new.items()}


def _fact(c):
    st, hc = c.get("State") or {}, c.get("HostConfig") or {}
    ended = st.get("Status") in ("exited", "dead")
    return {"limit": hc.get("Memory") or None, "since": st.get("FinishedAt") if ended else st.get("StartedAt"),
            "exit": st.get("ExitCode") if ended else None, "oom": ended and bool(st.get("OOMKilled")),
            "risks": sorted({v["code"] for v in policy.check_container(c)})}


def _problem(state, health, fact, risks):
    code = "restarting" if state == "restarting" else "oom" if fact["oom"] else \
        "crashed" if state == "dead" or fact["exit"] not in (*metrics.NORMAL_EXIT, None) else "unhealthy" if health == "unhealthy" and state == "running" else None
    if code:
        return {"code": code, "level": PROBLEMS[code]}
    return {"code": risks[0], "level": "warn"} if risks else None


def _box(c, fact):
    labels, ports = c.get("Labels") or {}, c.get("Ports") or []
    opened = sorted({(p["PublicPort"], p.get("PrivatePort"), p.get("Type"), security.scope(p.get("IP"))) for p in ports if p.get("PublicPort")}, key=str)
    is_db = bool({p.get("PrivatePort") for p in ports} & security.DB_PORTS)
    tier = labels.get("dac.tier") if labels.get("dac.tier") in TIERS else "db" if is_db else "web" if opened else "app"
    health = HEALTH_RE.search(c.get("Status") or "")
    health = health[1].replace("health: ", "") if health else None
    risks = set(fact["risks"]) | ({"db_open"} if any(o[1] in security.DB_PORTS and o[3] == "internet" for o in opened) else set())
    risks = [r for r in RISKS if r in risks] + sorted(risks - set(RISKS))
    return {"id": c["Id"][:12], "name": (c.get("Names") or ["?"])[0].lstrip("/"), "stack": labels.get(PROJECT), "service": labels.get("com.docker.compose.service"),
            "image": (c.get("Image") or "").split("@")[0], "state": c.get("State"), "health": health, "since": fact["since"], "exit": fact["exit"], "limit": fact["limit"],
            "tier": tier, "networks": sorted((c.get("NetworkSettings") or {}).get("Networks") or {}),
            "ports": [dict(zip(("public", "private", "proto", "scope"), o)) for o in opened],
            "volumes": sorted({m["Name"] for m in c.get("Mounts") or [] if m.get("Type") == "volume" and m.get("Name")}),
            "managed": labels.get("dac.managed") == "true", "restricted": bool(fact["risks"]), "problem": _problem(c.get("State"), health, fact, risks)}


def _numbers(ctx):
    """({이름: (cpu, mem, disk)}, {이름: [최근 cpu]}). 수집이 멈췄으면 옛 값을 지금 값처럼 보이지 않게 비운다."""
    try:
        with metrics.reading(ctx) as db:
            last = db.execute("SELECT MAX(ts) FROM raw WHERE name=?", (metrics.HOST,)).fetchone()[0]
            if not last or time.time() - last > 6 * metrics.STEP:
                return {}, {}
            now = {r[0]: r[1:] for r in db.execute("SELECT name, cpu, mem, disk FROM raw WHERE ts=?", (last,))}
            past = {}
            for name, cpu in db.execute("SELECT name, cpu FROM raw WHERE ts>? AND cpu IS NOT NULL ORDER BY ts", (last - HISTORY,)):
                past.setdefault(name, []).append(round(cpu, 1))
            return now, past
    except ActionError:
        return {}, {}


def _host(ctx, now):
    mem = {k: int(v) * 1024 for k, v in re.findall(r"^(MemTotal|MemAvailable):\s+(\d+)", sj._read(ctx.host, "/proc/meminfo"), re.M)}
    free = mem.get("MemAvailable")
    warnings = [w for w, on in zip(HOST_WARNINGS, (ctx.host.free_bytes() < hostinfo.MIN_FREE, free is not None and free < LOW_MEMORY)) if on]
    cpu, used, disk = now.get(metrics.HOST, (None, None, None))
    return {"cpu": cpu, "mem": used, "mem_total": mem.get("MemTotal"), "disk": disk, "lan_ip": sj.server_lan_ip(ctx.host), "warnings": warnings}


def _stacks(ctx, rows, lan):
    late = {n: c for c, n in schedule.warnings(ctx.host, time.time())}
    out = []
    for s, meta, cs in sj.stacks(ctx, rows):
        code = "failed" if meta["status"] == "failed" else None
        if meta["status"] == "ready":
            if len(cs) < sj._count(ctx.host, meta["name"]):
                code = "missing"
            elif s["state"] != "stopped" and sj.moved(meta, sj.load_cfg(ctx.host, meta["name"]), lan):
                code = "address_changed" if lan else "no_lan"
        out.append({**s, "problem": code, "backup": late.get(s["name"])})
    return out


def overview(ctx, p):
    only(p, [])
    rows = ctx.docker.containers()
    shown = sorted(rows, key=lambda c: (c.get("Names") or ["?"])[0])[:MAX]
    facts = _facts(ctx, shown)
    now, past = _numbers(ctx)
    boxes = []
    for c in shown:
        if c["Id"] in facts:
            b = _box(c, facts[c["Id"]])
            cpu, mem, _disk = now.get(b["name"], (None,) * 3) if b["state"] == "running" else (None,) * 3
            boxes.append({**b, "cpu": cpu, "mem": mem, "history": past.get(b["name"], []) if b["state"] == "running" else []})
    host = _host(ctx, now)
    return {"data": {"containers": boxes, "hidden": len(rows) - len(shown), "stacks": _stacks(ctx, rows, host["lan_ip"]), "host": host}, "commands": ["docker ps -a"]}


ACTIONS = {"docker_container.overview": ("call", overview, (), True)}
