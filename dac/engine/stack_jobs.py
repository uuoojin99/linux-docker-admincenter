"""서비스(스택) 만들기·시작·중지·삭제. 만들기 등은 root 실행기 안에서, 조회는 중개 서비스에서 실행한다. 표준 라이브러리만 사용.

만드는 순서 (보안 규칙 7):
  템플릿을 /srv/dac/stacks/<이름> 에 복사 → dac 권한으로 `docker compose config` → 정책 검사
  → /var/lib/dac-broker/stacks/<이름>/compose.json (root 전용) 에 저장 → 저장한 결과로 실행

비밀번호는 <이름>/secrets/ (root 전용 폴더) 의 파일로만 넘긴다. 명령행, 환경변수, 기록에 넣지 않는다.
"""
import ipaddress
import json
import os
import re
import secrets
import shutil
import string
import time

from . import catalog, policy
from .dockerapi import DockerError
from .engine_jobs import _need_space, _write
from .jobs import JobError
from .params import STACK_RE, ActionError, only, text

STACKS = "/srv/dac/stacks"
STATE = "/var/lib/dac-broker/stacks"
COMPOSE = ["/usr/bin/docker", "compose"]
RENDER_USER = "dac"
RENDER_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "HOME": "/nonexistent",
              "DOCKER_CONFIG": "/nonexistent"}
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


