"""도커 설치·업그레이드·설정·제거 작업 (root 실행기 안에서만 실행). 표준 라이브러리만 사용.

명령은 모두 정해져 있고, 바깥에서 들어오는 값은 validate() 를 통과한 버전·패키지 이름·설정 세 개뿐이다.
"""
import json
import os
import time

from . import hostinfo as hi
from .dockerapi import DockerError
from .jobs import JobError

APT = ["/usr/bin/apt-get", "-y", "-q", "-o", "DPkg::Lock::Timeout=300", "-o", "Dpkg::Options::=--force-confold"]
KEYRING = "/etc/apt/keyrings/docker.asc"
SOURCES = "/etc/apt/sources.list.d/docker.sources"
RECOMMENDED = {"live_restore": True, "log_max_size": "10m", "log_max_file": 3}


class Progress:
    def __init__(self, step, log, percent=lambda n: None, who=None):
        self.step = step
        self.log = log
        self.percent = percent
        self.who = who   # 요청한 관리자. 변경 이력에 남긴다


# ---------------- 값 검사 (중개 서비스와 실행기가 각각 부른다) ----------------
def _version(v):
    return isinstance(v, str) and hi.version_key(v) is not None


def _conflicts(v):
    return isinstance(v, list) and all(isinstance(x, str) and x in hi.CONFLICTS for x in v) and len(set(v)) == len(v)


SPEC = {
    "docker_engine.install": {"version": lambda v: v is None or _version(v), "remove_conflicts": _conflicts},
    "docker_engine.upgrade": {"version": _version},
    "docker_engine.configure": {
        "live_restore": lambda v: isinstance(v, bool),
        "log_max_size": lambda v: isinstance(v, str) and hi.SIZE_RE.fullmatch(v) is not None,
        "log_max_file": lambda v: isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 100},
    "docker_engine.start": {},
    "docker_engine.remove": {"confirm": lambda v: v == "docker"},
}


def validate(kind, params, kinds=SPEC):
    spec = kinds.get(kind)
    if spec is None:
        raise JobError("invalid_param", "kind")
    if not isinstance(params, dict) or set(params) != set(spec):
        raise JobError("invalid_param", "params")
    for k, ok in spec.items():
        if not ok(params[k]):
            raise JobError("invalid_param", k)


# ---------------- 도구 ----------------
def _must(host, p, cmd, code, timeout=1800):
    p.log("$ " + " ".join(cmd))
    rc, out = host.run(cmd, log=p.log, timeout=timeout)
    if rc != 0:
        tail = [ln for ln in out.splitlines() if ln.strip()][-5:]
        raise JobError(code, "\n".join(tail)[-1000:])
    return out


def _write(path, text, mode=0o644):
    os.makedirs(os.path.dirname(path), mode=0o755, exist_ok=True)
    tmp = path + ".dac-new"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
        os.fchmod(f.fileno(), mode)
    os.replace(tmp, path)


def _wait_docker(host):
    end = time.monotonic() + host.wait_seconds
    while True:
        try:
            return host.docker.negotiate()
        except DockerError:
            if time.monotonic() >= end:
                return None
            time.sleep(1)


def _running(host):
    try:
        return [c["Id"] for c in host.docker.containers() if c.get("State") == "running"]
    except DockerError:
        return []


def _bring_back(host, p, before):
    """작업 전에 실행 중이던 컨테이너를 다시 켠다. 켜지 못한 것의 이름을 돌려준다."""
    time.sleep(min(2, host.wait_seconds))   # 재시작 정책으로 스스로 켜질 시간
    failed = []
    for c in host.docker.containers():
        if c["Id"] in before and c.get("State") not in ("running", "restarting"):
            name = (c.get("Names") or [c["Id"][:12]])[0].lstrip("/")
            try:
                host.docker.start(c["Id"])
                p.log(f"다시 켬: {name}")
            except DockerError as e:
                p.log(f"켜지 못함: {name}: {e.message}")
                failed.append(name)
    return failed


def _need_space(host):
    if host.free_bytes() < hi.MIN_FREE:
        raise JobError("disk_low")


def _install_packages(host, p, version, *more):
    pk = [f"docker-ce={version}", f"docker-ce-cli={version}", *hi.PACKAGES[2:]]
    _must(host, p, [*APT, *more, "install", *pk], "apt_failed")
    _must(host, p, ["/usr/bin/apt-mark", "hold", *hi.PACKAGES], "apt_failed")   # 시스템 업데이트 때 갑자기 바뀌지 않게


def _docker_source(host):
    """도커 공식 저장소가 이미 있는가. 서명 검사를 끈 것이면 거부한다."""
    d = host.path("/etc/apt/sources.list.d")
    files = [os.path.join(d, n) for n in sorted(os.listdir(d)) if n.endswith((".list", ".sources"))]
    found = False
    for path in [host.path("/etc/apt/sources.list"), *files]:
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                lines = [ln.strip().lower() for ln in f if not ln.lstrip().startswith("#")]
        except FileNotFoundError:
            continue
        text = "\n".join(lines)
        if "://download.docker.com/" not in text:
            continue
        flat = text.replace(" ", "")
        if "http://download.docker.com/" in text or "trusted=yes" in flat or "trusted:yes" in flat or "allow-insecure" in flat:
            raise JobError("source_untrusted", os.path.basename(path))
        found = True
    return found


