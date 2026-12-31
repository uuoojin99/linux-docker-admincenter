"""비공개 레지스트리 로그인. 표준 라이브러리만 사용.

/var/lib/dac-broker/docker/config.json (root 전용, 0600)에 도커와 같은 모양으로 둔다. compose 는 DOCKER_CONFIG 로 이 파일을 읽으므로
토큰이 명령행 인자나 환경변수에 나오지 않는다. 도커 API 에는 등록한 주소의 이미지일 때만 X-Registry-Auth 머리글로 보낸다.
"""
import base64
import json
import os
import re
import threading

from .dockerapi import DockerError
from .engine_jobs import _write
from .params import _HOST, ActionError, only, text

CONFIG = "/var/lib/dac-broker/docker/config.json"
HUB, HUB_KEY = "docker.io", "https://index.docker.io/v1/"   # Docker Hub 만 이름이 다르다
SERVER_RE = re.compile(rf"(?=.{{1,253}}\Z){_HOST}(?=\Z)|localhost(?::[0-9]{{1,5}})?")
USER_RE = re.compile(r"[^\s:\x00-\x1f\x7f][^:\x00-\x1f\x7f]{0,254}")
TOKEN_RE = re.compile(r"[\x21-\x7e]{1,4096}")
MAX = 20
_lock = threading.Lock()


def _load(host):
    try:
        with open(host.path(CONFIG), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) and isinstance(d.get("auths", {}), dict) else {}
    except (OSError, ValueError):
        return {}


def _save(host, auths):
    d = os.path.dirname(host.path(CONFIG))
    os.makedirs(d, mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)
    _write(host.path(CONFIG), json.dumps({**_load(host), "auths": auths}), 0o600)


def _name(server):
    return HUB if server.lower() in (HUB, "index.docker.io", "registry-1.docker.io", "hub.docker.com", "www.docker.com") else server.lower()


def server_of(ref):
    """이미지 이름의 레지스트리 주소. 도커와 같은 규칙: 첫 조각에 점이나 포트가 있거나 localhost 이면 주소다."""
    first, slash, _rest = ref.partition("/")
    return _name(first) if slash and ("." in first or ":" in first or first == "localhost") else HUB


def _user(entry):
    """(사용자, 토큰)"""
    try:
        user, _, token = base64.b64decode(entry["auth"]).decode().partition(":")
        return user, token
    except (KeyError, TypeError, ValueError):
        return "", ""


def header(host, ref):
    """이 이미지에 쓸 X-Registry-Auth. 등록한 주소가 아니면 None."""
    server = server_of(ref)
    key = HUB_KEY if server == HUB else server
    user, token = _user(_load(host).get("auths", {}).get(key))
    if not user:
        return None
    return base64.urlsafe_b64encode(json.dumps({"username": user, "password": token, "serveraddress": key}).encode()).decode()


# 레지스트리마다 말이 달라 분명한 것만 나눈다. Docker Hub 는 없는 이미지와 비공개 이미지를 구분해 주지 않는다
WHY = (("pull_limit", r"toomanyrequests|rate limit"), ("pull_not_found", r"manifest unknown|no such manifest|manifest for \S+ not found|failed to resolve reference \S+: \S+: not found|name unknown"),
       ("pull_login", r"unauthorized|authentication required|access denied|requested access to the resource is denied|\bdenied\b|no basic auth|\b40[13] (?:Unauthorized|Forbidden)"))


def why(message, other):
    return next((code for code, pattern in WHY if re.search(pattern, message, re.I)), other)


# ---------------- 작업 (중개 서비스에서) ----------------
def _rows(host):
    return sorted(({"server": _name(HUB if k == HUB_KEY else k), "user": _user(v)[0]} for k, v in _load(host).get("auths", {}).items()), key=lambda r: r["server"])


def registry_list(ctx, p):
    """토큰은 다시 보여 주지 않는다."""
    only(p, [])
    return {"data": _rows(ctx.host), "commands": []}


def registry_login(ctx, p):
    """맞는 토큰인지 도커에게 확인시키고 저장한다."""
    only(p, ["server", "user", "token"])
    server, user, token = _name(text(p, "server", SERVER_RE)), text(p, "user", USER_RE), p.get("token")
    if not isinstance(token, str) or not TOKEN_RE.fullmatch(token):   # 값은 오류에 넣지 않는다
        raise ActionError("invalid_param", "token")
    key = HUB_KEY if server == HUB else server
    try:
        ctx.docker.request("POST", "/auth", body={"username": user, "password": token, "serveraddress": key}, timeout=60)
    except DockerError as e:
        if not e.status:
            raise
        denied = e.status == 401 or re.search(r"unauthorized|incorrect username|denied|forbidden", e.message, re.I)
        raise ActionError("registry_denied" if denied else "registry_error", None if denied else e.message.replace(token, "***")[:300]) from None
    with _lock:
        auths = _load(ctx.host).get("auths", {})
        if key not in auths and len(auths) >= MAX:
            raise ActionError("invalid_param", "server")
        _save(ctx.host, {**auths, key: {"auth": base64.b64encode(f"{user}:{token}".encode()).decode()}})
    return {"data": {"name": server}, "commands": []}


def registry_logout(ctx, p):
    only(p, ["server"])
    server = _name(text(p, "server", SERVER_RE))
    with _lock:
        auths = _load(ctx.host).get("auths", {})
        if auths.pop(HUB_KEY if server == HUB else server, None) is None:
            raise ActionError("registry_not_found", server)
        _save(ctx.host, auths)
    return {"data": {"name": server}, "commands": []}


ACTIONS = {
    "docker_registry.list": ("call", registry_list, (), True),
    "docker_registry.login": ("call", registry_login, ("server", "user"), False),
    "docker_registry.logout": ("call", registry_logout, ("server",), False),
}
