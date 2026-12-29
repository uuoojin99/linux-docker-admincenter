"""보안 정책 검사. 표준 라이브러리만 사용한다.

check_compose(): `docker compose config --format json` 으로 펼친 결과를 검사한다.
check_container(): 이미 있는 컨테이너의 inspect 결과를 검사한다 (터미널 접속 전).

모르는 키는 통과시키지 않는다. compose 에 새 기능이 생겨도 우회로가 되지 않게 하기 위해서다.
"""
import ipaddress
import os
import re

EXPOSURES = ("local", "lan", "internet")
LOOPBACK = {"127.0.0.1", "::1"}

# 도커 기본 capability 묶음. cap_drop: ALL 뒤에 이 안에서만 다시 추가할 수 있다.
SAFE_CAPS = {"CHOWN", "DAC_OVERRIDE", "FSETID", "FOWNER", "MKNOD", "NET_RAW", "SETGID", "SETUID",
             "SETFCAP", "SETPCAP", "NET_BIND_SERVICE", "SYS_CHROOT", "KILL", "AUDIT_WRITE"}
SAFE_SECURITY_OPT = {"no-new-privileges", "no-new-privileges:true", "no-new-privileges=true"}

# 그대로 두어도 되는 서비스 키 (깊은 검사 없음)
PLAIN_SERVICE_KEYS = {
    "annotations", "attach", "blkio_config", "cap_drop", "command", "configs", "container_name",
    "cpu_count", "cpu_percent", "cpu_period", "cpu_quota", "cpu_rt_period", "cpu_rt_runtime",
    "cpu_shares", "cpus", "cpuset", "depends_on", "dns", "dns_opt", "dns_search", "domainname",
    "entrypoint", "environment", "expose", "external_links", "extra_hosts", "group_add",
    "healthcheck", "hostname", "image", "init", "labels", "links", "logging", "mac_address",
    "mem_limit", "mem_reservation", "mem_swappiness", "memswap_limit", "networks", "oom_kill_disable",
    "oom_score_adj", "pids_limit", "platform", "profiles", "pull_policy", "read_only", "restart",
    "scale", "secrets", "shm_size", "stdin_open", "stop_grace_period", "stop_signal", "storage_opt",
    "sysctls", "tmpfs", "tty", "ulimits", "user", "working_dir",
}
CHECKED_SERVICE_KEYS = {
    "privileged", "pid", "ipc", "network_mode", "uts", "userns_mode", "cgroup", "devices",
    "device_cgroup_rules", "gpus", "cap_add", "security_opt", "runtime", "cgroup_parent", "provider",
    "post_start", "pre_stop", "volumes_from", "volumes", "ports", "env_file", "label_file", "build",
    "deploy",
}
TOP_KEYS = {"name", "services", "networks", "volumes", "secrets", "configs"}
BUILD_KEYS = {"context", "dockerfile", "dockerfile_inline", "args", "ssh", "cache_from", "cache_to",
              "additional_contexts", "entitlements", "extra_hosts", "isolation", "privileged", "labels",
              "no_cache", "pull", "network", "shm_size", "target", "secrets", "tags", "ulimits",
              "platforms", "provenance", "sbom"}
SENSITIVE_HOST_PATHS = ("/etc", "/root", "/run", "/var/run", "/proc", "/sys", "/dev", "/boot",
                        "/var/lib/docker", "/var/lib/containerd", "/home")


# 거부 이유와 경고의 전체 목록. 화면 문구(policy.<코드>)가 모두 있는지 시험이 확인한다.
VIOLATIONS = {
    "invalid", "unknown_key", "project_name", "privileged", "host_pid", "host_ipc", "host_network", "host_uts",
    "host_userns", "host_cgroup", "outside_namespace", "network_mode", "devices", "capability", "security_opt",
    "runtime", "cgroup_parent", "provider", "volumes_from", "mount_type", "bind_outside", "bind_writable",
    "bind_option", "volume_undeclared", "volume_external", "volume_driver", "volume_driver_opts", "volume_name",
    "network_undeclared", "network_external", "network_driver", "network_driver_opts", "network_name",
    "file_outside", "build_outside", "build_option", "port_scope", "docker_socket", "sensitive_bind",
}
WARNINGS = {"image_latest", "run_as_root", "no_memory_limit", "no_healthcheck"}

