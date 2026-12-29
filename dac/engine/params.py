"""작업에 들어온 값의 검사와 공통 오류. 정규식은 fullmatch 로 쓴다 ($ 는 끝의 줄바꿈을 허용하므로)."""
import re

CONTAINER_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}")
STACK_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
# [주소[:포트]/]이름[:태그][@sha256:...]  저장소 주소에는 점이나 포트가 있다. 경로 조각은 글자·숫자로 시작하고 끝나므로 .. 이 들어갈 수 없다
_PART = r"[a-z0-9]+(?:(?:\.|_|__|-+)[a-z0-9]+)*"
_HOST = r"(?=localhost[:/]|[^/]*[.:])(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]*[a-zA-Z0-9])?)(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]*[a-zA-Z0-9])?)*(?::[0-9]{1,5})?"
IMAGE_RE = re.compile(rf"(?P<repo>(?:{_HOST}/)?{_PART}(?:/{_PART})*)(?::(?P<tag>[A-Za-z0-9_][A-Za-z0-9_.-]{{0,127}}))?"
                      r"(?P<digest>@sha256:[0-9a-f]{64})?")
IMAGE_ID_RE = re.compile(r"sha256:[0-9a-f]{64}")
RESTART = ("no", "on-failure", "unless-stopped", "always")


class ActionError(Exception):
    def __init__(self, code, detail=None):
        super().__init__(code)
        self.code = code
        self.detail = detail


def only(params, allowed):
    extra = set(params) - set(allowed)
    if extra:
        raise ActionError("invalid_param", f"unknown: {sorted(extra)}"[:200])


def text(params, key, regex):
    v = params.get(key)
    if not isinstance(v, str) or not regex.fullmatch(v):
        raise ActionError("invalid_param", key)
    return v


def integer(params, key, lo, hi, default):
    v = params.get(key, default)
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise ActionError("invalid_param", key)
    return v


def number(params, key, lo, hi):
    v = params.get(key)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:   # nan 도 여기서 걸린다
        raise ActionError("invalid_param", key)
    return v


def choice(params, key, allowed):
    v = params.get(key)
    if not isinstance(v, str) or v not in allowed:
        raise ActionError("invalid_param", key)
    return v


def is_image(v):
    return isinstance(v, str) and len(v) <= 255 and IMAGE_RE.fullmatch(v) is not None


def image_parts(ref):
    """(이름, 태그, digest). 태그를 적지 않으면 latest (비워 두면 도커가 모든 태그를 받는다)."""
    m = IMAGE_RE.fullmatch(ref)
    digest = (m["digest"] or "")[1:]
    return m["repo"], m["tag"] or ("" if digest else "latest"), digest
