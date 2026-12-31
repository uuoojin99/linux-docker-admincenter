"""로그 읽기. 표준 라이브러리만 사용.

컨테이너 하나 또는 묶음 전체의 로그를 시각과 함께 낸다. 묶음은 요청 하나(=화면 연결 하나)로 받아 여기서 시간 순서로 합친다.
follow 가 아니면 지난 로그를 끝까지 내고 끝난다 (내려받기). 도커가 주는 대로 조금씩 읽으므로 길어도 메모리에 쌓지 않는다.
"""
import calendar
import functools
import heapq
import queue
import re
import threading
import time

from .container_actions import PROJECT
from .dockerapi import DockerError, DockerUnavailable
from .params import CONTAINER_RE, STACK_RE, ActionError, integer, only, text

TIME_RE = re.compile(r"(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)(?:\.(\d{1,9}))?(Z|[+-]\d\d:\d\d) ?")
SHOW, FULL = 5000, 100_000     # 화면, 내려받기에서 컨테이너마다 가장 많이 읽는 줄
MAX = 30                       # 한 번에 합치는 컨테이너
MINUTES = 60 * 24 * 366
SCAN, GATHER = 3, .25          # 새로 켜진 컨테이너를 찾는 간격, 순서를 맞추려고 모으는 시간
UP = ("running", "restarting", "paused")


@functools.lru_cache(maxsize=256)
def _second(y, mo, d, h, mi, s, zone):
    off = 0 if zone == "Z" else (1 if zone[0] == "+" else -1) * (int(zone[1:3]) * 60 + int(zone[4:6])) * 60
    return calendar.timegm((int(y), int(mo), int(d), int(h), int(mi), int(s))) - off


def split(line, last=0):
    """도커가 줄 앞에 붙인 시각을 떼어 (나노초, 나머지). 시각이 없으면 앞줄과 같은 때로 본다."""
    m = TIME_RE.match(line)
    if not m:
        return last, line
    return _second(*m.groups()[:6], m[8]) * 10 ** 9 + int((m[7] or "0").ljust(9, "0")), line[m.end():]


def _lines(ctx, cid, name, *, tail, since, follow):
    """(나노초, 이름, stdout/stderr, 줄)"""
    stream, tty = ctx.docker.logs_stream(cid, tail=tail, follow=follow, since=since, times=True, timeout=None if follow else 60)
    ctx.on_cancel(stream.close)
    last = 0
    try:
        for kind, line in ctx.docker.iter_log_lines(stream, tty):
            last, line = split(line, last)
            yield last, name, kind, line
    finally:
        stream.close()


def _members(ctx, project):
    rows = [c for c in ctx.docker.containers() if (c.get("Labels") or {}).get(PROJECT) == project and (c.get("Labels") or {}).get("com.docker.compose.oneoff") != "True"]
    rows = [(c["Id"], ((c.get("Names") or ["/" + c["Id"][:12]])[0]).lstrip("/"), c.get("State")) for c in rows]
    return sorted(rows, key=lambda r: (r[2] not in UP, r[1]))


