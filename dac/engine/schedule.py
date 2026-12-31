"""예약 백업. 정하기·끄기·조회는 중개 서비스에서, 실행은 root 실행기에서 한다. 표준 라이브러리만 사용.

  /var/lib/dac-broker/schedules/<이름>.json    정한 것 (중개 서비스만 쓴다)
  /var/lib/dac-broker/schedules/<이름>.state   실행 결과 (실행기만 쓴다)

systemd(dac-schedule.timer)가 10분마다 broker/schedule.py 를 띄우고, 할 것이 있으면 작업 하나를 요청한다.
다른 작업이 실행 중이면 다음 번에 다시 본다. 서버가 꺼져 있어 놓친 것은 켜진 뒤 한 번만 한다.
"""
import contextlib
import json
import os
import re
import shutil
import time

from . import stack_backup as sb, stack_jobs as sj
from .dockerapi import DockerError
from .engine_jobs import _write
from .jobs import JobError
from .params import STACK_RE, ActionError, choice, integer, only, text

SCHEDULES = "/var/lib/dac-broker/schedules"
KIND = "docker_backup.scheduled"
TRIES = 3           # 한 번의 예약에 시도하는 횟수. 할 때마다 서비스가 잠시 멈추므로 끝없이 되풀이하지 않는다
RETRY = 3600
LATE = 2 * 3600     # 예약 시각이 이만큼 지나도 결과가 없으면 알린다


def _path(host, name, ext="json"):
    return host.path(f"{SCHEDULES}/{name}.{ext}")


