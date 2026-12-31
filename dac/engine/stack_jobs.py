"""묶음(compose 프로젝트) 만들기·고치기·시작·중지·삭제. 바꾸는 일은 root 실행기 안에서, 조회는 중개 서비스에서 실행한다. 표준 라이브러리만 사용.

만드는 순서 (보안 규칙 7):
  원문을 /srv/dac/stacks/<이름>/compose.yaml 에 저장 → dac 권한으로 `docker compose config` → 정책 검사
  → /var/lib/dac-broker/stacks/<이름>/compose.json (root 전용) 에 저장 → 저장한 결과로 실행

예전에 템플릿으로 만든 묶음(meta 의 template 이 custom 이 아님)도 그대로 시작·중지·백업·삭제한다.
그런 묶음의 compose.yaml 은 BIND_IP, PORT, DOMAIN 을 환경변수로 받고, 비밀번호는 <이름>/secrets/ (root 전용 폴더) 의 파일에 있다.
"""
import contextlib
import difflib
import ipaddress
import json
import os
import pwd
import re
import shutil
import time

from . import compose_text, policy, registry_auth
from .dockerapi import DockerError
from .engine_jobs import _need_space, _write
from .jobs import JobError
from .params import STACK_RE, ActionError, only, text

STACKS = "/srv/dac/stacks"
STATE = "/var/lib/dac-broker/stacks"
CUSTOM = "custom"
LEGACY_SCHEME = {"site": "http", "site-https": "https", "blog": "http", "app": "http", "app-python": "http", "app-node": "http", "app-java": "http", "app-scale": "http"}
LEGACY_LOGIN = {"db-postgres": {"user": "app", "database": "app"}, "db-mysql": {"user": "app", "database": "app"}, "db-redis": {"user": None, "database": None}}
MAX_COMPOSE = 64 * 1024
COMPOSE = ["/usr/bin/docker", "compose"]
RENDER_USER = "dac"
RENDER_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "HOME": "/nonexistent",
              "DOCKER_CONFIG": "/nonexistent",
              "COMPOSE_EXPERIMENTAL_GIT_REMOTE": "false", "COMPOSE_EXPERIMENTAL_OCI_REMOTE": "false"}   # 밖에서 설정을 받아 오지 않는다
RUN_ENV = {"DOCKER_CONFIG": "/var/lib/dac-broker/docker"}   # root 의 개인 설정(~/.docker)을 쓰지 않는다
PROJECT = "com.docker.compose.project"
DOMAIN_RE = re.compile(r"(?=.{4,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]")
PORT_BUSY_RE = re.compile(r"port is already allocated|address already in use|ports are not available", re.I)
MAX_NAME = 40


def _name(v):
    return isinstance(v, str) and len(v) <= MAX_NAME and STACK_RE.fullmatch(v) is not None


def _secrets(v):
    """화면에서 새로 넣은 비밀값 {서비스: {환경변수: 값}}. 글에는 *** 로 적혀 있다."""
    return isinstance(v, dict) and all(isinstance(s, str) and isinstance(e, dict) and all(isinstance(k, str) and isinstance(x, str) and "\0" not in x for k, x in e.items()) for s, e in v.items()) \
        and len(json.dumps(v)) <= MAX_COMPOSE


SERVICE_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,127}")
SPEC = {
    "docker_stack.compose": {"name": _name, "text": lambda v: isinstance(v, str) and 0 < len(v) <= MAX_COMPOSE and "\0" not in v,
                             "exposure": lambda v: isinstance(v, str) and v in policy.EXPOSURES, "create": lambda v: isinstance(v, bool),
                             "secrets": lambda v: _secrets(v), "version": lambda v: v is None or isinstance(v, str) and VERSION_RE.fullmatch(v) is not None,
                             "backup": lambda v: isinstance(v, bool)},
    "docker_stack.start": {"name": _name},
    "docker_stack.stop": {"name": _name},
    "docker_stack.restart": {"name": _name},
    "docker_stack.remove": {"name": _name, "confirm": lambda v: isinstance(v, str), "with_data": lambda v: isinstance(v, bool)},
}


# ---------------- 이 서버의 네트워크 (/proc 만 읽는다) ----------------
def lan_ip(routes, fib_trie):
    """인터넷으로 나가는 랜카드의 사설 IPv4. 없으면 None. 도커·VPN 주소는 고르지 않는다."""
    rows = [ln.split() for ln in routes.splitlines()[1:] if ln.strip()]
    num = lambda h: int.from_bytes(bytes.fromhex(h), "little")   # noqa: E731
    default = [r[0] for r in sorted(rows, key=lambda r: int(r[6])) if num(r[1]) == 0 and num(r[7]) == 0]
    if not default:
        return None
    nets = [ipaddress.ip_network((num(r[1]), bin(num(r[7])).count("1")), strict=False) for r in rows if r[0] == default[0] and num(r[7]) and num(r[2]) == 0]
    lines = fib_trie.splitlines()
    for a, b in zip(lines, lines[1:]):
        if b.strip().startswith("/32 host LOCAL"):
            ip = ipaddress.ip_address(a.split()[-1])
            if ip.is_private and not ip.is_link_local and any(ip in n for n in nets):
                return str(ip)
    return None


def used_ports(*tables):
    """/proc/net/tcp, tcp6 에서 듣고 있는 포트"""
    return {int(r[1].rsplit(":", 1)[1], 16) for t in tables for r in (ln.split() for ln in t.splitlines()[1:]) if len(r) > 3 and r[3] == "0A"}


def _read(host, path):
    try:
        with open(host.path(path), encoding="ascii") as f:
            return f.read()
    except OSError:
        return ""


def server_lan_ip(host):
    return lan_ip(_read(host, "/proc/net/route"), _read(host, "/proc/net/fib_trie"))