# 값의 모양이 다르면 검사를 건너뛰지 않고 거부한다
_SHAPES = {
    "ports": list, "volumes": list, "cap_add": list, "security_opt": list, "volumes_from": list, "devices": list,
    "post_start": list, "pre_stop": list, "env_file": list, "label_file": list,
    "deploy": dict, "healthcheck": dict, "build": dict, "networks": (dict, list), "image": str,
    "network_mode": str, "pid": str, "ipc": str, "uts": str, "userns_mode": str, "cgroup": str,
}


def _v(out, code, service=None, detail=None):
    assert code in VIOLATIONS, code
    out.append({"code": code, "service": service, "detail": detail})


def _norm_cap(c):
    c = str(c).upper()
    return c[4:] if c.startswith("CAP_") else c


def _inside(path, root):
    """path 가 root 안인가. 심볼릭 링크와 .. 를 모두 푼 뒤 비교한다."""
    if not isinstance(path, str) or not os.path.isabs(path):
        return False
    root_r = os.path.realpath(root)
    for p in (os.path.normpath(path), os.path.realpath(path)):
        try:
            if os.path.commonpath([p, root_r]) != root_r:
                return False
        except ValueError:
            return False
    return True


def _is_lan(ip):
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return a.is_private and not a.is_unspecified and not a.is_link_local


def _ns(out, svc, key, value, host_code):
    if value in (None, ""):
        return
    v = str(value)
    if v == "host":
        _v(out, host_code, svc, f"{key}: host")
    elif v.startswith("container:"):
        _v(out, "outside_namespace", svc, f"{key}: {v}")


def _check_mount(out, svc, m, stack_dir, top_volumes):
    if not isinstance(m, dict):
        _v(out, "mount_type", svc, str(m))
        return
    t = m.get("type")
    if t == "bind":
        src = m.get("source")
        if not _inside(src, stack_dir):
            _v(out, "bind_outside", svc, src)
        if m.get("read_only") is not True:
            _v(out, "bind_writable", svc, src)
        bind = m.get("bind") or {}
        for k, val in bind.items():
            if k == "propagation" and val not in ("private", "rprivate"):
                _v(out, "bind_option", svc, f"propagation={val}")
            elif k not in ("propagation", "create_host_path", "selinux"):
                _v(out, "bind_option", svc, k)
    elif t == "volume":
        src = m.get("source")
        if src and src not in top_volumes:
            _v(out, "volume_undeclared", svc, src)
    elif t == "tmpfs":
        pass
    else:
        _v(out, "mount_type", svc, t)


def _check_build(out, svc, b, stack_dir):
    if not isinstance(b, dict):
        _v(out, "build_outside", svc, str(b))
        return
    for k in b:
        if k not in BUILD_KEYS:
            _v(out, "unknown_key", svc, f"build.{k}")
    if not _inside(b.get("context"), stack_dir):
        _v(out, "build_outside", svc, b.get("context"))
    df = b.get("dockerfile")
    if isinstance(df, str) and os.path.isabs(df) and not _inside(df, stack_dir):
        _v(out, "build_outside", svc, df)
    for name, ctx in (b.get("additional_contexts") or {}).items():
        if not (isinstance(ctx, str) and (ctx.startswith("docker-image://") or _inside(ctx, stack_dir))):
            _v(out, "build_outside", svc, f"additional_contexts.{name}")
    if b.get("network") not in (None, "", "default", "none"):
        _v(out, "build_option", svc, f"network={b.get('network')}")
    for k in ("entitlements", "ssh", "cache_to"):
        if b.get(k):
            _v(out, "build_option", svc, k)
    if b.get("privileged"):
        _v(out, "build_option", svc, "privileged")
    for c in b.get("cache_from") or []:
        if "type=local" in str(c):
            _v(out, "build_option", svc, "cache_from type=local")


def _check_files(out, svc, items, stack_dir):
    for item in items or []:
        p = item.get("path") if isinstance(item, dict) else item
        if not _inside(p, stack_dir):
            _v(out, "file_outside", svc, p)


