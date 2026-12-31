"""무엇이 고장이고 무엇을 살펴봐야 하는가. 첫 화면과 '상태와 알림'이 이 판정 하나를 함께 쓴다. 조회만 한다. 표준 라이브러리만 사용.

bad  = 고장: 지금 쓸 수 없거나 되풀이해 꺼진다
warn = 살펴볼 것: 쓸 수는 있지만 위험한 설정이거나 곧 문제가 될 수 있다
컨테이너 하나에는 가장 급한 것 하나만 붙인다. 두 화면의 수가 같아지고, 고칠 일도 하나씩 보인다.
"""
import re
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from . import policy, schedule, security, stack_jobs as sj
from .container_actions import HEALTH_RE
from .dockerapi import DockerError

BAD = ("restarting", "oom", "crashed", "unhealthy")   # 앞의 것이 급하다
NOTICE = ("memory_near", "oom_recent")
RISKS = ("docker_socket", "privileged", "db_open", "host_network")   # 여러 개면 앞의 것을 보인다. 그 밖의 정책 코드가 뒤에 온다
STACK = ("failed", "missing", "address_changed", "no_lan", "backup_failed", "backup_late")
NORMAL_EXIT = (0, 137, 143)
CRASHES, CRASH_WINDOW, OOM_WINDOW = 3, 600, 3600
NEAR, NEAR_FOR = 0.9, 60   # 메모리가 제한의 90% 이상인 채로 1분이 지나면
MAX = 300        # 이만큼까지만 본다
KEEP = 30        # 초. 상태가 그대로여도 이만큼 지나면 다시 읽는다 (밖에서 메모리 제한을 바꾼 것 등)
EXIT_RE = re.compile(r"\((\d+)\)")
NONE = SimpleNamespace(crash=frozenset(), oom=frozenset(), mem={})


def level(code):
    return "bad" if code in BAD or code in ("failed", "docker_down") else "warn"


def name_of(c):
    return (c.get("Names") or ["?"])[0].lstrip("/")


def shown(rows):
    return sorted(rows, key=name_of)[:MAX]


# ---------------- 자세한 정보 ----------------
def facts(host, docker, rows, keep=KEEP):
    """{ID: 자세한 정보에서 꺼낸 것}. 그대로인 것은 앞에서 읽은 것을 쓴다. 첫 화면과 수집기가 함께 쓴다."""
    old, now, new, todo = host.__dict__.get("seen", {}), time.monotonic(), {}, []
    for i, c in enumerate(rows):
        key = (c.get("State"), (EXIT_RE.findall(c.get("Status") or "") or [None])[0], (c.get("Names") or [None])[0])
        had = old.get(c["Id"])
        if had and had[0] == key and had[1] + keep > now:
            new[c["Id"]] = had
        else:
            todo.append((c["Id"], key, now if had else now - KEEP * (0.5 - (i % 10) / 20)))   # 한꺼번에 다시 읽지 않게 나눈다

    def read(job):
        cid, key, at = job
        try:
            return cid, (key, at, fact(docker.inspect(cid)))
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
    host.seen = new
    return {cid: v[2] for cid, v in new.items()}


def fact(c):
    st, hc = c.get("State") or {}, c.get("HostConfig") or {}
    ended = st.get("Status") in ("exited", "dead")
    return {"limit": hc.get("Memory") or None, "since": st.get("FinishedAt") if ended else st.get("StartedAt"),
            "image": (c.get("Config") or {}).get("Image"), "exit": st.get("ExitCode") if ended else None, "oom": ended and bool(st.get("OOMKilled")),
            "risks": sorted({v["code"] for v in policy.check_container(c)})}


def health(row):
    m = HEALTH_RE.search(row.get("Status") or "")
    return m[1].replace("health: ", "") if m else None


# ---------------- 판정 ----------------
def recent(db, now):
    """최근 일에서: 되풀이해 꺼진 이름, 메모리가 모자랐던 이름, {1분 넘게 모은 이름: 그동안 가장 적게 쓴 메모리}"""
    crash = db.execute(f"SELECT name FROM events WHERE action='die' AND code NOT IN {NORMAL_EXIT} AND ns>? GROUP BY name HAVING COUNT(*)>=?",
                       (int((now - CRASH_WINDOW) * 1e9), CRASHES)).fetchall()
    oom = db.execute("SELECT DISTINCT name FROM events WHERE action='oom' AND ns>?", (int((now - OOM_WINDOW) * 1e9),)).fetchall()
    mem = db.execute("SELECT name, MIN(mem) FROM raw WHERE ts>? AND ts<=? AND mem IS NOT NULL GROUP BY name HAVING MIN(ts)<=?",
                     (int(now) - NEAR_FOR - 10, int(now), int(now) - NEAR_FOR)).fetchall()
    return SimpleNamespace(crash={r[0] for r in crash}, oom={r[0] for r in oom}, mem=dict(mem))


def broken(state, well, f, crashed):
    """고장이면 코드, 아니면 None. well: healthy | unhealthy | starting | None"""
    if state == "restarting" or state == "running" and crashed:
        return "restarting"
    if f["oom"]:
        return "oom"
    if state == "dead" or f["exit"] not in (*NORMAL_EXIT, None):
        return "crashed"
    return "unhealthy" if state == "running" and well == "unhealthy" else None


def risks(row, f):
    found = set(f["risks"])
    if any(p.get("PublicPort") and p.get("PrivatePort") in security.DB_PORTS and security.scope(p.get("IP")) == "internet" for p in row.get("Ports") or []):
        found.add("db_open")
    return [r for r in RISKS if r in found] + sorted(found - set(RISKS))


def judge(row, f, seen=NONE):
    """컨테이너 하나의 가장 급한 문제 코드. 없으면 None"""
    name, up = name_of(row), row.get("State") == "running"
    code = broken(row.get("State"), health(row), f, name in seen.crash)
    if code:
        return code
    if up and f["limit"] and seen.mem.get(name, 0) >= NEAR * f["limit"]:
        return "memory_near"
    if up and name in seen.oom:
        return "oom_recent"
    return next(iter(risks(row, f)), None)


def stacks(host, rows, lan, now):
    """묶음마다 (화면에 줄 것, 문제 코드, 백업 문제 코드)"""
    late = {n: c for c, n in schedule.warnings(host, now)}
    for s, meta, cs in sj.stacks(SimpleNamespace(host=host), rows):
        code = "failed" if meta["status"] == "failed" else None
        if meta["status"] == "ready":
            if len(cs) < sj._count(host, meta["name"]):
                code = "missing"
            elif s["state"] != "stopped" and sj.moved(meta, sj.load_cfg(host, meta["name"]), lan):
                code = "address_changed" if lan else "no_lan"
        yield s, code, late.get(s["name"])