def _event(row):
    return {"event": "line", "at": row[0] // 10 ** 6, "name": row[1], "stream": row[2], "line": row[3]}


def _follow(ctx, project, last, skip, begin):
    """켜져 있는 컨테이너를 모두 이어서 읽는다. 도중에 켜지거나 새로 만들어진 것도 따라간다."""
    q, alive, scan = queue.Queue(2000), set(), 0

    def put(row):
        while not ctx.cancelled.is_set():   # 화면이 느리면 도커에서 읽는 것도 기다린다
            try:
                return q.put(row, timeout=.5)
            except queue.Full:
                pass

    def run(cid, name):
        try:
            for row in _lines(ctx, cid, name, tail="all", since=last.get(cid, begin), follow=True):
                if row[0] > last.get(cid, 0):   # since 는 그 시각도 포함한다
                    put((cid, row))
                if ctx.cancelled.is_set():
                    return
        except DockerUnavailable:
            pass
        except DockerError as e:
            if e.status != 404:
                skip.add(cid)
        finally:
            alive.discard(cid)

    while not ctx.cancelled.is_set():
        if time.monotonic() >= scan:
            for cid, name, state in _members(ctx, project)[:MAX]:
                if state in UP and cid not in alive and cid not in skip:
                    alive.add(cid)
                    threading.Thread(target=run, args=(cid, name), daemon=True).start()
            scan = time.monotonic() + SCAN
        got, end = [], time.monotonic() + GATHER
        while time.monotonic() < end and len(got) < 2000:
            try:
                got.append(q.get(timeout=max(.01, end - time.monotonic())))
            except queue.Empty:
                break
        for cid, row in got:
            last[cid] = max(last.get(cid, 0), row[0])
        for _cid, row in sorted(got, key=lambda g: g[1][0]):
            yield _event(row)


def log_read(ctx, p):
    only(p, ["container", "name", "tail", "minutes", "follow"])
    follow, one = p.get("follow", True), p.get("container") is not None
    if not isinstance(follow, bool):
        raise ActionError("invalid_param", "follow")
    if one == (p.get("name") is not None):
        raise ActionError("invalid_param", "container")
    ref = text(p, "container", CONTAINER_RE) if one else text(p, "name", STACK_RE)
    tail = integer(p, "tail", 0, SHOW if follow else FULL, 300)
    minutes = integer(p, "minutes", 1, MINUTES, 1) if p.get("minutes") is not None else None
    begin = time.time_ns()
    since = begin - minutes * 60 * 10 ** 9 if minutes else None
    cmd = " ".join(["-t", f"--tail {tail}", *([f"--since {minutes}m"] if minutes else []), *(["-f"] if follow else [])])
    if one:
        try:
            rows = _lines(ctx, ref, None, tail=tail, since=since, follow=follow)
            first = next(rows, None) if not follow else None
        except DockerError as e:
            if e.status == 404:
                raise ActionError("container_not_found", ref) from None
            raise
        if follow:   # 조용한 컨테이너는 첫 줄이 오래 없을 수 있으므로 있는지만 먼저 본다
            try:
                ctx.docker.inspect(ref)
            except DockerError as e:
                if e.status == 404:
                    raise ActionError("container_not_found", ref) from None
                raise
        yield {"event": "start", "names": [], "skipped": [], "commands": [f"docker logs {cmd} {ref}"]}
        if first:
            yield _event(first)
        for row in rows:
            yield _event(row)
        return
    members = _members(ctx, ref)
    if not members:
        raise ActionError("stack_not_found", ref)
    past, skip, more = [], set(), [n for _i, n, _s in members[MAX:]]
    for cid, name, _state in members[:MAX]:
        rows = _lines(ctx, cid, name, tail=tail, since=since, follow=False)
        try:
            first = next(rows, None)
        except DockerUnavailable:
            raise
        except DockerError as e:   # 로그를 남기지 않는 설정이거나 방금 지워졌다. 나머지는 보인다
            if e.status != 404:
                skip.add(cid)
                more.append(name)
            continue
        if first:
            past.append(_tag(cid, first, rows))
    yield {"event": "start", "names": [n for _i, n, _s in members[:MAX]], "skipped": more, "commands": [f"docker compose -p {ref} logs {cmd}"]}
    last = {}
    for cid, row in heapq.merge(*past, key=lambda g: g[1][0]):
        last[cid] = row[0]
        yield _event(row)
    if follow:
        yield from _follow(ctx, ref, last, skip, begin)


def _tag(cid, first, rows):
    yield cid, first
    for row in rows:
        yield cid, row


ACTIONS = {"docker_log.read": ("stream", log_read, ("container", "name", "tail", "minutes", "follow"), False)}