def busy_ports(host, containers):
    """지금 듣고 있는 포트 + 도커가 연 포트"""
    return used_ports(_read(host, "/proc/net/tcp"), _read(host, "/proc/net/tcp6")) | {p["PublicPort"] for c in containers for p in c.get("Ports") or [] if p.get("PublicPort")}


# ---------------- 상태 파일 ----------------
def _state(host, name, *more):
    return os.path.join(host.path(STATE), name, *more)


def _stack_dir(host, name):
    return os.path.join(host.path(STACKS), name)


def load_meta(host, name):
    try:
        with open(_state(host, name, "meta.json"), encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def _save_meta(host, meta, **kw):
    meta.update(kw)
    d = _state(host, meta["name"])
    os.makedirs(d, mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)
    _write(os.path.join(d, "meta.json"), json.dumps(meta), 0o600)


def all_meta(host):
    try:
        names = sorted(os.listdir(host.path(STATE)))
    except FileNotFoundError:
        return []
    return [m for m in (load_meta(host, n) for n in names if _name(n)) if m]


def _active(host, name):
    meta = load_meta(host, name)
    if not meta or meta["status"] == "removed":
        raise JobError("stack_not_found", name)
    return meta


def login_of(host, meta):
    """예전 템플릿으로 만든 데이터베이스의 접속 계정. 없으면 None."""
    return LEGACY_LOGIN.get(kind_of(meta))


def kind_of(meta):
    """처음에 어떤 템플릿으로 만들었는가. 고친 뒤에도 주소와 접속 계정을 보여 주는 데 쓴다."""
    return meta.get("origin") or meta["template"]


def load_cfg(host, name):
    try:
        with open(_state(host, name, "compose.json"), encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def _project_of(c):
    return (c.get("Labels") or {}).get(PROJECT)


def _bind_ip(host, exposure):
    if exposure == "local":
        return "127.0.0.1"
    if exposure == "internet":
        return "0.0.0.0"
    ip = server_lan_ip(host)
    if not ip:
        raise JobError("no_lan")
    return ip


# ---------------- 작업 (실행기 안에서) ----------------
def _claim(host, name, tid, volumes, ports):
    """이 이름과 포트를 써도 되는가. 지웠거나 만들다 실패한 같은 종류의 서비스만 저장 데이터와 비밀번호를 이어서 쓴다."""
    old = load_meta(host, name)
    if old and old["status"] not in ("removed", "failed"):
        raise JobError("stack_exists", name)
    containers = host.docker.containers()
    if any(_project_of(c) == name for c in containers) or not old and os.path.lexists(_stack_dir(host, name)):
        raise JobError("stack_exists", name)
    if old and old["template"] != tid:
        raise JobError("data_left", name)
    _check_volumes(host, name, volumes, bool(old))
    busy = busy_ports(host, containers)
    for x in ports:
        if x in busy:
            raise JobError("port_in_use", str(x))


@contextlib.contextmanager
def _cleanup(host, p, meta):
    """만들다 실패하면 컨테이너와 네트워크만 지운다. 저장 데이터는 남긴다."""
    name = meta["name"]
    try:
        yield
    except BaseException:
        _save_meta(host, meta, status="failed")
        if os.path.exists(_state(host, name, "compose.json")):
            p.step("undo")
            _log_services(host, p, name)
            _compose(host, p, name, ["down", "--remove-orphans"], None)
        raise


def launch(host, p, name, only_missing=False):
    """저장한 설정으로 이미지를 준비하고 시작한다."""
    p.step("pull")
    _compose(host, p, name, ["pull", "--ignore-buildable", *(["--policy", "missing"] if only_missing else [])], "pull_failed")
    if any("build" in x for x in load_cfg(host, name)["services"].values()):
        p.step("build")
        _compose(host, p, name, ["build", *([] if only_missing else ["--pull"])], "build_failed")
    p.step("up")
    _up(host, p, name)


def _check_volumes(host, name, keys, again):
    """같은 이름의 저장 데이터가 이미 있으면, 이 서비스가 만든 보통 볼륨일 때만 이어서 쓴다."""
    for key in keys:
        vol = f"{name}_{key}"
        try:
            v = host.docker.volume(vol)
        except DockerError as e:
            if e.status == 404:
                continue
            raise JobError("docker_error", e.message) from None
        if not again or (v.get("Labels") or {}).get("dac.managed") != "true" or v.get("Options"):
            raise JobError("data_left", vol)


def _mkdir(base, rel=""):
    for part in [base, *(os.path.join(base, *rel.split("/")[:i + 1]) for i in range(rel.count("/") + 1 if rel else 0))]:
        os.makedirs(part, mode=0o755, exist_ok=True)
        os.chmod(part, 0o755)


def render(host, meta, old=None, given=None):
    """dac 권한으로 설정을 펼친다. root 만 읽을 수 있는 파일을 끌어들이지 못한다.
    글의 *** 는 새로 받은 값(given)이나 이전 설정(old)의 값으로 채운다. (설정, 가린 환경변수 이름들)"""
    name = meta["name"]
    d = _stack_dir(host, name)
    env = {"BIND_IP": meta["ip"], "PORT": str(meta["port"]), "DOMAIN": meta["domain"] or "", "APP_PORT": str(meta.get("app_port") or "")}
    # env_file 은 풀지 않고 그대로 두어 정책이 위치를 검사하게 한다
    rc, out, err = host.output([*COMPOSE, "--project-directory", d, "-p", name, "-f", os.path.join(d, "compose.yaml"), "config", "--no-env-resolution",
                                "--format", "json"], env={**RENDER_ENV, **(env if meta["template"] != CUSTOM else {})}, user=RENDER_USER, cwd=d)
    if rc != 0:
        raise JobError("compose_invalid", "\n".join(ln for ln in err.splitlines() if "level=warning" not in ln).strip()[-1000:])
    if given is not None and "variable is not set" in err:   # 비밀번호의 $ 뒤가 조용히 사라지지 않게. 이름은 비밀값의 일부일 수 있어 알리지 않는다
        raise JobError("dollar_sign")
    try:
        cfg = json.loads(out)
    except ValueError:
        raise JobError("compose_invalid", "not json") from None
    if meta["template"] == CUSTOM:   # 여는 주소를 쓰지 않은 포트는 고른 범위에만 연다
        for svc in (cfg.get("services") or {}).values():
            for port in svc.get("ports") or [] if isinstance(svc, dict) else []:
                if isinstance(port, dict) and not port.get("host_ip"):
                    port["host_ip"] = meta["ip"]
    return compose_text.fill(cfg, old, given)


def check(host, name, cfg, exposure):
    res = policy.check_compose(cfg, name, stacks_dir=host.path(STACKS), exposure=exposure)
    if not res["ok"]:   # 값 원문은 남기지 않는다
        raise JobError("policy_denied", ", ".join(sorted({f"{v['service'] or '-'}: {v['code']}" for v in res["violations"]})))


def save(host, name, cfg, exposure):
    check(host, name, cfg, exposure)
    _label(cfg)
    _write(_state(host, name, "compose.json"), json.dumps(cfg), 0o600)


def _label(cfg):
    for item in [*cfg["services"].values(), *(cfg.get("volumes") or {}).values()]:
        labels = item.get("labels") or {}
        if isinstance(labels, list):
            labels = dict(x.partition("=")[::2] for x in labels)
        item["labels"] = {**labels, "dac.managed": "true"}


def moved(meta, cfg, lan):
    """같은 네트워크에 연 묶음인데 서버 주소가 저장한 때와 다른가."""
    was = meta.get("lan") or (meta["ip"] if meta["exposure"] == "lan" else None)
    return bool(was) and was != lan and (meta.get("auto", meta["exposure"]) == "lan" or any(x.get("host_ip") == was for s in cfg["services"].values() for x in s.get("ports") or []))


def readdress(host, meta, cfg):
    """서버 주소가 바뀌었으면 새 주소로 여는 설정을 돌려준다. 글에 적힌 주소도 고친다."""
    if not moved(meta, cfg, server_lan_ip(host)):
        return cfg
    lan, was = _bind_ip(host, "lan"), meta.get("lan") or meta["ip"]
    path = os.path.join(_stack_dir(host, meta["name"]), "compose.yaml")
    with open(path, encoding="utf-8") as f:
        body = f.read()
    _write_compose(path, re.sub(rf"(?<![\d.]){re.escape(was)}(?=:\d)", lan, body))
    if meta["ip"] == was or meta["exposure"] == "lan" and "auto" not in meta:
        meta["ip"] = lan
    if meta.get("open") == was:
        meta["open"] = lan
    meta["lan"] = lan
    for s in cfg["services"].values():   # 채울 값을 찾을 때 자리가 같게
        for x in s.get("ports") or []:
            if x.get("host_ip") == was:
                x["host_ip"] = lan
    return render(host, meta, cfg)[0]


# 빌드가 인터넷에 연결하지 못한 것이 분명한 문구만 (pip, npm, apt, curl)
NO_NETWORK_RE = re.compile(r"Temporary failure in name resolution|Temporary failure resolving|EAI_AGAIN|Could not resolve host|Network is unreachable")


def _compose(host, p, name, args, code, timeout=1800, file=None):
    """저장한 결과로만 실행한다. code 가 None 이면 실패해도 계속한다."""
    cmd = [*COMPOSE, "--progress", "plain", "-p", name, "-f", file or _state(host, name, "compose.json"), *args]
    p.log("$ docker compose " + " ".join(["-p", name, *args]))
    rc, out = host.run(cmd, log=p.log, timeout=timeout, env=RUN_ENV)
    if rc != 0 and code:
        if PORT_BUSY_RE.search(out):
            raise JobError("port_in_use")
        if code == "build_failed" and NO_NETWORK_RE.search(out):
            code = "build_no_network"
        if code == "pull_failed":
            code = registry_auth.why(out, code)
        raise JobError(code, "\n".join([ln for ln in out.splitlines() if ln.strip()][-6:])[-1200:])
    return out


def _up(host, p, name, only_these=None):
    """상태 검사를 모두 통과할 때까지 기다린다."""
    _compose(host, p, name, ["up", "-d", "--no-build", "--remove-orphans", "--wait", "--wait-timeout", "300", *(only_these or [])], "up_failed", 600)


# ---------------- 이미지 유지. 새 이미지로 바꾸는 것은 업데이트(stack_update.py)와 편집에서 이미지를 바꿀 때뿐이다 ----------------
IMAGE_LABEL = "com.docker.compose.image"


def ref_of(name, service, s):
    return s.get("image") or f"{name}-{service}:latest"


def images_used(host, name):
    """{서비스: 지금 컨테이너가 쓰는 이미지 ID}. 멈춘 것도 본다. compose 가 비교하는 라벨이 있으면 그 값"""
    return {n: (cs[0].get("Labels") or {}).get(IMAGE_LABEL) or cs[0].get("ImageID") for n, cs in _members(host, name).items() if n}


def image_ids(host, refs):
    """{이미지 이름: 지금 그 이름표가 붙은 이미지 ID}. 없는 것은 뺀다."""
    out = {}
    for ref in set(refs):
        try:
            out[ref] = host.docker.image(ref)["Id"]
        except DockerError as e:
            if e.status != 404:
                raise JobError("docker_error", e.message) from None
    return out


def images_wanted(host, name):
    """{이미지 이름: 이 묶음이 쓰는 이미지 ID}. digest 로 고정한 것은 옮겨 갈 수 없어 뺀다."""
    used, out = images_used(host, name), {}
    for n, s in (load_cfg(host, name) or {"services": {}})["services"].items():
        if "@" not in ref_of(name, n, s) and used.get(n):
            out.setdefault(ref_of(name, n, s), used[n])
    return out


@contextlib.contextmanager
def _pinned(host, want):
    """compose 가 지금 이미지를 그대로 쓰게 이름표를 잠시 돌려놓는다. 끝나면 받아 둔 새 이미지에 다시 붙인다."""
    now = image_ids(host, want)
    change = {ref: i for ref, i in want.items() if now.get(ref) != i}
    _retag(host, change)
    try:
        yield
    finally:
        _retag(host, {ref: now[ref] for ref in change if ref in now})


def up_same(host, p, name, moved=False):
    """이미지를 바꾸지 않고 켠다. moved: 여는 주소가 바뀌어 컨테이너를 다시 만들어야 한다"""
    used, services = images_used(host, name), load_cfg(host, name)["services"]
    with _pinned(host, images_wanted(host, name)):
        tags = image_ids(host, [ref_of(name, n, s) for n, s in services.items()])
        # 한 태그의 서로 다른 이미지를 쓰거나 이전 이미지를 지운 묶음은 이름표로 지킬 수 없다. 있는 컨테이너를 그대로 켠다
        same = all(n not in used or used[n] == tags.get(ref_of(name, n, s)) for n, s in services.items())
        _up(host, p, name, None if same or moved else ["--no-recreate"])


def _log_services(host, p, name):
    _compose(host, p, name, ["logs", "--no-color", "--tail", "40"], None, 60)


def start(host, params, p):
    meta = _active(host, params["name"])
    if meta["status"] != "ready":
        raise JobError("stack_not_ready")
    cfg = load_cfg(host, meta["name"])
    new_address = moved(meta, cfg, server_lan_ip(host))
    if new_address:
        p.step("check")
        save(host, meta["name"], readdress(host, meta, cfg), meta["exposure"])
        _save_meta(host, meta)
    p.step("up")
    up_same(host, p, meta["name"], new_address)
    return {"name": meta["name"]}


def stop(host, params, p):
    meta = _active(host, params["name"])
    p.step("down")
    _compose(host, p, meta["name"], ["stop"], "down_failed", 300)
    return {"name": meta["name"]}


def restart(host, params, p):
    stop(host, params, p)
    return start(host, params, p)


def remove(host, params, p):
    """컨테이너와 네트워크를 지운다. 저장 데이터는 with_data 일 때만 함께 지운다."""
    name = params["name"]
    meta = _active(host, name)
    if params["confirm"] != name:
        raise JobError("invalid_param", "confirm")
    p.step("remove_stack")
    if os.path.exists(_state(host, name, "compose.json")):
        _compose(host, p, name, ["down", "--remove-orphans", *(["--volumes"] if params["with_data"] else [])], "down_failed", 300)
    if params["with_data"]:
        shutil.rmtree(_stack_dir(host, name), ignore_errors=True)
        shutil.rmtree(_state(host, name))
    else:
        _save_meta(host, meta, status="removed")
    return {"name": name, "data_kept": not params["with_data"]}


def compose(host, params, p, shown=None, ours=(), before=contextlib.nullcontext):
    """Compose 원문으로 묶음을 만들거나 고친다. 정책을 검사하고 저장한 결과로 실행한다.

    고칠 때는 바뀐 서비스만 다시 만든다. 켜지지 않으면 이전 설정으로 다시 만들어 되돌린다.
    메모리·CPU·재시작만 바뀌었으면 실행 중에 적용한다. backup 이면 먼저 데이터를 복사하고, 실패하면 데이터까지 되돌린다.
    아래 셋은 가져오기(stack_import.py)만 쓴다. shown: 비밀값을 가린 글, ours: 곧 비울 포트, before: 모든 검사를 마치고 켜기 직전에 할 일.
    """
    name, exposure, raw = params["name"], params["exposure"], params["text"]
    if hides_files(raw):
        raise JobError("policy_denied", "-: file_outside")
    path = os.path.join(_stack_dir(host, name), "compose.yaml")
    if params["create"]:
        _claim(host, name, CUSTOM, [], ())
        meta = {"name": name, "template": CUSTOM, "port": None, "domain": None, "created": time.time()}
        auto = "local"   # 주소를 쓰지 않은 포트
    else:
        meta = _active(host, name)
        if meta["status"] not in ("ready", "failed"):
            raise JobError("invalid_param", "name")
        auto = min(meta.get("auto", meta["exposure"]), exposure, key=policy.EXPOSURES.index)   # 주소를 쓰지 않은 포트를 더 넓게 열지 않는다
    old = None
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            old = f.read()
    _need_space(host)
    saved = load_cfg(host, name)
    source = load_version(host, name, params["version"])["cfg"] if params["version"] else saved
    new = {**meta, "template": CUSTOM, "origin": kind_of(meta), "exposure": exposure, "auto": auto, "ip": _bind_ip(host, auto), "lan": server_lan_ip(host)}
    p.step("check")
    if params["create"]:   # 위의 검사에서 거부되면 폴더를 남기지 않는다 (남으면 그 이름을 다시 쓸 수 없다)
        _mkdir(_stack_dir(host, name))
    editing = not params["create"] and meta["status"] == "ready"
    try:
        _write_compose(path, raw)
        try:
            cfg, hidden = render(host, new, source, params["secrets"])
        except JobError as e:
            raise JobError(e.code, compose_text.redact(e.detail or "", raw)) from None
        check(host, name, cfg, exposure)
        body = shown or compose_text.mask(raw, cfg, hidden)
        if body != raw:   # 가린 글이 같은 설정인지 확인한 뒤에만 쓴다
            _write_compose(path, body)
            try:
                same = render(host, new, cfg)[0] == cfg
            except JobError:
                same = False
            if not same:
                raise JobError("secret_place")
        ports = _published(cfg)
        busy = busy_ports(host, host.docker.containers()) & set(ports) - set(_published(saved) if editing else ours)
        if not editing:
            _check_volumes(host, name, cfg.get("volumes") or {}, True)
        if busy:
            raise JobError("port_in_use", str(min(busy)))
    except BaseException:
        if old is not None:
            _write_compose(path, old)
        elif load_meta(host, name) is None:   # 시작도 하지 않았으므로 흔적을 남기지 않는다
            shutil.rmtree(_stack_dir(host, name), ignore_errors=True)
        raise
    if meta["port"] not in ports:
        new["port"] = next(iter(ports), None)
    new["open"] = next((x["host_ip"] for v in cfg["services"].values() for x in v.get("ports") or [] if str(x.get("published")) == str(new["port"])), new["ip"])
    _label(cfg)
    if editing:
        _write_compose(path, old)
        diff = {"lines": diff_lines(old, body, meta, saved, cfg, hidden), "secrets": secrets_changed(saved, cfg, hidden)}
        try:
            result = _edit(host, p, meta, new, cfg, body, old, params["backup"])
        except JobError as e:
            if e.code in ("update_undone", "undo_failed"):
                note(host, name, p.who, "edit", e.code, **diff)
            raise
        if saved != cfg or body != old:
            keep_version(host, meta, old, saved, by=p.who, result=result, **diff)
    else:
        _save_meta(host, new, status="creating")
        with _cleanup(host, p, new):
            save(host, name, cfg, exposure)
            with before():
                launch(host, p, name, only_missing=shown is not None)
            _settle(host, name)
        result = "created"
    _save_meta(host, new, status="ready")
    return {"name": name, "applied": result}


def _published(cfg):
    return [int(x["published"]) for v in cfg["services"].values() for x in v.get("ports") or [] if str(x.get("published") or "").isdigit()]


LIVE = ("mem_limit", "cpus", "restart")   # 실행 중에 바꿀 수 있는 것


def changes(old, new):
    """(다시 만들 서비스 이름들. None 이면 전체, {실행 중에 바꿀 서비스: docker update 내용})"""
    a, b = old["services"], new["services"]
    for part in ("networks", "volumes", "secrets", "configs"):
        x, y = old.get(part) or {}, new.get(part) or {}
        if any(k in y and x[k] != y[k] for k in x):
            return None, {}
    redo, live = [], {}
    for n, s in b.items():
        o = a.get(n)
        if o == s:
            continue
        rest = lambda v: {k: w for k, w in v.items() if k not in LIVE}   # noqa: E731
        limits = o is not None and all(o.get(k) == s.get(k) or o.get(k) and s.get(k) for k in ("mem_limit", "cpus"))   # 제한을 새로 두거나 없애는 것은 다시 만들어야 한다
        if limits and rest(o) == rest(s) and not any(k in s for k in ("memswap_limit", "mem_reservation", "deploy")):
            live[n] = _update_body(s)
        else:
            redo.append(n)
    return redo, live


def _update_body(s):
    name, _, times = str(s.get("restart") or "no").partition(":")
    out = {"RestartPolicy": {"Name": name, **({"MaximumRetryCount": int(times)} if times.isdigit() else {})}}
    if s.get("mem_limit"):
        out.update(Memory=int(s["mem_limit"]), MemorySwap=2 * int(s["mem_limit"]))   # 도커 기본과 같게 스왑 포함 두 배
    if s.get("cpus"):
        out["NanoCpus"] = round(float(s["cpus"]) * 1e9)
    return out


def _members(host, name):
    """{서비스: 컨테이너들}"""
    out = {}
    for c in host.docker.containers():
        if _project_of(c) == name:
            out.setdefault((c.get("Labels") or {}).get("com.docker.compose.service"), []).append(c)
    return out


def _edit(host, p, meta, new, cfg, body, old_text, backup):
    """이미 있는 묶음에 적용한다. 실패하면 되돌린다. 적용한 방법을 돌려준다: none | live | recreated"""
    from . import stack_backup   # 고치기 전 데이터로 되돌리는 데 쓴다
    name = meta["name"]
    old = load_cfg(host, name)
    path = os.path.join(_stack_dir(host, name), "compose.yaml")
    redo, live = changes(old, cfg)
    members = _members(host, name)
    gone = [n for n in old["services"] if n not in cfg["services"]]
    if redo is not None and (redo or gone or backup or any(n not in members for n in live)):   # 어차피 다시 만들거나, 바꿀 컨테이너가 없다
        redo, live = [*redo, *live], {}

    def put():
        _write_compose(path, body)
        save(host, name, cfg, new["exposure"])

    if redo == [] and not gone and (live or old == cfg):
        done = []
        try:
            if live:
                p.step("live")
            for n, change in live.items():
                for c in members[n]:
                    done.append((c["Id"], _update_body(old["services"][n])))
                    p.log(f"$ docker update {(c.get('Names') or ['?'])[0].lstrip('/')}")
                    host.docker.container_post(c["Id"], "update", body=change)
        except DockerError as e:
            for cid, was in done:
                with contextlib.suppress(DockerError):
                    host.docker.container_post(cid, "update", body=was)
            raise JobError("update_undone", e.message) from None
        put()
        return "live" if live else "none"

    # 내려받기와 빌드는 바꾸기 전에 한다. 여기서 실패하면 아무것도 멈추지 않는다
    build = [n for n, s in cfg["services"].items() if "build" in s and (redo is None or n in redo)]
    images = _built(host, name, old, build)
    nxt = _state(host, name, "next.json")
    try:
        check(host, name, cfg, new["exposure"])
        _write(nxt, json.dumps(cfg), 0o600)
        p.step("pull")
        _compose(host, p, name, ["pull", "--ignore-buildable", "--policy", "missing", *(redo or [])], "pull_failed", file=nxt)
        if build:
            p.step("build")
            _compose(host, p, name, ["build", *build], "build_failed", file=nxt)
    except BaseException:
        _retag(host, images)
        raise
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(nxt)

    with _pinned(host, {ref: i for ref, i in images_wanted(host, name).items() if ref not in images}):   # 받아 둔 새 이미지로 함께 바뀌지 않게
        if backup:
            with stack_backup.undoable(host, p, name, "before_update", "update_undone"):
                put()
                p.step("up")
                _up(host, p, name)
                _settle(host, name)
            return "recreated"
        names = _targets(cfg, redo, members)
        try:
            put()
            p.step("up")
            _up(host, p, name, names)
            _settle(host, name)
        except Exception as e:  # noqa: BLE001 - 무엇이 실패했든 되돌린다
            why = f"{getattr(e, 'code', type(e).__name__)}: {getattr(e, 'detail', None) or ''}"
            p.log(f"실패: {why}")
            _log_services(host, p, name)
            p.step("undo_update")
            try:
                _write_compose(path, old_text)
                _write(_state(host, name, "compose.json"), json.dumps(old), 0o600)
                _retag(host, images)
                _up(host, p, name, names and ["--no-deps", *sorted(n for n in {*names[1:], *gone} if n in old["services"])])
            except Exception as e2:  # noqa: BLE001
                raise JobError("undo_failed", f"{why}\n{getattr(e2, 'code', type(e2).__name__)}: {getattr(e2, 'detail', None) or ''}") from None
            raise JobError("update_undone", why) from None
    return "recreated"


def _targets(cfg, redo, members):
    """compose up 에 넘길 [--no-deps, 바뀐 서비스...]. 전체를 켜야 하면 None. 바꾸지 않은 컨테이너는 다시 시작하지 않게 한다."""
    if not redo or any("profiles" in s for s in cfg["services"].values()):
        return None
    rest_up = all(c.get("State") == "running" for n in cfg["services"] if n not in redo for c in members.get(n) or [{}])
    return ["--no-deps", *redo] if rest_up else None


def _built(host, name, cfg, services):
    """빌드가 이름표를 옮기기 전의 이미지 {이름: ID}"""
    out = {}
    for n in services:
        ref = (cfg["services"].get(n) or {}).get("image") or f"{name}-{n}"
        with contextlib.suppress(DockerError):
            out[ref] = host.docker.image(ref)["Id"]
    return out


def _retag(host, images):
    for ref, iid in images.items():
        repo, _, tag = ref.rpartition(":") if ":" in ref.rsplit("/", 1)[-1] else (ref, "", "latest")
        with contextlib.suppress(DockerError):
            host.docker.image_tag(iid, repo, tag)


SETTLE = 6   # 상태 검사가 없는 컨테이너가 켜지자마자 꺼지는지 지켜보는 시간(초)


def _settle(host, name):
    """compose 는 상태 검사가 없는 컨테이너가 한순간 켜진 것도 정상으로 본다. 잠깐 지켜본 뒤 되풀이해 꺼지면 실패로 본다."""
    def mine():
        return [c for cs in _members(host, name).values() for c in cs]
    if all("(healthy)" in (c.get("Status") or "") for c in mine()):
        return
    time.sleep(SETTLE)
    for c in mine():
        i = host.docker.inspect(c["Id"])
        st = i["State"]
        if st["Status"] in ("restarting", "dead") or st["Status"] == "exited" and st.get("ExitCode") or (i.get("RestartCount") or 0) >= 3:
            raise JobError("up_failed", f"{i['Name'].lstrip('/')}: {c.get('Status') or st['Status']}")


# ---------------- 변경 이력 ----------------
#   versions/<id>.json        적용한 변경. 바꾸기 전 설정이 들어 있어 되돌릴 수 있다
#   versions/<id>.note.json   실패해서 되돌려진 변경과 업데이트. 되돌릴 설정이 없으므로 위의 5개를 밀어내지 않게 따로 센다
VERSION_RE = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{4}")
KEEP_VERSIONS = 5
MAX_LINES, MAX_WIDTH = 60, 200
NOTE = ".note"


def _record(host, name, ext, **data):
    """비밀값이 들어 있을 수 있으므로 root 만 읽는다."""
    d = _state(host, name, "versions")
    os.makedirs(d, mode=0o700, exist_ok=True)
    now = time.time()
    vid = time.strftime("%Y%m%d-%H%M%S-", time.localtime(now)) + f"{int(now % 1 * 65536):04x}"   # 이름순이 시간순이다
    _write(os.path.join(d, f"{vid}{ext}.json"), json.dumps({"id": vid, "created": now, **data}), 0o600)
    for old in versions(host, name, ext)[KEEP_VERSIONS:]:
        os.unlink(os.path.join(d, f"{old}{ext}.json"))


def keep_version(host, meta, body, cfg, **info):
    """바꾸기 전 설정을 남긴다."""
    _record(host, meta["name"], "", text=compose_text.mask(plain(meta, body), cfg), cfg=cfg, kind="edit", **info)


def note(host, name, by, kind, result, **info):
    """되돌릴 설정이 없는 변경: 업데이트와, 실패해서 되돌려진 편집"""
    _record(host, name, NOTE, by=by, kind=kind, result=result, **info)


def versions(host, name, ext=""):
    end = ext + ".json"
    try:
        return sorted((f[:-len(end)] for f in os.listdir(_state(host, name, "versions")) if f.endswith(end) and VERSION_RE.fullmatch(f[:-len(end)])), reverse=True)
    except FileNotFoundError:
        return []


def load_version(host, name, vid, ext=""):
    if vid not in versions(host, name, ext):
        raise JobError("version_not_found")
    with open(_state(host, name, "versions", f"{vid}{ext}.json"), encoding="utf-8") as f:
        return json.load(f)


def secrets_changed(old, new, hidden=()):
    """값이 달라진 비밀 환경변수의 이름. 값은 돌려주지 않는다."""
    env = lambda c, s: ((c["services"].get(s) or {}).get("environment") or {})   # noqa: E731
    keys = {*compose_text.secrets_of(old, hidden), *compose_text.secrets_of(new, hidden)}
    return sorted(f"{s}.{k}" for s in old["services"] for k, x in env(old, s).items() if k in keys and k in env(new, s) and env(new, s)[k] != x)


def diff_lines(old_text, new_text, meta, old, new, hidden=()):
    """바뀐 줄 [["-" | "+", 줄]]. 두 설정의 비밀값은 어느 쪽 글에 있든 가린다."""
    a = compose_text.mask(plain(meta, old_text), old, hidden).split("\n")
    b = compose_text.mask(plain(meta, new_text), new, hidden).split("\n")
    secret = {w for c in (old, new) for vs in compose_text.secrets_of(c, hidden).values() for v in vs for w in (v, v.replace("$$", "$")) if len(w) >= 6 and w != compose_text.MASK}
    out = []
    for op, i, j, k, n in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op != "equal":
            out += [["-", x] for x in a[i:j] if x.strip()] + [["+", x] for x in b[k:n] if x.strip()]
    for row in out:
        for v in sorted(secret, key=len, reverse=True):
            row[1] = row[1].replace(v, compose_text.MASK)
        row[1] = row[1][:MAX_WIDTH]
    return [*out[:MAX_LINES], *([["…", str(len(out) - MAX_LINES)]] if len(out) > MAX_LINES else [])]


def changes_at(host, name):
    """[(시각, 종류)]. 그래프에 표시한다. 되돌려진 것도 그때 다시 켜졌으므로 넣는다."""
    out = []
    for ext in ("", NOTE):
        for v in versions(host, name, ext):
            with contextlib.suppress(JobError, OSError, ValueError):   # 그사이 지워짐
                r = load_version(host, name, v, ext)
                if r.get("result") != "none":
                    out.append((r["created"], r.get("kind", "edit")))
    return sorted(out)


def stack_history(ctx, p):
    """누가, 언제, 바뀐 줄, 결과. 비밀값은 *** 로만 보인다. revert 인 것은 docker_stack.version 으로 불러올 수 있다."""
    only(p, ["name"])
    name = text(p, "name", STACK_RE)
    meta, cfg = _editable(ctx, name)
    with open(os.path.join(_stack_dir(ctx.host, name), "compose.yaml"), encoding="utf-8") as f:
        after, after_cfg = f.read(), cfg
    rows = []
    for v in versions(ctx.host, name):   # 최근 것부터. 예전 형식에는 바뀐 줄이 없어 그다음 설정과 비교한다
        r = load_version(ctx.host, name, v)
        lines = r["lines"] if "lines" in r else diff_lines(r["text"], after, meta, r["cfg"], after_cfg)
        rows.append({"id": v, "created": r["created"], "by": r.get("by"), "kind": "edit", "result": r.get("result"), "lines": lines,
                     "secrets": r["secrets"] if "secrets" in r else secrets_changed(r["cfg"], after_cfg), "images": {}, "revert": True})
        after, after_cfg = r["text"], r["cfg"]
    for v in versions(ctx.host, name, NOTE):
        r = load_version(ctx.host, name, v, NOTE)
        rows.append({"id": v, "created": r["created"], "by": r.get("by"), "kind": r["kind"], "result": r["result"], "lines": r.get("lines", []), "secrets": r.get("secrets", []),
                     "images": r.get("images", {}), "revert": False})
    return {"data": sorted(rows, key=lambda r: r["created"], reverse=True), "commands": []}


def plain(meta, body):
    """예전 템플릿의 글에서 DAC 가 넘기던 값을 채워 보통 Compose 글로 만든다."""
    if meta["template"] == CUSTOM:
        return body
    values = {"BIND_IP": meta["ip"], "PORT": meta["port"], "DOMAIN": meta["domain"] or "", "APP_PORT": meta.get("app_port") or ""}
    return re.sub(r"\$\{(BIND_IP|PORT|DOMAIN|APP_PORT)\}", lambda m: str(values[m[1]]), body)


def hides_files(body):
    """label_file 을 쓰는가. compose 는 이 파일을 펼친 뒤 흔적을 남기지 않아 정책이 위치를 검사할 수 없다.
    "label\\x5ffile" 처럼 바꿔 쓴 것도 찾도록 YAML 의 역슬래시 표기를 먼저 푼다."""
    s = re.sub(r"\\\r?\n[ \t]*", "", body)
    s = re.sub(r"\\(?:x([0-9a-fA-F]{2})|u([0-9a-fA-F]{4})|U([0-9a-fA-F]{8}))", lambda m: chr(min(int(m[1] or m[2] or m[3], 16), 0x10FFFF)), s)
    return "label_file" in s


def _write_compose(path, body):
    """비밀값이 들어 있을 수 있으므로 root 와 dac 만 읽게 한다."""
    _write(path, body, 0o600)
    if os.geteuid() == 0:
        os.chown(path, 0, pwd.getpwnam(RENDER_USER).pw_gid)
        os.chmod(path, 0o640)


JOBS = {"docker_stack.compose": compose, "docker_stack.start": start, "docker_stack.stop": stop, "docker_stack.restart": restart,
        "docker_stack.remove": remove}


# ---------------- 조회 (중개 서비스에서) ----------------
def address(meta):
    scheme, ip = LEGACY_SCHEME.get(kind_of(meta)), meta.get("open") or meta["ip"]
    if not meta["port"]:
        return None
    if meta["domain"]:
        return f"https://{meta['domain']}"
    return f"{scheme}://{ip}:{meta['port']}" if scheme else f"{ip}:{meta['port']}"


def stacks(ctx, containers):
    """DAC 로 만든 묶음마다 (화면에 줄 것, meta, 컨테이너들). state: running | starting | unhealthy | partial | stopped | creating | failed"""
    groups = {}
    for c in containers:
        groups.setdefault(_project_of(c), []).append(c)
    for m in all_meta(ctx.host):
        if m["status"] == "removed":
            continue
        cs = groups.get(m["name"], [])
        up = [c for c in cs if c.get("State") == "running"]
        text_ = " ".join(c.get("Status") or "" for c in up)
        state = m["status"] if m["status"] != "ready" else "stopped" if not up else "partial" if len(up) < _count(ctx.host, m["name"]) \
            else "unhealthy" if "(unhealthy)" in text_ else "starting" if "(health: starting)" in text_ else "running"
        yield {**{k: m[k] for k in ("name", "template", "exposure", "created", "port")}, "custom": m["template"] == CUSTOM, "state": state, "address": address(m),
               "web": kind_of(m) in LEGACY_SCHEME, "login": login_of(ctx.host, m), "has_data": bool((load_cfg(ctx.host, m["name"]) or {}).get("volumes"))}, m, cs


def stack_list(ctx, p):
    only(p, [])
    return {"data": [row for row, _m, _cs in stacks(ctx, ctx.docker.containers())], "commands": ["docker compose ls"]}


def _count(host, name):
    """떠 있어야 하는 컨테이너 수"""
    n = 0
    for s in ((load_cfg(host, name) or {}).get("services") or {}).values():
        want = s.get("scale", (s.get("deploy") or {}).get("replicas"))
        n += 1 if want is None else int(want)
    return n


def stack_options(ctx, p):
    """만들기 화면의 기본값을 정하는 데 필요한 것: 쓸 수 없는 이름과 포트, 데이터가 남아 있는 지운 묶음, 이 서버의 주소"""
    only(p, [])
    rows = ctx.docker.containers()
    metas = all_meta(ctx.host)
    kept = {m["name"] for m in metas if m["status"] in ("removed", "failed") and m["template"] == CUSTOM}
    names = {m["name"] for m in metas} | {_project_of(c) for c in rows if _project_of(c)} | {n.lstrip("/") for c in rows for n in c.get("Names") or []}
    names |= {v["Name"].rsplit("_", 1)[0] for v in ctx.docker.volumes() if "_" in v["Name"] and (v.get("Labels") or {}).get("dac.managed") != "true"}   # 남의 데이터
    return {"data": {"names": sorted(names - kept), "kept": sorted(kept), "ports": sorted(busy_ports(ctx.host, rows)), "lan_ip": server_lan_ip(ctx.host)}, "commands": []}


def stack_secret(ctx, p):
    """데이터베이스 접속 비밀번호. 사용자가 '비밀번호 보기'를 눌렀을 때만 부른다. 누가 봤는지는 기록하고 값은 기록하지 않는다."""
    only(p, ["name"])
    name = text(p, "name", STACK_RE)
    meta = load_meta(ctx.host, name)
    login = meta and meta["status"] != "removed" and login_of(ctx.host, meta)
    if not login:
        raise ActionError("stack_not_found", name)
    try:
        with open(os.path.join(_stack_dir(ctx.host, name), "secrets", "db_password"), encoding="ascii") as f:
            return {"data": {**login, "password": f.read()}, "commands": []}
    except FileNotFoundError:
        raise ActionError("stack_not_found", name) from None


def _editable(ctx, name):
    meta = load_meta(ctx.host, name)
    cfg = load_cfg(ctx.host, name)
    if not meta or not cfg or meta["status"] not in ("ready", "failed"):
        raise ActionError("stack_not_found", name)
    return meta, cfg


def stack_source(ctx, p):
    """편집기가 여는 것: 비밀값을 가린 Compose 글, 주소를 쓰지 않은 포트가 열리는 범위, 남이 쓰는 포트, 이전 설정 목록"""
    only(p, ["name"])
    name = text(p, "name", STACK_RE)
    meta, cfg = _editable(ctx, name)
    with open(os.path.join(_stack_dir(ctx.host, name), "compose.yaml"), encoding="utf-8") as f:
        body = compose_text.mask(plain(meta, f.read()), cfg)
    busy = busy_ports(ctx.host, ctx.docker.containers()) - set(_published(cfg))
    olds = [{"id": v, "created": load_version(ctx.host, name, v)["created"]} for v in versions(ctx.host, name)]
    return {"data": {"name": name, "text": body, "exposure": meta["exposure"], "auto": meta.get("auto", meta["exposure"]), "lan_ip": server_lan_ip(ctx.host), "ports": sorted(busy), "versions": olds}, "commands": []}


def stack_version(ctx, p):
    """이전 설정의 글과, 지금과 값이 다른 비밀값의 이름"""
    only(p, ["name", "id"])
    name = text(p, "name", STACK_RE)
    _meta, cfg = _editable(ctx, name)
    try:
        v = load_version(ctx.host, name, text(p, "id", VERSION_RE))
    except JobError as e:
        raise ActionError(e.code) from None
    return {"data": {"id": v["id"], "text": v["text"], "secrets_changed": secrets_changed(v["cfg"], cfg)}, "commands": []}


def stack_reveal(ctx, p):
    """가린 환경변수 하나의 값. 사용자가 '값 보기'를 눌렀을 때만 부른다. 누가 봤는지는 기록하고 값은 기록하지 않는다."""
    only(p, ["name", "service", "key"])
    name, service, key = text(p, "name", STACK_RE), text(p, "service", SERVICE_RE), text(p, "key", SERVICE_RE)
    _meta, cfg = _editable(ctx, name)
    env = (cfg["services"].get(service) or {}).get("environment") or {}
    if env.get(key) is None:
        raise ActionError("secret_not_found", f"{service}: {key}")
    return {"data": {"value": str(env[key]).replace("$$", "$")}, "commands": []}


ACTIONS = {
    "docker_stack.source": ("call", stack_source, ("name",), True),
    "docker_stack.history": ("call", stack_history, ("name",), True),
    "docker_stack.version": ("call", stack_version, ("name", "id"), True),
    "docker_stack.reveal": ("call", stack_reveal, ("name", "service", "key"), False),
    "docker_stack.list": ("call", stack_list, (), True),
    "docker_stack.options": ("call", stack_options, (), True),
    "docker_stack.secret": ("call", stack_secret, ("name",), False),
}