SPEC = {
    "docker_stack.create": {"name": _name, "template": _is_template, "exposure": lambda v: isinstance(v, str) and v in policy.EXPOSURES, "port": _port,
                            "domain": lambda v: v is None or isinstance(v, str) and DOMAIN_RE.fullmatch(v) is not None},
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

    # 같은 이름: 지웠거나 만들다 실패한 같은 종류의 서비스만 저장 데이터와 비밀번호를 이어서 쓴다
    old = load_meta(host, name)
    if old and old["status"] not in ("removed", "failed"):
        raise JobError("stack_exists", name)
    containers = host.docker.containers()
    if any(_project_of(c) == name for c in containers) or not old and os.path.lexists(_stack_dir(host, name)):
        raise JobError("stack_exists", name)
    again = bool(old and old["template"] == tid)
    if old and not again:
        raise JobError("data_left", name)
    _check_volumes(host, name, tpl, again)
    busy = busy_ports(host, containers)
    for x in (port, *tpl.get("extra_ports", [])):
        if x in busy:
            raise JobError("port_in_use", str(x))
    ip = _bind_ip(host, exposure)
    _need_space(host)

    p.step("prepare")
    meta = {"name": name, "template": tid, "exposure": exposure, "port": port, "domain": domain, "ip": ip, "created": time.time()}
    _save_meta(host, meta, status="creating")
    try:
        _copy_files(host, name, tid)
        _make_secrets(host, name, tpl["secrets"])
        p.step("check")
        cfg = render(host, name, {"BIND_IP": ip, "PORT": str(port), "DOMAIN": domain or ""})
        save(host, name, cfg, exposure)
        p.step("pull")
        _compose(host, p, name, ["pull", "--ignore-buildable"], "pull_failed")
        if tpl.get("build"):
            p.step("build")
            _compose(host, p, name, ["build", "--pull"], "build_failed")
        p.step("up")
        _up(host, p, name)
    except BaseException:
        _save_meta(host, meta, status="failed")
        if os.path.exists(_state(host, name, "compose.json")):   # 컨테이너와 네트워크만 지운다. 저장 데이터는 남긴다
            p.step("undo")
            _log_services(host, p, name)
            _compose(host, p, name, ["down", "--remove-orphans"], None)
        raise
    _save_meta(host, meta, status="ready")
    return {"name": name}


def _check_volumes(host, name, tpl, again):
    """같은 이름의 저장 데이터가 이미 있으면, 이 서비스가 만든 보통 볼륨일 때만 이어서 쓴다."""
    for key in tpl["volumes"]:
        vol = f"{name}_{key}"
        try:
            v = host.docker.volume(vol)
        except DockerError as e:
            if e.status == 404:
                continue
            raise JobError("docker_error", e.message) from None
        if not again or (v.get("Labels") or {}).get("dac.managed") != "true" or v.get("Options"):
            raise JobError("data_left", vol)


def _copy_files(host, name, tid):
    src, dst = catalog.path(tid), _stack_dir(host, name)
    os.makedirs(dst, mode=0o755, exist_ok=True)
    os.chmod(dst, 0o755)
    for root, _dirs, files in os.walk(src):
        out = os.path.join(dst, os.path.relpath(root, src))
        os.makedirs(out, mode=0o755, exist_ok=True)
        os.chmod(out, 0o755)
        for f in files:
            if f != "template.json":
                with open(os.path.join(root, f), encoding="utf-8") as fh:
                    _write(os.path.join(out, f), fh.read(), 0o644)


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


def render(host, name, env):
    """dac 권한으로 설정을 펼친다. root 만 읽을 수 있는 파일을 끌어들이지 못한다."""
    d = _stack_dir(host, name)
    rc, out, err = host.output([*COMPOSE, "--project-directory", d, "-p", name, "-f", os.path.join(d, "compose.yaml"), "config", "--format", "json"],
                               env={**RENDER_ENV, **env}, user=RENDER_USER, cwd=d)
    if rc != 0:
        raise JobError("compose_invalid", err.strip()[-1000:])
    try:
        return json.loads(out)
    except ValueError:
        raise JobError("compose_invalid", "not json") from None


def save(host, name, cfg, exposure):
    res = policy.check_compose(cfg, name, stacks_dir=host.path(STACKS), exposure=exposure)
    if not res["ok"]:   # 값 원문은 남기지 않는다
        raise JobError("policy_denied", ", ".join(sorted({f"{v['service'] or '-'}: {v['code']}" for v in res["violations"]})))
    for item in [*cfg["services"].values(), *(cfg.get("volumes") or {}).values()]:
        labels = item.get("labels") or {}
        if isinstance(labels, list):
            labels = dict(x.partition("=")[::2] for x in labels)
        item["labels"] = {**labels, "dac.managed": "true"}
    _write(_state(host, name, "compose.json"), json.dumps(cfg), 0o600)


def _compose(host, p, name, args, code, timeout=1800):
    """저장한 결과로만 실행한다. code 가 None 이면 실패해도 계속한다."""
    cmd = [*COMPOSE, "--progress", "plain", "-p", name, "-f", _state(host, name, "compose.json"), *args]
    p.log("$ docker compose " + " ".join(["-p", name, *args]))
    rc, out = host.run(cmd, log=p.log, timeout=timeout, env=RUN_ENV)
    if rc != 0 and code:
        if PORT_BUSY_RE.search(out):
            raise JobError("port_in_use")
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


JOBS = {"docker_stack.create": create, "docker_stack.start": start, "docker_stack.stop": stop, "docker_stack.restart": restart,
        "docker_stack.remove": remove}


# ---------------- 조회 (중개 서비스에서) ----------------
def address(meta):
    scheme = catalog.load(meta["template"])["scheme"]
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
        tpl = catalog.load(m["template"])
        rows.append({**{k: m[k] for k in ("name", "template", "exposure", "created", "port")}, "kind": tpl["kind"], "state": state, "address": address(m),
                     "web": bool(tpl["scheme"]), "login": tpl.get("login"), "has_data": bool(tpl["volumes"])})
    return {"data": rows, "commands": ["docker compose ls"]}


def _count(host, name):
    try:
        with open(_state(host, name, "compose.json"), encoding="utf-8") as f:
            return len(json.load(f)["services"])
    except (OSError, ValueError, KeyError):
        return 0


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
    login = meta and meta["status"] != "removed" and catalog.load(meta["template"]).get("login")
    if not login:
        raise ActionError("stack_not_found", name)
    try:
        with open(os.path.join(_stack_dir(ctx.host, name), "secrets", "db_password"), encoding="ascii") as f:
            return {"data": {**login, "password": f.read()}, "commands": []}
    except FileNotFoundError:
        raise ActionError("stack_not_found", name) from None


ACTIONS = {
    "docker_stack.list": ("call", stack_list, (), True),
    "docker_stack.options": ("call", stack_options, (), True),
    "docker_stack.secret": ("call", stack_secret, ("name",), False),
}