# ---------------- 작업 ----------------
def install(host, params, p):
    if not hi.supported(host):
        raise JobError("os_unsupported")
    if hi.installed(host, hi.PACKAGES).get("docker-ce"):
        raise JobError("already_installed")
    conflicts = sorted(hi.installed(host, hi.CONFLICTS))
    if conflicts != sorted(params["remove_conflicts"]):   # 사용자가 확인한 목록과 다르면 지우지 않는다
        raise JobError("conflicts_changed", ", ".join(conflicts))
    _need_space(host)
    has_source = _docker_source(host)

    if conflicts:
        p.step("conflicts")
        _must(host, p, [*APT, "remove", *conflicts], "apt_failed")
    p.step("repo")
    if not has_source:
        with open(hi.KEY_FILE, encoding="ascii") as f:
            _write(host.path(KEYRING), f.read())
        _write(host.path(SOURCES), "Types: deb\nURIs: https://download.docker.com/linux/ubuntu\n"
                                   f"Suites: {hi.os_release(host)['VERSION_CODENAME']}\nComponents: stable\nSigned-By: {KEYRING}\n")
    _must(host, p, [*APT, "update"], "apt_failed")
    available = hi.versions(host)
    version = params["version"] or (available[0] if available else None)
    if version not in available:
        raise JobError("version_unavailable", version)

    p.step("packages")
    if not os.path.exists(host.path(hi.CONFIG_PATH)):   # 로그가 디스크를 채우지 않게 처음부터 제한한다
        _write(host.path(hi.CONFIG_PATH), json.dumps(_merge({}, RECOMMENDED), indent=2) + "\n")
    _install_packages(host, p, version)
    p.step("start")
    _start(host, p)
    return {"version": version}


def _start(host, p):
    _must(host, p, ["/usr/bin/systemctl", "enable", "--now", "docker.service"], "docker_not_started", timeout=180)
    if not _wait_docker(host):
        raise JobError("docker_not_started")


def start(host, params, p):
    p.step("start")
    host.run(["/usr/bin/systemctl", "reset-failed", "docker.service"])
    _start(host, p)
    return {}


def upgrade(host, params, p):
    cur = hi.installed(host, hi.PACKAGES).get("docker-ce")
    if not cur:
        raise JobError("not_installed")
    version = params["version"]
    if hi.version_key(version) <= (hi.version_key(cur[0]) or (0,)):   # 이전 버전으로 내리면 데이터가 손상될 수 있다
        raise JobError("not_newer")
    _need_space(host)
    _docker_source(host)
    p.step("repo")
    _must(host, p, [*APT, "update"], "apt_failed")
    if version not in hi.versions(host):
        raise JobError("version_unavailable", version)
    before = _running(host)
    p.step("packages")
    _install_packages(host, p, version, "--allow-change-held-packages")
    p.step("start")
    _start(host, p)
    return {"version": version, "previous": cur[0], "not_restarted": _bring_back(host, p, before)}


def _merge(cfg, s):
    opts = {**cfg.get("log-opts", {}), "max-size": s["log_max_size"], "max-file": str(s["log_max_file"])}
    return {**cfg, "live-restore": s["live_restore"], "log-driver": cfg.get("log-driver", "json-file"), "log-opts": opts}


def configure(host, params, p):
    if not hi.installed(host, hi.PACKAGES).get("docker-ce"):
        raise JobError("not_installed")
    path = host.path(hi.CONFIG_PATH)
    try:
        old, cfg = hi.load_daemon(host)
    except (OSError, ValueError):
        raise JobError("config_unreadable") from None
    if cfg.get("log-driver", "json-file") not in ("json-file", "local"):
        raise JobError("config_log_driver", str(cfg["log-driver"]))

    p.step("validate")
    new = json.dumps(_merge(cfg, params), indent=2, ensure_ascii=False) + "\n"
    mode = os.stat(path).st_mode & 0o777 if old is not None else 0o644   # 원래 권한을 넓히지 않는다
    trial = path + ".dac-check"
    _write(trial, new, 0o600)
    try:
        _must(host, p, ["/usr/bin/dockerd", "--validate", "--config-file", trial], "config_rejected")
    finally:
        os.unlink(trial)

    before = _running(host)
    p.step("restart")
    if old is not None:   # 되돌리기 전에 서버가 꺼져도 이전 설정이 남아 있게
        _write(path + ".dac-backup", old, 0o600)
    _write(path, new, mode)
    if _restart(host, p) and _applied(host, params):
        return {"not_restarted": _bring_back(host, p, before)}

    p.step("rollback")
    if old is None:
        os.unlink(path)
    else:
        _write(path, old, mode)
    if not _restart(host, p):
        raise JobError("config_rollback_failed")
    failed = _bring_back(host, p, before)
    raise JobError("config_rolled_back", ", ".join(failed) or None)


def _restart(host, p):
    host.run(["/usr/bin/systemctl", "reset-failed", "docker.service"])   # 잦은 재시작 제한에 걸리지 않게
    rc, _out = host.run(["/usr/bin/systemctl", "restart", "docker.service"], log=p.log, timeout=180)
    return rc == 0 and _wait_docker(host) is not None


def _applied(host, params):
    try:
        return host.docker.info().get("LiveRestoreEnabled") is params["live_restore"]
    except DockerError:
        return False


def remove(host, params, p):
    found = hi.installed(host, (*hi.PACKAGES, "docker-ce-rootless-extras"))
    if "docker-ce" not in found:
        raise JobError("not_installed")
    p.step("remove")   # purge 를 쓰지 않는다: 이미지·볼륨(/var/lib/docker)과 설정은 남긴다
    _must(host, p, [*APT, "--allow-change-held-packages", "remove", *sorted(found)], "apt_failed")
    return {"data_kept": True}


JOBS = {"docker_engine.install": install, "docker_engine.upgrade": upgrade, "docker_engine.configure": configure,
        "docker_engine.start": start, "docker_engine.remove": remove}
