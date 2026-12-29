"""서비스(스택) 만들기·시작·중지·삭제. 만들기 등은 root 실행기 안에서, 조회는 중개 서비스에서 실행한다. 표준 라이브러리만 사용.

만드는 순서 (보안 규칙 7):
  템플릿을 /srv/dac/stacks/<이름> 에 복사 → dac 권한으로 `docker compose config` → 정책 검사
  → /var/lib/dac-broker/stacks/<이름>/compose.json (root 전용) 에 저장 → 저장한 결과로 실행

비밀번호는 <이름>/secrets/ (root 전용 폴더) 의 파일로만 넘긴다. 명령행, 환경변수, 기록에 넣지 않는다.
"""
import contextlib
import ipaddress
import json
import os
import pwd
import re
import secrets
import shutil
import stat
import string
import time

from . import catalog, policy, uploads
from .dockerapi import DockerError
from .engine_jobs import _need_space, _write
from .jobs import JobError
from .params import STACK_RE, ActionError, only, text

STACKS = "/srv/dac/stacks"
STATE = "/var/lib/dac-broker/stacks"
UPLOADS = "/var/lib/dac/uploads"
CUSTOM = "custom"   # Compose 를 직접 쓴 서비스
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


def _is_template(v):
    try:
        catalog.load(v)
        return True
    except KeyError:
        return False


def _port(v):
    return v is None or isinstance(v, int) and not isinstance(v, bool) and 1024 <= v <= 65535


def _source(v):
    """올린 내용: 웹이 저장한 파일의 이름표, 실행할 파일, 앱이 여는 번호"""
    return v is None or (isinstance(v, dict) and set(v) == {"upload", "entry", "port"} and isinstance(v["upload"], str) and uploads.TOKEN_RE.fullmatch(v["upload"]) is not None
                         and (v["entry"] is None or isinstance(v["entry"], str) and uploads.ENTRY_RE.fullmatch(v["entry"]) is not None)
                         and (v["port"] is None or isinstance(v["port"], int) and not isinstance(v["port"], bool) and 1 <= v["port"] <= 65535))


