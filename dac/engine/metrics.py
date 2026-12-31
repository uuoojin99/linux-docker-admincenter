"""지표·이벤트·알림. 중개 서비스 안의 수집기 하나만 모으고 SQLite 에 쓴다. 표준 라이브러리만 사용.

  raw  10초 값   24시간 보관
  m1   1분 평균   7일
  h1   1시간 평균 90일

이름: '' = 서버 전체, '@dac' = 중개 서비스 자신(메모리만), 그 밖 = 컨테이너 이름.
컨테이너는 업데이트하면 다시 만들어지므로 ID 가 아니라 이름으로 이어서 기록한다.
"""
import contextlib
import os
import re
import shutil
import sqlite3
import sys
import threading
import time

from . import problems, stack_jobs as sj
from .container_actions import PROJECT
from .dockerapi import DockerError
from .params import CONTAINER_RE, ActionError, integer, only

DB = "/var/lib/dac-broker/metrics.db"
HOST, SELF = "", "@dac"
STEP = 10
KEEP = {"raw": 86400, "m1": 7 * 86400, "h1": 90 * 86400}
COLS = ("cpu", "mem", "rx", "tx", "disk")   # cpu·disk 는 서버 전체에 대한 %, mem 은 바이트, rx·tx 는 초당 바이트
PERIODS = {"hour": ("raw", 3600, 10), "day": ("m1", 86400, 300), "week": ("m1", 7 * 86400, 1800), "quarter": ("h1", 90 * 86400, 6 * 3600)}
MAX_CONTAINERS = 200
MAX_EVENTS = 5000
MAX_MARKS = 40      # 그래프 하나에 표시하는 때
SAME_CHANGE = 120   # 초. 설정을 바꾸기 이만큼 전에 켜진 것은 그 변경 때문으로 본다
EVENTS = ("create", "start", "die", "oom", "health_status", "pause", "unpause", "destroy")
# 문구가 alert.<코드>.title / .body 에 있는 것. 그 밖의 코드(묶음의 문제, 위험한 설정)는 problem.<코드> 를 쓴다
ALERTS = {*problems.BAD, *problems.NOTICE, "disk", "docker_down", "backup_failed", "backup_late"}
COUNTED = sorted(ALERTS | set(problems.STACK))   # 메뉴의 숫자. 위험한 설정은 늘 있는 것이라 세지 않는다
DISK_ON, DISK_OFF = 80, 78   # 80% 근처에서 켜졌다 꺼졌다 하지 않게
KEEP_FACTS = 300   # 초. 상태가 바뀌지 않은 컨테이너의 자세한 정보를 수집기가 다시 읽는 간격

SCHEMA = """
CREATE TABLE IF NOT EXISTS raw (name TEXT, ts INTEGER, cpu REAL, mem REAL, rx REAL, tx REAL, disk REAL, PRIMARY KEY (name, ts)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS m1 (name TEXT, ts INTEGER, cpu REAL, mem REAL, rx REAL, tx REAL, disk REAL, PRIMARY KEY (name, ts)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS h1 (name TEXT, ts INTEGER, cpu REAL, mem REAL, rx REAL, tx REAL, disk REAL, PRIMARY KEY (name, ts)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS raw_ts ON raw (ts);
CREATE INDEX IF NOT EXISTS m1_ts ON m1 (ts);
CREATE INDEX IF NOT EXISTS h1_ts ON h1 (ts);
CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, ns INTEGER, name TEXT, action TEXT, code INTEGER, UNIQUE (ns, name, action));
CREATE TABLE IF NOT EXISTS alerts (id INTEGER PRIMARY KEY, code TEXT, name TEXT, started INTEGER, ended INTEGER, acked INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS marks (k TEXT PRIMARY KEY, v INTEGER);
"""


def _open(path, write=False):
    if not write:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    else:
        db = sqlite3.connect(path, timeout=5, check_same_thread=False)
    try:
        db.execute("PRAGMA cache_size=-1024")
    except sqlite3.Error:
        db.close()
        raise
    return db