def _check_service(out, warns, name, s, stack_dir, exposure, top_volumes, top_networks):
    if not isinstance(s, dict):
        _v(out, "unknown_key", name, "service is not an object")
        return
    for k in s:
        if k not in PLAIN_SERVICE_KEYS and k not in CHECKED_SERVICE_KEYS and not k.startswith("x-"):
            _v(out, "unknown_key", name, k)

    bad = [k for k, want in _SHAPES.items() if s.get(k) is not None and not isinstance(s[k], want)]
    for k in bad:
        # 이름공간·네트워크 값이 문자열이 아니면 무엇을 뜻하는지 알 수 없다
        _v(out, "network_mode" if k == "network_mode" else "invalid", name, k)
    if bad:
        return

    if s.get("privileged"):
        _v(out, "privileged", name, "privileged: true")
    for hook_key in ("post_start", "pre_stop"):
        for h in s.get(hook_key) or []:
            if isinstance(h, dict) and h.get("privileged"):
                _v(out, "privileged", name, f"{hook_key}.privileged")
    _ns(out, name, "pid", s.get("pid"), "host_pid")
    _ns(out, name, "ipc", s.get("ipc"), "host_ipc")
    _ns(out, name, "network_mode", s.get("network_mode"), "host_network")
    mode = s.get("network_mode") or ""
    if mode not in ("", "none", "bridge", "default", "host") and not mode.startswith(("service:", "container:")):
        _v(out, "network_mode", name, mode)   # 다른 서비스의 네트워크 이름 등
    for net in s.get("networks") or []:
        if net not in top_networks:
            _v(out, "network_undeclared", name, str(net))
    for key, code in (("uts", "host_uts"), ("userns_mode", "host_userns"), ("cgroup", "host_cgroup")):
        if s.get(key) == "host":
            _v(out, code, name, f"{key}: host")
    if s.get("devices") or s.get("device_cgroup_rules") or s.get("gpus"):
        _v(out, "devices", name, "devices")
    resources = (s.get("deploy") or {}).get("resources")
    if resources is not None and not isinstance(resources, dict):
        _v(out, "invalid", name, "deploy.resources")
        return
    reservations = (resources or {}).get("reservations") or {}
    if reservations.get("devices"):
        _v(out, "devices", name, "deploy.resources.reservations.devices")
    for cap in s.get("cap_add") or []:
        if _norm_cap(cap) not in SAFE_CAPS:
            _v(out, "capability", name, _norm_cap(cap))
    for opt in s.get("security_opt") or []:
        if str(opt).strip() not in SAFE_SECURITY_OPT:
            _v(out, "security_opt", name, str(opt))
    if s.get("runtime") not in (None, "", "runc"):
        _v(out, "runtime", name, s.get("runtime"))
    if s.get("cgroup_parent"):
        _v(out, "cgroup_parent", name, s.get("cgroup_parent"))
    if "provider" in s:
        _v(out, "provider", name, "provider")
    for vf in s.get("volumes_from") or []:
        if str(vf).startswith("container:"):
            _v(out, "volumes_from", name, str(vf))
    for m in s.get("volumes") or []:
        _check_mount(out, name, m, stack_dir, top_volumes)
    _check_files(out, name, s.get("env_file"), stack_dir)
    _check_files(out, name, s.get("label_file"), stack_dir)
    if "build" in s:
        _check_build(out, name, s["build"], stack_dir)

    for p in s.get("ports") or []:
        ip = p.get("host_ip") if isinstance(p, dict) else None
        if not ip:
            _v(out, "port_scope", name, f"{p}: host_ip missing")
        elif exposure == "local" and ip not in LOOPBACK:
            _v(out, "port_scope", name, f"{ip} not allowed for local")
        elif exposure == "lan" and ip not in LOOPBACK and not _is_lan(ip):   # 0.0.0.0 은 공인 주소에도 열린다
            _v(out, "port_scope", name, f"{ip} not allowed for lan")

    # 경고 (허용하되 알림)
    image = s.get("image")
    if image and "@sha256:" not in image:
        last = image.rsplit("/", 1)[-1]
        if ":" not in last or last.endswith(":latest"):
            _w(warns, "image_latest", name, image)
    user = str(s.get("user") or "")
    if user in ("", "root", "0") or user.split(":")[0] in ("root", "0"):
        _w(warns, "run_as_root", name, user or None)
    limits = (resources or {}).get("limits") or {}
    if not s.get("mem_limit") and not limits.get("memory"):
        _w(warns, "no_memory_limit", name, None)
    hc = s.get("healthcheck")
    if not hc or hc.get("disable"):
        _w(warns, "no_healthcheck", name, None)


def _w(warns, code, service, detail):
    assert code in WARNINGS, code
    warns.append({"code": code, "service": service, "detail": detail})


def check_compose(cfg, project, *, stacks_dir, exposure="local"):
    """펼친 compose 설정을 검사한다. 입력을 바꾸지 않는다.

    반환: {"ok": bool, "violations": [...], "warnings": [...]}
    """
    if exposure not in EXPOSURES:
        raise ValueError("exposure")
    out, warns = [], []
    try:
        _check_all(out, warns, cfg, project, stacks_dir, exposure)
    except (TypeError, AttributeError, ValueError, KeyError) as e:   # 예상 밖의 모양 = 통과시키지 않는다
        _v(out, "invalid", None, type(e).__name__)
    return {"ok": not out, "violations": out, "warnings": warns}