SPEC = {
    "docker_stack.create": {"name": _name, "template": _is_template, "exposure": lambda v: isinstance(v, str) and v in policy.EXPOSURES, "port": _port,
                            "domain": lambda v: v is None or isinstance(v, str) and DOMAIN_RE.fullmatch(v) is not None,
                            "source": _source},
    "docker_stack.compose": {"name": _name, "text": lambda v: isinstance(v, str) and 0 < len(v) <= MAX_COMPOSE and "\0" not in v,
                             "exposure": lambda v: isinstance(v, str) and v in policy.EXPOSURES, "create": lambda v: isinstance(v, bool)},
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


def template(host, meta):
    """템플릿 정보. 직접 쓴 서비스는 저장한 설정에서 만든다."""
    if meta["template"] != CUSTOM:
        return catalog.load(meta["template"])
    cfg = load_cfg(host, meta["name"]) or {}
    return {"id": CUSTOM, "kind": CUSTOM, "scheme": None, "volumes": sorted(cfg.get("volumes") or {}), "secrets": []}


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
def create(host, params, p):
    name, tid = params["name"], params["template"]
    tpl = catalog.load(tid)
    exposure, domain = params["exposure"], params["domain"]
    if exposure not in tpl["exposures"] or bool(tpl.get("domain")) != bool(domain):
        raise JobError("invalid_param", "exposure" if exposure not in tpl["exposures"] else "domain")
    fixed = "extra_ports" in tpl
    if fixed and params["port"] is not None:
        raise JobError("invalid_param", "port")
    port = tpl["port"] if fixed else params["port"] or tpl["port"]
    source = params["source"]
    if source and not tpl.get("upload") or not source and tpl.get("upload_required"):
        raise JobError("invalid_param", "source")

    _claim(host, name, tid, tpl["volumes"], (port, *tpl.get("extra_ports", [])))
    ip = _bind_ip(host, exposure)
    _need_space(host)
    p.step("prepare")
    meta = {"name": name, "template": tid, "exposure": exposure, "port": port, "domain": domain, "ip": ip, "created": time.time()}
    with _opened(host, source, tpl) as up:
        meta.update(app_info(up, source, tpl))
        _save_meta(host, meta, status="creating")
        with _cleanup(host, p, meta):
            copy_files(host, meta, tpl, up)
            _make_secrets(host, name, tpl["secrets"])
            p.step("check")
            save(host, name, render(host, meta), exposure)
            launch(host, p, name)
    _save_meta(host, meta, status="ready", release=catalog.release(tid))
    drop_upload(host, source)
    return {"name": name}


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


# ---------------- 올린 내용 ----------------
@contextlib.contextmanager
def _opened(host, source, tpl):
    """웹이 저장한 zip 을 연다. 웹의 폴더는 믿지 않으므로 링크와 주인을 확인하고, 내용도 여기서 다시 검사한다."""
    if not source:
        yield None
        return
    try:
        d = os.open(host.path(UPLOADS), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise JobError("upload_missing") from None
    try:
        fd = os.open(source["upload"] + ".zip", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=d)
        with os.fdopen(fd, "rb") as f:
            st, owner = os.fstat(fd), os.fstat(d).st_uid
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != owner:
                raise JobError("upload_missing")
            up = uploads.Upload(f)
            if up.info["kind"] != tpl["upload"]:
                raise JobError("upload_bad", "kind")
            yield up
    except uploads.UploadError as e:
        raise JobError("upload_bad", e.code) from None
    except FileNotFoundError as e:
        if e.filename == source["upload"] + ".zip":
            raise JobError("upload_missing") from None
        raise
    finally:
        os.close(d)


def drop_upload(host, source):
    if source:
        with contextlib.suppress(OSError):
            os.unlink(os.path.join(host.path(UPLOADS), source["upload"] + ".zip"))


def app_info(up, source, tpl):
    """메타에 남길 앱 정보. 실행할 파일은 올린 파일 안에 있는 것만 받는다."""
    if not up:
        return {}
    if tpl["upload"] in ("static", "java"):
        return {"uploaded": True}
    entry = source["entry"]
    if entry is None and not up.info["start"] or entry is not None and entry not in up.info["entries"]:
        raise JobError("invalid_param", "entry")
    if source["port"] is None:
        raise JobError("invalid_param", "port")
    return {"uploaded": True, "entry": entry, "app_port": source["port"]}


def _cmd(meta, tpl):
    if meta.get("entry") is None:
        return ["npm", "start"]
    return ["python", "-u", meta["entry"]] if tpl["upload"] == "python" else ["node", meta["entry"]]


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


def copy_files(host, meta, tpl, up=None):
    """템플릿 파일을 쓴다. 올린 내용(up)이 있으면 내용 폴더를 통째로 바꾸고, 전에 올린 내용은 덮어쓰지 않는다."""
    dst, content = _stack_dir(host, meta["name"]), tpl.get("content")
    _mkdir(dst)
    for rel, body in catalog.files(tpl["id"]):
        if meta.get("uploaded") and rel.startswith(content + "/"):
            continue
        if meta.get("app_port"):
            body = body.replace("@APP_PORT@", str(meta["app_port"])).replace("@CMD@", json.dumps(_cmd(meta, tpl)))
        _mkdir(dst, os.path.dirname(rel))
        _write(os.path.join(dst, rel), body, 0o644)
    if up:
        new = os.path.join(host.path(STACKS), ".new-" + meta["name"])   # 서비스 이름은 . 으로 시작할 수 없다
        shutil.rmtree(new, ignore_errors=True)
        try:
            up.extract(new)
            old = os.path.join(dst, content)
            shutil.rmtree(old, ignore_errors=True)
            _mkdir(dst, os.path.dirname(content))
            os.rename(new, old)
        finally:
            shutil.rmtree(new, ignore_errors=True)


def _mkdir(base, rel=""):
    for part in [base, *(os.path.join(base, *rel.split("/")[:i + 1]) for i in range(rel.count("/") + 1 if rel else 0))]:
        os.makedirs(part, mode=0o755, exist_ok=True)
        os.chmod(part, 0o755)


def _make_secrets(host, name, keys):
    d = os.path.join(_stack_dir(host, name), "secrets")
    if not keys:
        return
    os.makedirs(d, mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)   # 서버의 다른 계정은 폴더에 들어올 수 없다. 파일은 컨테이너 안의 일반 계정도 읽어야 해서 0444
    chars = string.ascii_letters + string.digits
    for k in keys:
        if not os.path.exists(os.path.join(d, k)):
            _write(os.path.join(d, k), "".join(secrets.choice(chars) for _ in range(24)), 0o444)


def render(host, meta):
    """dac 권한으로 설정을 펼친다. root 만 읽을 수 있는 파일을 끌어들이지 못한다."""
    name = meta["name"]
    d = _stack_dir(host, name)
    env = {"BIND_IP": meta["ip"], "PORT": str(meta["port"]), "DOMAIN": meta["domain"] or "", "APP_PORT": str(meta.get("app_port") or "")}
    # env_file 은 풀지 않고 그대로 두어 정책이 위치를 검사하게 한다
    rc, out, err = host.output([*COMPOSE, "--project-directory", d, "-p", name, "-f", os.path.join(d, "compose.yaml"), "config", "--no-env-resolution",
                                "--format", "json"], env={**RENDER_ENV, **(env if meta["template"] != CUSTOM else {})}, user=RENDER_USER, cwd=d)
    if rc != 0:
        raise JobError("compose_invalid", err.strip()[-1000:])
    try:
        cfg = json.loads(out)
    except ValueError:
        raise JobError("compose_invalid", "not json") from None
    if meta["template"] == CUSTOM:   # 여는 주소를 쓰지 않은 포트는 고른 범위에만 연다
        for svc in (cfg.get("services") or {}).values():
            for port in svc.get("ports") or [] if isinstance(svc, dict) else []:
                if isinstance(port, dict) and not port.get("host_ip"):
                    port["host_ip"] = meta["ip"]
    return cfg


def check(host, name, cfg, exposure):
    res = policy.check_compose(cfg, name, stacks_dir=host.path(STACKS), exposure=exposure)
    if not res["ok"]:   # 값 원문은 남기지 않는다
        raise JobError("policy_denied", ", ".join(sorted({f"{v['service'] or '-'}: {v['code']}" for v in res["violations"]})))


def save(host, name, cfg, exposure):
    check(host, name, cfg, exposure)
    for item in [*cfg["services"].values(), *(cfg.get("volumes") or {}).values()]:
        labels = item.get("labels") or {}
        if isinstance(labels, list):
            labels = dict(x.partition("=")[::2] for x in labels)
        item["labels"] = {**labels, "dac.managed": "true"}
    _write(_state(host, name, "compose.json"), json.dumps(cfg), 0o600)


# 빌드가 인터넷에 연결하지 못한 것이 분명한 문구만 (pip, npm, apt, curl)
NO_NETWORK_RE = re.compile(r"Temporary failure in name resolution|Temporary failure resolving|EAI_AGAIN|Could not resolve host|Network is unreachable")


def _compose(host, p, name, args, code, timeout=1800):
    """저장한 결과로만 실행한다. code 가 None 이면 실패해도 계속한다."""
    cmd = [*COMPOSE, "--progress", "plain", "-p", name, "-f", _state(host, name, "compose.json"), *args]
    p.log("$ docker compose " + " ".join(["-p", name, *args]))
    rc, out = host.run(cmd, log=p.log, timeout=timeout, env=RUN_ENV)
    if rc != 0 and code:
        if PORT_BUSY_RE.search(out):
            raise JobError("port_in_use")
        if code == "build_failed" and NO_NETWORK_RE.search(out):
            code = "build_no_network"
        raise JobError(code, "\n".join([ln for ln in out.splitlines() if ln.strip()][-6:])[-1200:])
    return out


def _up(host, p, name):
    """상태 검사를 모두 통과할 때까지 기다린다."""
    _compose(host, p, name, ["up", "-d", "--no-build", "--remove-orphans", "--wait", "--wait-timeout", "300"], "up_failed", 600)


def _log_services(host, p, name):
    _compose(host, p, name, ["logs", "--no-color", "--tail", "40"], None, 60)


def start(host, params, p):
    meta = _active(host, params["name"])
    if meta["status"] != "ready":
        raise JobError("stack_not_ready")
    if meta["exposure"] == "lan" and meta["ip"] != _bind_ip(host, "lan"):   # 서버 주소가 바뀌었으면 새 주소로 연다
        p.step("check")
        meta["ip"] = _bind_ip(host, "lan")
        save(host, meta["name"], render(host, meta), "lan")
        _save_meta(host, meta)
    p.step("up")
    _up(host, p, meta["name"])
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


def compose(host, params, p):
    """Compose 를 직접 쓴 서비스를 만들거나 고친다. 템플릿과 똑같이 정책을 검사하고 저장한 결과로 실행한다."""
    from . import stack_backup   # 고치기 전 상태로 되돌리는 데 쓴다
    name, exposure = params["name"], params["exposure"]
    if hides_files(params["text"]):
        raise JobError("policy_denied", "-: file_outside")
    path = os.path.join(_stack_dir(host, name), "compose.yaml")
    if params["create"]:
        _claim(host, name, CUSTOM, [], ())
        meta = {"name": name, "template": CUSTOM, "port": None, "domain": None, "created": time.time()}
        _mkdir(_stack_dir(host, name))
    else:
        meta = _active(host, name)
        if meta["template"] != CUSTOM or meta["status"] not in ("ready", "failed"):
            raise JobError("invalid_param", "name")
    old = None
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            old = f.read()
    _need_space(host)
    new = {**meta, "exposure": exposure, "ip": _bind_ip(host, exposure)}
    p.step("check")
    editing = not params["create"] and meta["status"] == "ready"
    try:
        _write_compose(path, params["text"])
        cfg = render(host, new)
        check(host, name, cfg, exposure)
        ports = [int(x["published"]) for v in cfg["services"].values() for x in v.get("ports") or [] if str(x.get("published") or "").isdigit()]
        if not editing:
            _check_volumes(host, name, cfg.get("volumes") or {}, True)
            busy = busy_ports(host, host.docker.containers()) & set(ports)
            if busy:
                raise JobError("port_in_use", str(min(busy)))
    except BaseException:
        if old is not None:
            _write_compose(path, old)
        elif load_meta(host, name) is None:   # 시작도 하지 않았으므로 흔적을 남기지 않는다
            shutil.rmtree(_stack_dir(host, name), ignore_errors=True)
        raise
    new["port"] = ports[0] if ports else None

    def apply():
        _write_compose(path, params["text"])
        save(host, name, cfg, exposure)
        launch(host, p, name)

    if editing:
        _write_compose(path, old)
        with stack_backup.undoable(host, p, name, "before_update", "update_undone"):
            apply()
    else:
        _save_meta(host, new, status="creating")
        with _cleanup(host, p, new):
            apply()
    _save_meta(host, new, status="ready")
    return {"name": name}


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


JOBS = {"docker_stack.create": create, "docker_stack.compose": compose, "docker_stack.start": start, "docker_stack.stop": stop, "docker_stack.restart": restart,
        "docker_stack.remove": remove}


# ---------------- 조회 (중개 서비스에서) ----------------
def address(meta):
    scheme = catalog.load(meta["template"])["scheme"] if meta["template"] != CUSTOM else None
    if not meta["port"]:
        return None
    if meta["domain"]:
        return f"https://{meta['domain']}"
    return f"{scheme}://{meta['ip']}:{meta['port']}" if scheme else f"{meta['ip']}:{meta['port']}"


def stack_list(ctx, p):
    """DAC 로 만든 서비스. state: running | starting | unhealthy | partial | stopped | creating | failed"""
    only(p, [])
    groups = {}
    for c in ctx.docker.containers():
        groups.setdefault(_project_of(c), []).append(c)
    rows = []
    for m in all_meta(ctx.host):
        if m["status"] == "removed":
            continue
        cs = groups.get(m["name"], [])
        up = [c for c in cs if c.get("State") == "running"]
        text_ = " ".join(c.get("Status") or "" for c in up)
        state = m["status"] if m["status"] != "ready" else "stopped" if not up else "partial" if len(up) < _count(ctx.host, m["name"]) \
            else "unhealthy" if "(unhealthy)" in text_ else "starting" if "(health: starting)" in text_ else "running"
        tpl = template(ctx.host, m)
        rows.append({**{k: m[k] for k in ("name", "template", "exposure", "created", "port")}, "kind": tpl["kind"], "state": state, "address": address(m),
                     "web": bool(tpl["scheme"]), "login": tpl.get("login"), "has_data": bool(tpl["volumes"]), "upload": tpl.get("upload"),
                     "update": m["status"] == "ready" and tpl["id"] != CUSTOM and m.get("release") != catalog.release(tpl["id"])})
    return {"data": rows, "commands": ["docker compose ls"]}


def _count(host, name):
    """떠 있어야 하는 컨테이너 수"""
    n = 0
    for s in ((load_cfg(host, name) or {}).get("services") or {}).values():
        want = s.get("scale", (s.get("deploy") or {}).get("replicas"))
        n += 1 if want is None else int(want)
    return n


def stack_options(ctx, p):
    """만들기 화면의 기본값을 정하는 데 필요한 것: 쓸 수 없는 이름과 포트, 이 서버의 주소, 남은 메모리"""
    only(p, [])
    rows = ctx.docker.containers()
    names = {m["name"] for m in all_meta(ctx.host)} | {_project_of(c) for c in rows if _project_of(c)}
    names |= {v["Name"].rsplit("_", 1)[0] for v in ctx.docker.volumes() if "_" in v["Name"]}
    mem = re.search(r"^MemAvailable:\s+(\d+)", _read(ctx.host, "/proc/meminfo"), re.M)
    return {"data": {"names": sorted(names), "ports": sorted(busy_ports(ctx.host, rows)), "lan_ip": server_lan_ip(ctx.host),
                     "mem_available": int(mem[1]) * 1024 if mem else None}, "commands": []}


def stack_secret(ctx, p):
    """데이터베이스 접속 비밀번호. 사용자가 '비밀번호 보기'를 눌렀을 때만 부른다. 누가 봤는지는 기록하고 값은 기록하지 않는다."""
    only(p, ["name"])
    name = text(p, "name", STACK_RE)
    meta = load_meta(ctx.host, name)
    login = meta and meta["status"] != "removed" and template(ctx.host, meta).get("login")
    if not login:
        raise ActionError("stack_not_found", name)
    try:
        with open(os.path.join(_stack_dir(ctx.host, name), "secrets", "db_password"), encoding="ascii") as f:
            return {"data": {**login, "password": f.read()}, "commands": []}
    except FileNotFoundError:
        raise ActionError("stack_not_found", name) from None


def stack_source(ctx, p):
    """직접 쓴 Compose 원문 (고치기 화면). 비밀값이 들어 있을 수 있어 누가 봤는지 기록한다."""
    only(p, ["name"])
    name = text(p, "name", STACK_RE)
    meta = load_meta(ctx.host, name)
    if not meta or meta["template"] != CUSTOM or meta["status"] == "removed":
        raise ActionError("stack_not_found", name)
    with open(os.path.join(_stack_dir(ctx.host, name), "compose.yaml"), encoding="utf-8") as f:
        return {"data": {"name": name, "text": f.read(), "exposure": meta["exposure"]}, "commands": []}


ACTIONS = {
    "docker_stack.source": ("call", stack_source, ("name",), False),
    "docker_stack.list": ("call", stack_list, (), True),
    "docker_stack.options": ("call", stack_options, (), True),
    "docker_stack.secret": ("call", stack_secret, ("name",), False),
}
