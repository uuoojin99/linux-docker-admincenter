"""고장 난 컨테이너의 마지막 로그 한 줄과 상태 검사(healthcheck)의 출력. 조회만 한다. 표준 라이브러리만 사용.

첫 화면이 저절로 부른다. 그래서 고장 난 것만 읽고, 조금만 읽고, 잠시 저장해 두고, 비밀로 보이는 값은 모두 가린다.
이 줄이 고장의 원인이라는 뜻은 아니다.
"""
import re
import time

from . import compose_text, metrics, problems
from .container_actions import _get
from .dockerapi import DockerError
from .params import ActionError, only

TAIL, LINE, SCAN, KEEP, MAX = 20, 300, 4000, 30, 100   # 읽을 줄, 보일 글자, 살펴볼 글자, 저장해 둘 초, 저장해 둘 컨테이너
MASK = compose_text.MASK
ERROR_RE = re.compile(r"error|exception|fatal|panic|fail|refused|denied|cannot|can't|unable|not found", re.I)
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?")
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2066-\u2069]+")
PAIR_RE = re.compile(r"""((?:pass|pwd|secret|token|key|credential|private|auth)[\w.-]*["']?\s*(?:=>|[=:])\s*)((?:Bearer|Basic)\s+\S+|"[^"]*"?|'[^']*'?|[^\s,;&}\])]+)""", re.I)
FLAG_RE = re.compile(r"""(--?[\w-]*(?:pass|secret|token|key|credential)[\w-]*\s+)("[^"]*"?|'[^']*'?|\S+)""", re.I)
BEARER_RE = re.compile(r"\b(Bearer|Basic)\s+[\w.~+/=-]{8,}", re.I)
KNOWN_RE = re.compile(r"\beyJ[\w-]+\.[\w-]+\.[\w-]*|\b(?:gh[pousr]_|github_pat_|sk-|xox[abprs]-|AKIA)[\w-]{8,}")   # JWT, 흔한 토큰의 모양
FLAG_NAME_RE = re.compile(r"^--?[\w-]*(?:pass|secret|token|key|credential)[\w-]*$", re.I)


def secrets_of(c):
    """이 컨테이너의 설정에 있는 비밀값. 로그에 그대로 찍혔으면 이름이 없어도 가린다."""
    cfg, out = c.get("Config") or {}, set()
    for e in cfg.get("Env") or []:
        k, _, v = str(e).partition("=")
        if compose_text.is_secret(k, v):
            out |= {v, *re.findall(r"://[^/\s:@]*:([^@\s]+)@", v)}
    args = [str(a) for a in [c.get("Path") or "", *(c.get("Args") or []), *(cfg.get("Cmd") or []), *(cfg.get("Entrypoint") or [])]]
    for a, after in zip(args, [*args[1:], ""]):
        m = compose_text.ARG_RE.match(a)
        if m:
            out.add(a[len(m[1]):])
        elif FLAG_NAME_RE.match(a):
            out.add(after)
    return sorted({v.strip() for v in out if len(v.strip()) >= 3}, key=lambda v: (-len(v), v))


def clean(text, secrets):
    """화면에 보일 한 줄. 가린 다음에 자른다 (잘린 비밀값은 알아볼 수 없다)."""
    text = CONTROL_RE.sub(" ", ANSI_RE.sub("", str(text)))
    for v in secrets:
        text = text.replace(v, MASK)
    text = text[:SCAN]
    text = compose_text.URL_RE.sub(f"://{MASK}@", text)
    text = KNOWN_RE.sub(MASK, BEARER_RE.sub(rf"\1 {MASK}", text))
    text = FLAG_RE.sub(rf"\1{MASK}", PAIR_RE.sub(lambda m: m[0] if m[1].lower().startswith("keyerror") else m[1] + MASK, text)).strip()
    return text if len(text) <= LINE else text[:LINE] + "…"


def _line(ctx, c, secrets):
    """마지막 줄들 가운데 오류로 보이는 마지막 줄. 없으면 그냥 마지막 줄"""
    try:
        stream, tty = ctx.docker.logs_stream(c["Id"], tail=TAIL, follow=False, timeout=5)
    except (DockerError, OSError):   # 로그를 남기지 않는 설정 등
        return None
    ctx.on_cancel(stream.close)
    rows = []
    try:
        for _name, line in ctx.docker.iter_log_lines(stream, tty):
            if line.strip():
                rows = [*rows, line][-TAIL:]
    finally:
        stream.close()
    rows = [r for r in (clean(x, secrets) for x in rows) if r]
    return next((r for r in reversed(rows) if ERROR_RE.search(r)), rows[-1] if rows else None)


def trouble(ctx, p):
    only(p, ["container"])
    c, name = _get(ctx, p)
    st = c.get("State") or {}
    try:
        with metrics.reading(ctx) as db:
            crashed = name in problems.recent(db, time.time()).crash
    except ActionError:
        crashed = False
    well = st.get("Health") or {}
    if not problems.broken(st.get("Status"), well.get("Status"), problems.fact(c), crashed):   # 멀쩡한 컨테이너의 로그는 사용자가 열 때만 읽는다
        raise ActionError("not_broken", name)
    checks = well.get("Log") or []
    key = (st.get("Status"), st.get("StartedAt"), st.get("FinishedAt"), well.get("Status"))
    cache, now = ctx.host.__dict__.setdefault("troubles", {}), time.monotonic()
    had = cache.get(c["Id"])
    if not had or had[0] != key or had[1] < now:
        secrets = secrets_of(c)
        health = clean(checks[-1].get("Output") or "", secrets) if well.get("Status") == "unhealthy" and checks else None
        had = (key, now + KEEP, {"line": _line(ctx, c, secrets), "health": health or None})
        for old in [k for k, v in list(cache.items()) if v[1] < now][:MAX] or (list(cache)[:1] if len(cache) >= MAX else []):
            cache.pop(old, None)
        cache[c["Id"]] = had
    return {"data": {"name": name, **had[2]}, "commands": [f"docker logs --tail {TAIL} {name}"]}


ACTIONS = {"docker_container.trouble": ("call", trouble, ("container",), True)}