def _load(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return None


def _drop(host, name):
    for ext in ("json", "state"):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(_path(host, name, ext))


def _slot(s, now, step=-1):
    """now 와 같거나 이른 마지막 예약 시각 (step=1 이면 now 다음의 첫 예약 시각). 서버의 시간대를 쓴다."""
    d = time.localtime(now)
    for n in range(9):
        t = time.mktime((d.tm_year, d.tm_mon, d.tm_mday + step * n, s["hour"], 0, 0, 0, 0, -1))
        if (t <= now if step < 0 else t > now) and (s["every"] == "day" or time.localtime(t).tm_wday == s["weekday"]):
            return t
    raise ValueError("schedule")


def _all(host):
    """[(이름, 정한 것, 결과)]. 지웠거나 새로 만든 다른 서비스의 것은 뺀다."""
    try:
        names = sorted(n[:-5] for n in os.listdir(host.path(SCHEDULES)) if n.endswith(".json"))
    except FileNotFoundError:
        return []
    return [(n, s, _load(_path(host, n, "state")) or {}) for n, s in ((n, _load(_path(host, n))) for n in names if sj._name(n)) if s and _valid(host, n, s)]


def _valid(host, name, s):
    meta = sj.load_meta(host, name)
    return bool(meta) and meta["status"] != "removed" and meta["created"] == s["stack"]


def _waiting(s, st, now):
    """아직 하지 않은 예약 시각. 없으면 None."""
    slot = _slot(s, now)
    return slot if slot > max(s["since"], st.get("slot") or 0) else None


def _due(s, st, now):
    slot = _waiting(s, st, now)
    return slot if slot and not (st.get("try_slot") == slot and 0 <= now - st["tried"] < RETRY) else None


def pending(host, now):
    """지금 할 일이 있는가. run 이 남아 있으면 백업하다 서버가 꺼진 것이다 (다른 작업이 실행 중이면 요청이 거부되므로 구분하지 않아도 된다)."""
    return any(_due(s, st, now) or "run" in st for _n, s, st in _all(host))


# ---------------- 실행 (실행기 안에서) ----------------
def run(host, params, p):
    now, done, failed = time.time(), [], []
    keep = {n for n, _s, _st in _all(host)}
    for f in os.listdir(host.path(SCHEDULES)):   # 지운 서비스의 예약
        if f.rpartition(".")[0] not in keep:
            os.unlink(host.path(f"{SCHEDULES}/{f}"))
    for name, s, st in _all(host):
        if "run" in st:
            _recover(host, p, name, st)
        slot = _due(s, st, now)
        if slot:
            p.log(f"== {name}")
            (done if _one(host, p, name, s, st, slot) else failed).append(name)
    if failed:
        raise JobError("schedule_failed", ", ".join(failed))
    return {"done": done}


def _save(host, name, st):
    _write(_path(host, name, "state"), json.dumps(st), 0o600)


def _recover(host, p, name, st):
    """백업하는 사이에 서버가 꺼졌으면 멈춰 둔 서비스를 다시 켠다."""
    if st.pop("run"):
        with contextlib.suppress(DockerError):
            if not sb._running(host, name):
                p.step("up")
                sb._again(host, p, name)
    st.update(at=time.time(), code="job_interrupted", detail=None)
    if st.get("tries", 0) >= TRIES:
        st["slot"] = st["try_slot"]
    _save(host, name, st)


def _one(host, p, name, s, st, slot):
    st["tries"] = st.get("tries", 0) + 1 if st.get("try_slot") == slot else 1
    st.update(try_slot=slot, tried=time.time())
    made = None
    try:
        if sj.load_meta(host, name)["status"] != "ready":
            raise JobError("stack_not_ready")
        was = sb._running(host, name)
        _save(host, name, {**st, "run": was})   # 도중에 서버가 꺼지면 이것이 남는다
        made = sb.take(host, p, name, "scheduled", was)
        for b in [b for b in sb.backups(host, name) if b["reason"] == "scheduled"][s["keep"]:]:
            shutil.rmtree(sb._dir(host, name, b["id"]))
        if was:
            p.step("up")
            sj.up_same(host, p, name)
        code = detail = None
    except (JobError, DockerError) as e:
        code, detail = (e.code, e.detail) if isinstance(e, JobError) else ("docker_error", e.message)
    except Exception as e:  # noqa: BLE001 - 하나가 실패해도 나머지를 계속한다
        code, detail = "internal_error", type(e).__name__
    if code:
        p.log(f"실패: {code} {detail or ''}")
    if made or st["tries"] >= TRIES:   # 백업은 됐지만 켜지지 않은 것은 다시 백업하지 않는다
        st["slot"] = slot
    _save(host, name, {**st, "at": time.time(), "code": code, "detail": str(detail)[:500] if detail else None})
    return code is None


INTERNAL = {KIND: {}}   # 웹이 요청할 수 없는 작업
JOBS = {KIND: run}


# ---------------- 알림과 조회 (중개 서비스에서) ----------------
def _started(host):
    m = re.match(r"(\d+)", sj._read(host, "/proc/uptime"))
    return time.time() - int(m[1]) if m else 0


def _warning(host, name, s, st, now):
    if st.get("code") and st["at"] > s["since"] and not any(b["created"] > st["at"] for b in sb.backups(host, name)):   # 그 뒤에 직접 백업했으면 알리지 않는다
        return "backup_failed"
    slot = _waiting(s, st, now)
    return "backup_late" if slot and now - max(slot, _started(host)) > LATE and "run" not in st else None


def warnings(host, now):
    """{(알림 코드, 서비스 이름)}"""
    return {(w, n) for n, s, st in _all(host) for w in [_warning(host, n, s, st, now)] if w}


def schedule_set(ctx, p):
    only(p, ["name", "every", "weekday", "hour", "keep"])
    name, every = text(p, "name", STACK_RE), choice(p, "every", ("day", "week"))
    weekday = p.get("weekday")
    if every == "week":
        weekday = integer(p, "weekday", 0, 6, None)
    elif weekday is not None:
        raise ActionError("invalid_param", "weekday")
    s = {"every": every, "weekday": weekday, "hour": integer(p, "hour", 0, 23, None), "keep": integer(p, "keep", 1, 30, None)}
    meta = sj.load_meta(ctx.host, name)
    if not meta or meta["status"] != "ready":
        raise ActionError("stack_not_found", name)
    os.makedirs(ctx.host.path(SCHEDULES), mode=0o700, exist_ok=True)
    _write(_path(ctx.host, name), json.dumps({**s, "since": time.time(), "stack": meta["created"]}), 0o600)
    return {"data": {"next": _slot(s, time.time(), 1)}, "commands": []}


def schedule_off(ctx, p):
    """예약만 끈다. 만든 백업은 남긴다."""
    only(p, ["name"])
    _drop(ctx.host, text(p, "name", STACK_RE))
    return {"data": {}, "commands": []}


def schedule_list(ctx, p):
    only(p, [])
    now = time.time()
    return {"data": [{"name": n, **{k: s[k] for k in ("every", "weekday", "hour", "keep")}, "next": _slot(s, now, 1), "warning": _warning(ctx.host, n, s, st, now),
                      "code": st.get("code"), "detail": st.get("detail"), "at": st.get("at")} for n, s, st in _all(ctx.host)], "commands": []}


ACTIONS = {"docker_backup.schedule": ("call", schedule_set, ("name", "every", "weekday", "hour", "keep"), False),
           "docker_backup.unschedule": ("call", schedule_off, ("name",), False),
           "docker_backup.schedules": ("call", schedule_list, (), True)}