class Store:
    """쓰는 쪽. 수집 스레드와 이벤트 스레드가 잠금 하나로 나눠 쓴다."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.db = None
        self._connect()

    def _connect(self):
        try:
            self._setup()
        except sqlite3.OperationalError:   # 디스크가 가득 참 등: 파일은 멀쩡할 수 있으므로 건드리지 않는다
            raise
        except sqlite3.DatabaseError:   # 깨진 파일은 옆으로 치우고 새로 시작한다
            if self.db:
                self.db.close()
            for end in ("", "-wal", "-shm"):
                with contextlib.suppress(FileNotFoundError):
                    os.replace(self.path + end, self.path + ".broken" + end)
            self._setup()

    def _setup(self):
        self.db = _open(self.path, write=True)
        os.chmod(self.path, 0o600)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    def add(self, now, rows):
        """rows: {이름: {cpu, mem, …}}"""
        with self.lock, self.db as db:
            db.executemany("INSERT OR REPLACE INTO raw VALUES (?,?,?,?,?,?,?)", [(n, int(now), *(r.get(c) for c in COLS)) for n, r in rows.items()])

    def roll(self, now):
        """끝난 1분·1시간의 평균을 만들고 오래된 것을 지운다. 멈춰 있던 동안의 것도 이어서 처리한다."""
        with self.lock, self.db as db:
            for src, dst, size in (("raw", "m1", 60), ("m1", "h1", 3600)):
                end = int(now) // size * size
                row = db.execute("SELECT v FROM marks WHERE k=?", (dst,)).fetchone()
                start = row[0] if row else 0
                if end <= start:
                    continue
                avg = ",".join(f"AVG({c})" for c in COLS)
                db.execute(f"INSERT OR REPLACE INTO {dst} SELECT name, ts/{size}*{size}, {avg} FROM {src} WHERE ts>=? AND ts<? GROUP BY 1, 2", (start, end))
                db.execute("INSERT OR REPLACE INTO marks VALUES (?,?)", (dst, end))
            for table, keep in KEEP.items():
                db.execute(f"DELETE FROM {table} WHERE ts<?", (int(now) - keep,))
            db.execute("DELETE FROM events WHERE id <= (SELECT MAX(id) FROM events) - ?", (MAX_EVENTS,))
            db.execute("DELETE FROM alerts WHERE ended IS NOT NULL AND ended<?", (int(now) - KEEP["h1"],))

    def event(self, ns, name, action, code):
        with self.lock, self.db as db:
            db.execute("INSERT OR IGNORE INTO events (ns, name, action, code) VALUES (?,?,?,?)", (ns, name, action, code))

    def last_event(self):
        with self.lock:
            return self.db.execute("SELECT MAX(ns) FROM events").fetchone()[0]

    def recent(self, now):
        with self.lock:
            return problems.recent(self.db, now)

    def open_alerts(self):
        with self.lock:
            return set(self.db.execute("SELECT code, name FROM alerts WHERE ended IS NULL").fetchall())

    def set_alerts(self, now, active):
        """active: {(코드, 이름)}. 새로 생긴 것은 열고, 풀린 것은 닫는다."""
        old = self.open_alerts()
        if old == active:
            return
        with self.lock, self.db as db:
            db.executemany("INSERT INTO alerts (code, name, started) VALUES (?,?,?)", [(c, n, int(now)) for c, n in sorted(active - old)])
            db.executemany("UPDATE alerts SET ended=? WHERE code=? AND name=? AND ended IS NULL", [(int(now), c, n) for c, n in old - active])


class Collector:
    def __init__(self, host, docker, store, events=None):
        self.host, self.docker, self.store = host, docker, store
        self.events_docker = events or docker
        self.prev = {}     # 이름 → (시각, 컨테이너 ID, cpu, system, rx, tx)
        self.host_prev = None
        self.stop = threading.Event()
        self.rolled = 0
        self.said = None

    def start(self):
        for fn in (self._loop, self._events):
            threading.Thread(target=fn, name=f"metrics-{fn.__name__}", daemon=True).start()

    def _say(self, msg):
        """같은 오류를 10초마다 되풀이해 적지 않는다."""
        if msg != self.said and msg:
            print(f"dac-broker: 지표 수집: {msg}", file=sys.stderr, flush=True)
        self.said = msg

    def _loop(self):
        due = time.monotonic()
        while not self.stop.is_set():
            try:
                self.tick(time.time())
                self._say(None)
            except Exception as e:  # noqa: BLE001 - 수집이 실패해도 중개 서비스는 계속 일한다
                self._say(f"{type(e).__name__}: {e}"[:200])
            due = max(due + STEP, time.monotonic())   # 늦어졌으면 몰아서 하지 않는다
            self.stop.wait(max(0.0, due - time.monotonic()))

    # ---------- 한 번 모으기 ----------
    def tick(self, now):
        rows, active = {HOST: self._host(), SELF: {"mem": _self_memory()}}, set()
        try:
            containers = self.docker.containers()
        except DockerError:
            containers = None
            if self.host.has_dockerd():
                active.add(("docker_down", ""))
        if containers is None:   # 모르는 동안에는 컨테이너 알림을 그대로 둔다
            active |= {(c, n) for c, n in self.store.open_alerts() if n}
            self.prev = {}
        else:
            alive = {problems.name_of(c): c for c in containers}
            running = [(n, c["Id"]) for n, c in sorted(alive.items()) if c.get("State") == "running"][:MAX_CONTAINERS]
            for name, cid in running:
                with contextlib.suppress(DockerError, KeyError, TypeError):   # 모으는 사이에 꺼짐
                    rows[name] = self._container(now, name, cid, self.docker.stats(cid))
            up = {n for n, _ in running}
            self.prev = {n: v for n, v in self.prev.items() if n in up}
        disk = rows[HOST]["disk"]
        if disk >= DISK_ON or disk >= DISK_OFF and ("disk", "") in self.store.open_alerts():
            active.add(("disk", ""))
        self.store.add(now, rows)
        if containers is not None:
            active |= self._judge(now, containers)
        self.store.set_alerts(now, active)
        if int(now) // 60 != self.rolled:
            self.store.roll(now)
            self.rolled = int(now) // 60

    def _judge(self, now, rows):
        """{(코드, 이름)}. 첫 화면(overview)과 같은 함수로 정한다. 읽지 못했으면 앞의 판정을 그대로 둔다."""
        seen, out = self.store.recent(now), set()
        try:
            shown = problems.shown(rows)
            facts = problems.facts(self.host, self.docker, shown, KEEP_FACTS)
            out |= {(problems.judge(c, facts[c["Id"]], seen), problems.name_of(c)) for c in shown if c["Id"] in facts}
            for s, code, late in problems.stacks(self.host, rows, sj.server_lan_ip(self.host), now):
                out |= {(code, s["name"]), (late, s["name"])}
        except (DockerError, OSError, ValueError, KeyError) as e:
            self._say(f"{type(e).__name__}: {e}"[:200])
            return {(c, n) for c, n in self.store.open_alerts() if n}
        return {(c, n) for c, n in out if c}

    def _host(self):
        with open(self.host.path("/proc/stat"), encoding="ascii") as f:
            v = [int(x) for x in f.readline().split()[1:9]]
        cur, old = (sum(v), v[3] + v[4]), self.host_prev
        self.host_prev = cur
        cpu = None
        if old and cur[0] > old[0]:
            cpu = max(0.0, min(100.0, 100 * (1 - (cur[1] - old[1]) / (cur[0] - old[0]))))
        with open(self.host.path("/proc/meminfo"), encoding="ascii") as f:
            mem = dict(re.findall(r"^(MemTotal|MemAvailable):\s+(\d+)", f.read(), re.M))
        used, total = self.disk()
        return {"cpu": cpu, "mem": (int(mem["MemTotal"]) - int(mem["MemAvailable"])) * 1024, "disk": 100 * used / total}

    def disk(self):
        for p in ("/var/lib/docker", "/var/lib", "/"):
            with contextlib.suppress(OSError):
                d = shutil.disk_usage(self.host.path(p))
                return d.total - d.free, d.total
        raise OSError("disk")

    def _container(self, now, name, cid, s):
        cpu = s["cpu_stats"]["cpu_usage"]["total_usage"]
        system = s["cpu_stats"].get("system_cpu_usage") or 0
        nets = (s.get("networks") or {}).values()
        rx, tx = (sum(n.get(k) or 0 for n in nets) for k in ("rx_bytes", "tx_bytes"))
        m = s.get("memory_stats") or {}
        detail = m.get("stats") or {}
        cache = detail.get("inactive_file", detail.get("total_inactive_file", 0))   # 언제든 비울 수 있는 파일 캐시는 뺀다 (docker stats 와 같음)
        out = {"mem": max(0, (m.get("usage") or 0) - cache)}
        old = self.prev.get(name)
        self.prev[name] = (now, cid, cpu, system, rx, tx)
        if old and old[1] == cid and now > old[0]:   # 다시 만들어졌거나 재시작되어 값이 줄었으면 이번은 건너뛴다
            if cpu >= old[2] and system > old[3]:
                out["cpu"] = min(100.0, 100 * (cpu - old[2]) / (system - old[3]))
            if rx >= old[4] and tx >= old[5]:
                out["rx"], out["tx"] = (rx - old[4]) / (now - old[0]), (tx - old[5]) / (now - old[0])
        return out

    # ---------- 이벤트 ----------
    def _events(self):
        while not self.stop.is_set():
            with contextlib.suppress(Exception):   # 도커가 꺼져 있거나 재시작 중
                last = self.store.last_event()
                since = max(last / 1e9 if last else 0, time.time() - 3600) if last else time.time()
                for e in self.events_docker.events(since, EVENTS):
                    self.on_event(e)
                    if self.stop.is_set():
                        return
            self.stop.wait(5)

    def on_event(self, e):
        """이름, 동작, 종료 코드만 남긴다. 라벨과 명령에는 비밀값이 있을 수 있다."""
        action = str(e.get("Action") or "")
        attrs = (e.get("Actor") or {}).get("Attributes") or {}
        name = str(attrs.get("name") or "")
        base, _, state = action.partition(": ")
        if e.get("Type") != "container" or base not in EVENTS or not CONTAINER_RE.fullmatch(name):
            return
        if base == "health_status":
            if state not in ("healthy", "unhealthy"):
                return
            base = state
        code = attrs.get("exitCode")
        self.store.event(int(e.get("timeNano") or time.time() * 1e9), name, base, int(code) if base == "die" and str(code).isdigit() else None)


def _self_memory():
    with open("/proc/self/statm", encoding="ascii") as f:
        return int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")


# ---------------- 조회 (중개 서비스의 작업) ----------------
@contextlib.contextmanager
def reading(ctx, write=False):
    path = ctx.settings.get("metrics_db")
    if not path or not os.path.exists(path):
        raise ActionError("metrics_unavailable")
    db = None
    try:
        db = _open(path, write)
        yield db
    except sqlite3.Error as e:
        raise ActionError("metrics_unavailable", type(e).__name__) from None
    finally:
        if db:
            db.close()


def _about(ctx, name):
    """(메모리 제한, 묶음 이름). 컨테이너를 읽지 못해도 그래프는 그린다."""
    try:
        c = ctx.docker.inspect(name)
    except DockerError:
        return None, None
    stack = ((c.get("Config") or {}).get("Labels") or {}).get(PROJECT)
    return (c.get("HostConfig") or {}).get("Memory") or None, stack if sj._name(stack) else None


def _marks(ctx, db, name, stack, since):
    """그래프에 표시할 때: 켜진 때와 설정을 바꾸거나 업데이트한 때. 바꾸느라 다시 켜진 것은 하나로 본다."""
    changed = [(at, kind) for at, kind in (sj.changes_at(ctx.host, stack) if stack else []) if at >= since]
    started = [r[0] / 1e9 for r in db.execute("SELECT ns FROM events WHERE name=? AND action='start' AND ns>=? ORDER BY ns DESC LIMIT ?", (name, int(since * 1e9), MAX_MARKS))]
    out = changed + [(at, "start") for at in started if not any(0 <= c - at < SAME_CHANGE for c, _k in changed)]
    return [{"ts": round(at), "kind": kind} for at, kind in sorted(out)[-MAX_MARKS:]]


def query(ctx, p):
    """그래프 값. 점은 360개를 넘지 않는다. 값이 없는 때는 점도 없다."""
    only(p, ["name", "period"])
    name, period = p.get("name"), p.get("period")
    if not isinstance(name, str) or name not in (HOST, SELF) and not CONTAINER_RE.fullmatch(name):
        raise ActionError("invalid_param", "name")
    if not isinstance(period, str) or period not in PERIODS:
        raise ActionError("invalid_param", "period")
    table, span, size = PERIODS[period]
    now = int(time.time())
    limit, stack = (None, None) if name in (HOST, SELF) else _about(ctx, name)
    avg = ",".join(f"AVG({c})" for c in COLS)
    with reading(ctx) as db:
        rows = db.execute(f"SELECT ts/{size}*{size} AS b, {avg} FROM {table} WHERE name=? AND ts>=? GROUP BY b ORDER BY b", (name, now - span)).fetchall()
        total = db.execute("SELECT COUNT(*) FROM raw WHERE name=?", (HOST,)).fetchone()[0]
        marks = [] if name in (HOST, SELF) else _marks(ctx, db, name, stack, now - span)
    return {"data": {"from": now - span, "to": now, "step": size, "columns": ["ts", *COLS], "points": rows, "collected": total, "limit": limit, "marks": marks}, "commands": []}


def now(ctx, p):
    """지금 값 (서버, 실행 중인 컨테이너), 알림, 최근 이벤트"""
    only(p, [])
    with reading(ctx) as db:
        last = db.execute("SELECT MAX(ts) FROM raw WHERE name=?", (HOST,)).fetchone()[0]
        cur = db.execute("SELECT name, cpu, mem, rx, tx, disk FROM raw WHERE ts=? ORDER BY name", (last,)).fetchall() if last else []
        events = db.execute("SELECT ns, name, action, code FROM events ORDER BY ns DESC LIMIT 50").fetchall()
        alerts = db.execute("SELECT id, code, name, started, ended, acked FROM alerts WHERE ended IS NULL OR ended>? ORDER BY ended IS NULL DESC, started DESC LIMIT 100",
                            (int(time.time()) - 86400,)).fetchall()
    return {"data": {"ts": last, "late": not last or time.time() - last > 6 * STEP,
                     "now": [dict(zip(("name", *COLS), r)) for r in cur],
                     "events": [{"ts": r[0] / 1e9, "name": r[1], "action": r[2], "code": r[3]} for r in events],
                     "alerts": [{**dict(zip(("id", "code", "name", "started", "ended", "acked"), r)), "level": problems.level(r[1])} for r in alerts]}, "commands": ["docker stats --no-stream"]}


def count(ctx, p):
    only(p, [])
    with reading(ctx) as db:
        return {"data": {"alerts": db.execute(f"SELECT COUNT(*) FROM alerts WHERE ended IS NULL AND acked=0 AND code IN ({','.join('?' * len(COUNTED))})", COUNTED).fetchone()[0]}, "commands": []}


def ack(ctx, p):
    """알림을 확인했음으로 표시한다. 원인이 풀렸다가 다시 생기면 새 알림이 나온다."""
    only(p, ["id"])
    i = integer(p, "id", 1, 2 ** 53, None)
    with reading(ctx, write=True) as db, db:
        row = db.execute("SELECT code, name FROM alerts WHERE id=?", (i,)).fetchone()
        if not row:
            raise ActionError("alert_not_found")
        db.execute("UPDATE alerts SET acked=1 WHERE id=?", (i,))
    return {"data": {"name": row[1] or row[0], "code": row[0]}, "commands": []}


ACTIONS = {
    "docker_metric.query": ("call", query, (), True),
    "docker_metric.now": ("call", now, (), True),
    "docker_alert.count": ("call", count, (), True),
    "docker_alert.ack": ("call", ack, ("id",), False),
}
