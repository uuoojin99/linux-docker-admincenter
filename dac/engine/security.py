"""보안 점검: 이미 있는 컨테이너와 도커 엔진의 위험한 설정을 찾는다. 조회만 한다. 표준 라이브러리만 사용.

DAC 로 만들 수 없는 설정도 명령행이나 다른 프로그램으로 만든 컨테이너에는 있을 수 있다.
환경변수는 이름만 보고 값은 응답에 넣지 않는다.
"""
import ipaddress
import re

from . import policy
from .container_actions import _get
from .params import only

# 코드 → 심각도. 화면 문구는 security.<코드>.title / .fix
HIGH, MID, LOW = "high", "medium", "low"
CHECKS = {
    "privileged": HIGH, "docker_socket": HIGH, "host_pid": HIGH, "host_network": HIGH, "devices": HIGH, "capability": HIGH,
    "security_opt": HIGH, "sensitive_bind": HIGH, "db_open": HIGH, "host_ipc": HIGH,
    "host_uts": MID, "host_userns": MID, "host_cgroup": MID, "bind_writable": MID, "password_env": MID, "outside_namespace": MID,
    "run_as_root": LOW, "no_memory_limit": LOW, "no_new_privileges": LOW, "image_latest": LOW, "no_healthcheck": LOW,
}
ENGINE_CHECKS = {"api_open": HIGH, "no_seccomp": HIGH, "no_apparmor": MID, "insecure_registry": MID, "docker_group": MID}
DB_PORTS = {5432, 3306, 6379, 27017, 1433, 1521, 9200, 11211}
SECRET_ENV_RE = re.compile(r"PASSWORD|PASSWD|SECRET|TOKEN|API_?KEY|PRIVATE_?KEY|CREDENTIAL", re.I)
ROOT_USERS = {"", "0", "root"}


def scope(ip):
    """누가 접속할 수 있는가. 모르는 값이면 가장 넓게 본다."""
    try:
        a = ipaddress.ip_address(ip or "0.0.0.0")
    except ValueError:
        return "internet"
    return "local" if a.is_loopback else "lan" if a.is_private and not a.is_unspecified else "internet"


def check(c):
    """inspect 결과 하나 → {코드: [자세한 내용]}"""
    cfg, hc = c.get("Config") or {}, c.get("HostConfig") or {}
    found = {}

    def add(code, detail=None):
        rows = found.setdefault(code, [])
        if detail and detail not in rows:
            rows.append(str(detail)[:200])

    for v in policy.check_container(c):
        add(v["code"], v["detail"])
    for key in ("PidMode", "IpcMode", "NetworkMode"):
        if str(hc.get(key) or "").startswith("container:"):
            add("outside_namespace", key)
    for m in c.get("Mounts") or []:
        if m.get("Type") == "bind" and m.get("RW") and not policy.DOCKER_SOCKETS.search(m.get("Source") or ""):
            add("bind_writable", m.get("Source"))
    for port, binds in (hc.get("PortBindings") or {}).items():
        num = str(port).split("/")[0]
        if num.isdigit() and int(num) in DB_PORTS and any(scope((b or {}).get("HostIp")) == "internet" for b in binds or []):
            add("db_open", num)
    for e in cfg.get("Env") or []:
        k, _, v = str(e).partition("=")
        if v and SECRET_ENV_RE.search(k) and not k.upper().endswith(("_FILE", "_PATH")):
            add("password_env", k)
    if str(cfg.get("User") or "").split(":")[0] in ROOT_USERS:
        add("run_as_root")
    if not hc.get("Memory"):
        add("no_memory_limit")
    if not any(str(o).replace(":", "=") in ("no-new-privileges", "no-new-privileges=true") for o in hc.get("SecurityOpt") or []):
        add("no_new_privileges")
    image = str(cfg.get("Image") or "")
    if "@sha256:" not in image and not image.startswith("sha256:") and (":" not in image.rsplit("/", 1)[-1] or image.endswith(":latest")):
        add("image_latest", image)
    if ((cfg.get("Healthcheck") or {}).get("Test") or ["NONE"])[0] == "NONE":
        add("no_healthcheck")
    return found


def check_engine(info, group=""):
    """docker info 와 /etc/group → {코드: [자세한 내용]}"""
    out = {}
    if any("without encryption" in str(w) for w in info.get("Warnings") or []):
        out["api_open"] = []
    opts = " ".join(str(o) for o in info.get("SecurityOptions") or [])
    if "name=seccomp" not in opts or "profile=unconfined" in opts:
        out["no_seccomp"] = []
    if "name=apparmor" not in opts:
        out["no_apparmor"] = []
    reg = info.get("RegistryConfig") or {}
    bad = [r for r in reg.get("InsecureRegistryCIDRs") or [] if r not in ("127.0.0.0/8", "::1/128")]
    bad += [k for k, v in (reg.get("IndexConfigs") or {}).items() if not (v or {}).get("Secure", True)]
    if bad:
        out["insecure_registry"] = [str(b)[:200] for b in bad]
    for line in group.splitlines():
        p = line.split(":")
        if p[0] == "docker" and len(p) > 3 and p[3].strip():
            out["docker_group"] = [u for u in p[3].strip().split(",") if u]
    return out


def _rows(found, levels):
    order = (HIGH, MID, LOW)
    return sorted(({"code": k, "level": levels[k], "detail": v} for k, v in found.items()), key=lambda r: (order.index(r["level"]), r["code"]))


def container(ctx, p):
    """컨테이너 하나의 고칠 것"""
    only(p, ["container"])
    c, name = _get(ctx, p)
    return {"data": {"name": name, "findings": _rows(check(c), CHECKS)}, "commands": [f"docker inspect {name}"]}


def engine(ctx, p):
    """도커 자체의 고칠 것"""
    only(p, [])
    try:
        with open(ctx.host.path("/etc/group"), encoding="utf-8", errors="replace") as f:
            group = f.read()
    except OSError:
        group = ""
    return {"data": {"findings": _rows(check_engine(ctx.docker.info(), group), ENGINE_CHECKS)}, "commands": ["docker info"]}


ACTIONS = {"docker_security.container": ("call", container, ("container",), True), "docker_security.engine": ("call", engine, (), True)}