def _check_all(out, warns, cfg, project, stacks_dir, exposure):
    if not isinstance(cfg, dict) or not isinstance(cfg.get("services"), dict):
        _v(out, "invalid", None, "config must be an object with services")
        return
    stack_dir = os.path.join(stacks_dir, project)

    for k in cfg:
        if k not in TOP_KEYS and not k.startswith("x-"):
            _v(out, "unknown_key", None, k)
    if cfg.get("name") != project:
        _v(out, "project_name", None, f"{cfg.get('name')!r} != {project!r}")

    for section in ("volumes", "networks", "secrets", "configs"):
        if cfg.get(section) is not None and not isinstance(cfg[section], dict):
            _v(out, "invalid", None, section)
            return
    top_volumes = cfg.get("volumes") or {}
    top_networks = cfg.get("networks") or {}
    for vname, vol in top_volumes.items():
        vol = vol or {}
        # compose 는 이름이 같은 기존 볼륨·네트워크를 external 표시 없이도 그대로 쓴다. 이 서비스의 이름만 허용한다.
        if vol.get("name") not in (None, f"{project}_{vname}"):
            _v(out, "volume_name", None, f"{vname}: {vol.get('name')}")
        if vol.get("external"):
            _v(out, "volume_external", None, vname)
        if vol.get("driver") not in (None, "", "local"):
            _v(out, "volume_driver", None, f"{vname}: {vol.get('driver')}")
        opts = vol.get("driver_opts") or {}
        if "device" in opts or "bind" in str(opts.get("o", "")).split(","):
            _v(out, "volume_driver_opts", None, vname)

    for nname, net in top_networks.items():
        net = net or {}
        if net.get("name") not in (None, f"{project}_{nname}"):
            _v(out, "network_name", None, f"{nname}: {net.get('name')}")
        if net.get("external"):   # 바깥 네트워크(host 포함)에 붙지 않게
            _v(out, "network_external", None, nname)
        if net.get("driver") not in (None, "", "bridge"):
            _v(out, "network_driver", None, f"{nname}: {net.get('driver')}")
        if net.get("driver_opts"):
            _v(out, "network_driver_opts", None, nname)

    for section in ("secrets", "configs"):
        for sname, item in (cfg.get(section) or {}).items():
            item = item or {}
            if "file" in item and not _inside(item["file"], stack_dir):
                _v(out, "file_outside", None, f"{section}.{sname}")
            if item.get("external"):
                _v(out, "file_outside", None, f"{section}.{sname}: external")

    for sname, svc in cfg["services"].items():
        _check_service(out, warns, sname, svc, stack_dir, exposure, top_volumes, top_networks)


DOCKER_SOCKETS = re.compile(r"(^|/)(docker|containerd|podman)\.sock$")


def check_container(inspect):
    """기존 컨테이너의 위험 설정 목록. 비어 있으면 터미널 접속을 허용한다."""
    out = []
    hc = inspect.get("HostConfig") or {}
    if hc.get("Privileged"):
        _v(out, "privileged")
    for key, code in (("PidMode", "host_pid"), ("IpcMode", "host_ipc"), ("NetworkMode", "host_network"),
                      ("UsernsMode", "host_userns"), ("UTSMode", "host_uts"), ("CgroupnsMode", "host_cgroup")):
        if hc.get(key) == "host":
            _v(out, code)
    if hc.get("Devices") or hc.get("DeviceRequests") or hc.get("DeviceCgroupRules"):
        _v(out, "devices")
    for cap in hc.get("CapAdd") or []:
        if _norm_cap(cap) not in SAFE_CAPS:
            _v(out, "capability", detail=_norm_cap(cap))
    for opt in hc.get("SecurityOpt") or []:
        o = str(opt)
        if "unconfined" in o or o.replace(":", "=") == "label=disable":
            _v(out, "security_opt", detail=o)
    for m in inspect.get("Mounts") or []:
        if m.get("Type") != "bind":
            continue
        src = m.get("Source") or ""
        if DOCKER_SOCKETS.search(src):
            _v(out, "docker_socket", detail=src)
        elif src == "/" or any(src == p or src.startswith(p + "/") for p in SENSITIVE_HOST_PATHS):
            _v(out, "sensitive_bind", detail=src)
    return out
