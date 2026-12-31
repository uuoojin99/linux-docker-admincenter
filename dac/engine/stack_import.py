"""DAC 밖에서 만든 컨테이너를 DAC 묶음으로 옮긴다. 표준 라이브러리만 사용.

원래 컨테이너와 볼륨은 지우지 않는다. 볼륨은 새 DAC 볼륨으로 복사한다.
모든 검사를 마친 뒤에 원래 것을 멈춘다. 멈추기 전에 되돌리기 기록을 남겨, 도중에 실패하거나 서버가 꺼져도 원래 것을 원래 재시작 정책으로 다시 켠다.
"""
import contextlib
import json
import os
import re
import secrets
import shutil

from . import policy, stack_jobs as sj
from .compose_text import MASK, URL_RE, _bytes, _yaml, hide_args, is_secret
from .dockerapi import DockerError
from .engine_jobs import _write
from .jobs import JobError
from .params import ActionError, choice, only, text
from .stack_backup import KEY_RE, SPARE, _size

IMPORTS = "/var/lib/dac-broker/imports"
LABEL = "com.docker.compose."
PROJECT_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,127}")
CID_RE = re.compile(r"[0-9a-f]{12,64}")
ANON_RE = re.compile(r"[0-9a-f]{64}")
ON = ("running", "restarting", "paused")
CLOCK = ("/etc/localtime", "/etc/timezone")
ANY = ("", "0.0.0.0", "::")
SPEC = {"docker_import.run": {"project": lambda v: v is None or isinstance(v, str) and PROJECT_RE.fullmatch(v) is not None,
                              "container": lambda v: v is None or isinstance(v, str) and CID_RE.fullmatch(v) is not None,
                              "name": sj._name, "exposure": lambda v: isinstance(v, str) and v in policy.EXPOSURES,
                              "ids": lambda v: isinstance(v, list) and 0 < len(v) <= 100 and all(isinstance(x, str) and CID_RE.fullmatch(x) for x in v)}}
RECOVER = "docker_import.recover"
INTERNAL = {RECOVER: {}}   # 웹이 요청할 수 없는 작업

# 그대로 옮길 수 있는 HostConfig: (Compose 이름, 도커 이름)
SAME = (("cpu_shares", "CpuShares"), ("cpu_period", "CpuPeriod"), ("cpu_quota", "CpuQuota"), ("cpuset", "CpusetCpus"), ("mem_swappiness", "MemorySwappiness"), ("oom_score_adj", "OomScoreAdj"),
        ("oom_kill_disable", "OomKillDisable"), ("group_add", "GroupAdd"), ("dns", "Dns"), ("dns_opt", "DnsOptions"), ("dns_search", "DnsSearch"), ("extra_hosts", "ExtraHosts"), ("sysctls", "Sysctls"),
        ("storage_opt", "StorageOpt"), ("privileged", "Privileged"), ("read_only", "ReadonlyRootfs"), ("init", "Init"), ("cap_add", "CapAdd"), ("cap_drop", "CapDrop"), ("security_opt", "SecurityOpt"),
        ("device_cgroup_rules", "DeviceCgroupRules"))
# 따로 다루는 것과, 옮길 뜻이 없는 것
SEEN = {d for _c, d in SAME} | {"Binds", "Mounts", "VolumesFrom", "VolumeDriver", "PortBindings", "PublishAllPorts", "RestartPolicy", "NetworkMode", "Memory", "MemorySwap", "MemoryReservation", "NanoCpus",
                                "PidsLimit", "ShmSize", "Ulimits", "Tmpfs", "LogConfig", "Devices", "DeviceRequests", "PidMode", "IpcMode", "UTSMode", "UsernsMode", "Runtime", "AutoRemove",
                                "ContainerIDFile", "ConsoleSize", "Isolation", "MaskedPaths", "ReadonlyPaths"}
NORMAL = {"CgroupnsMode": ("private", "")}


# ---------------- 계획: 컨테이너 설정 → 묶음 설정 ----------------
def _key(name, used, fallback):
    k = re.sub(r"[^A-Za-z0-9_.-]", "-", name).lstrip("_.-")[:60] or fallback
    out, i = k, 1
    while out in used:
        i += 1
        out = f"{k}{i}"
    return out


def _secs(ns):
    return f"{ns // 10 ** 9}s" if ns % 10 ** 9 == 0 else f"{ns}ns"


def _double(x):
    """compose 가 $ 를 변수로 보지 않게"""
    if isinstance(x, dict):
        return {k: _double(v) for k, v in x.items()}
    return [_double(v) for v in x] if isinstance(x, list) else x.replace("$", "$$") if isinstance(x, str) else x


def _ports(c, address, drop):
    hc, live = c.get("HostConfig") or {}, (c.get("NetworkSettings") or {}).get("Ports") or {}
    out = []
    for k, bs in ((live if hc.get("PublishAllPorts") else None) or hc.get("PortBindings") or {}).items():
        target, _, proto = k.partition("/")
        for i, b in enumerate(bs or []):
            port, ip = str(b.get("HostPort") or ""), b.get("HostIp") or ""
            if not port.isdigit() or port == "0":   # 도커가 고른 포트: 지금 쓰는 번호로 고정한다
                now = live.get(k) or []
                port = str(now[i].get("HostPort")) if i < len(now) else ""
                drop("random_port", f"{port or '?'}:{target}")
                if not port.isdigit():
                    continue
            row = {"target": int(target), "published": port, "host_ip": ip if ip in policy.LOOPBACK else address, "protocol": proto or "tcp"}
            if row not in out:   # IPv4 와 IPv6 로 두 번 적힌 것
                out.append(row)
    return out


def _service(c, base, address, block, drop):
    """(Compose 설정, 볼륨 [(도커 볼륨 이름, 위치, 읽기 전용)])"""
    cfg, hc, img = c.get("Config") or {}, c.get("HostConfig") or {}, base.get("Config") or {}
    s = {"image": cfg.get("Image")}
    if cfg.get("Entrypoint") != img.get("Entrypoint"):
        if cfg.get("Entrypoint"):
            s["entrypoint"] = cfg["Entrypoint"]
        else:
            drop("setting", "Entrypoint")
    if cfg.get("Cmd") and ("entrypoint" in s or cfg["Cmd"] != img.get("Cmd")):   # entrypoint 를 바꾸면 이미지의 CMD 는 무시된다
        s["command"] = cfg["Cmd"]
    s["ports"] = _ports(c, address, drop)
    opened = {k for k in hc.get("PortBindings") or {}} | set(img.get("ExposedPorts") or {})
    s["expose"] = sorted(k.replace("/tcp", "") for k in cfg.get("ExposedPorts") or {} if k not in opened)
    s["environment"] = dict(str(e).partition("=")[::2] for e in cfg.get("Env") or [] if e not in (img.get("Env") or []))
    vols, tmpfs = [], [f"{k}:{v}" if v else k for k, v in (hc.get("Tmpfs") or {}).items()]
    subpath = {m.get("Target") for m in hc.get("Mounts") or [] if (m.get("VolumeOptions") or {}).get("Subpath")}
    for m in c.get("Mounts") or []:
        kind, to = m.get("Type"), m.get("Destination")
        if kind == "volume" and to in subpath:
            block("mount_option", to)
        elif kind == "volume":
            vols.append((m.get("Name"), to, not m.get("RW")))
        elif kind == "tmpfs":
            if to not in (hc.get("Tmpfs") or {}):
                tmpfs.append(to)
        elif kind == "bind" and m.get("Source") in CLOCK and not m.get("RW"):
            drop("clock", m["Source"])
        elif kind == "bind":
            block("docker_socket" if policy.DOCKER_SOCKETS.search(m.get("Source") or "") else "folder", f"{m.get('Source')} → {to}")
        else:
            block("mount_type", f"{kind}: {to}")
    s["tmpfs"] = tmpfs
    if hc.get("Memory"):
        s["mem_limit"] = _bytes(hc["Memory"])
        swap = hc.get("MemorySwap") or 0
        if swap not in (0, 2 * hc["Memory"]):
            s["memswap_limit"] = _bytes(swap) if swap > 0 else swap
    for key, field, usual in (("mem_reservation", "MemoryReservation", 0), ("shm_size", "ShmSize", 67108864)):
        if hc.get(field) and hc[field] != usual:
            s[key] = _bytes(hc[field])
    s["cpus"] = hc["NanoCpus"] / 1e9 if hc.get("NanoCpus") else None
    s["pids_limit"] = hc["PidsLimit"] if (hc.get("PidsLimit") or 0) > 0 else None
    rp = hc.get("RestartPolicy") or {}
    s["restart"] = f"on-failure:{rp['MaximumRetryCount']}" if rp.get("Name") == "on-failure" and rp.get("MaximumRetryCount") else rp.get("Name") or "no"
    for key, field in (("user", "User"), ("working_dir", "WorkingDir"), ("stop_signal", "StopSignal")):
        s[key] = cfg.get(field) if cfg.get(field) != img.get(field) else None
    s["hostname"] = cfg.get("Hostname") if cfg.get("Hostname") != c["Id"][:12] else None
    s["domainname"] = cfg.get("Domainname")
    s["tty"], s["stdin_open"] = cfg.get("Tty") or None, cfg.get("OpenStdin") or None
    s["stop_grace_period"] = f"{cfg['StopTimeout']}s" if cfg.get("StopTimeout") else None
    h = cfg.get("Healthcheck")
    if h and h != img.get("Healthcheck"):
        s["healthcheck"] = {"disable": True} if h.get("Test") == ["NONE"] else {
            **({"test": h["Test"]} if h.get("Test") else {}), **{k: _secs(h[f]) for k, f in (("interval", "Interval"), ("timeout", "Timeout"), ("start_period", "StartPeriod"), ("start_interval", "StartInterval")) if h.get(f)},
            **({"retries": h["Retries"]} if h.get("Retries") else {})}
    s["labels"] = {k: v for k, v in (cfg.get("Labels") or {}).items() if not k.startswith((LABEL, "dac.", "desktop.docker.")) and (img.get("Labels") or {}).get(k) != v}
    s["ulimits"] = {u["Name"]: {"soft": u.get("Soft"), "hard": u.get("Hard")} for u in hc.get("Ulimits") or []}
    log = hc.get("LogConfig") or {}
    if log.get("Config") or log.get("Type") not in (None, "", "json-file"):
        s["logging"] = {"driver": log.get("Type"), "options": log.get("Config") or {}}
    for key, field in SAME:
        s[key] = hc.get(field) or None
    # 아래는 정책이 거부하는 것이다. 빼지 않고 넣어서 이유를 보인다
    s["devices"] = [f"{d.get('PathOnHost')}:{d.get('PathInContainer')}" for d in hc.get("Devices") or []]
    if hc.get("DeviceRequests"):
        block("gpu", "")
    for key, field in (("pid", "PidMode"), ("ipc", "IpcMode"), ("uts", "UTSMode"), ("userns_mode", "UsernsMode")):
        v = hc.get(field) or ""
        s[key] = v if v == "host" or v.startswith("container:") else None
    s["runtime"] = hc.get("Runtime") if hc.get("Runtime") not in (None, "", "runc") else None
    if hc.get("AutoRemove"):   # 멈추면 지워져서 되돌릴 수 없다
        block("auto_remove", "")
    for k, v in sorted(hc.items()):
        if k not in SEEN and v and v not in NORMAL.get(k, ()):
            drop("links" if k == "Links" else "setting", ", ".join(sorted(x.split(":")[0].lstrip("/") for x in v)) if k == "Links" else k)
    if hc.get("MaskedPaths") == [] or hc.get("ReadonlyPaths") == []:
        drop("setting", "systempaths=unconfined")
    if cfg.get("NetworkDisabled"):
        drop("setting", "NetworkDisabled")
    return {k: v for k, v in s.items() if v not in (None, [], {}, "")}, vols


def _depends(label, names):
    out = {}
    for x in filter(None, (label or "").split(",")):
        svc, cond, again = (x.split(":") + ["", ""])[:3]
        if svc in names:
            out[svc] = {"condition": cond or "service_started", **({"restart": True} if again == "true" else {})}
    return out


def _pick(host, project, container):
    """(프로젝트 이름 또는 None, [docker ps 의 줄])"""
    rows = host.docker.containers()
    if container:
        rows_ = [c for c in rows if c["Id"].startswith(container)]
        if len(rows_) != 1:
            raise JobError("container_not_found", container)
        project = sj._project_of(rows_[0])   # 묶음의 하나만 옮기면 나머지와 끊기므로 묶음 전체를 옮긴다
        if not project:
            return None, rows_, rows
    mine = [c for c in rows if sj._project_of(c) == project and (c.get("Labels") or {}).get(LABEL + "oneoff") != "True"]
    if not mine:
        raise JobError("stack_not_found", project)
    return project, sorted(mine, key=lambda c: (c.get("Names") or [""])[0]), rows


def plan(host, project, container, name, exposure):
    """미리보기와 실행이 함께 쓰는 계획. raw 에는 비밀값이 있으므로 밖으로 내보내지 않는다."""
    docker = host.docker
    project, picked, rows = _pick(host, project, container)
    ids = {c["Id"] for c in picked}
    blocked, dropped, notes = [], [], set()
    meta = sj.load_meta(host, project) if project and sj._name(project) else None
    if meta and meta["status"] != "removed":
        blocked.append({"service": None, "code": "already", "detail": project})
    try:
        address = sj._bind_ip(host, exposure)
    except JobError as e:
        blocked.append({"service": None, "code": e.code, "detail": ""})
        address = "127.0.0.1"
    services, shown, volumes, nets, containers, images = {}, {}, {}, {}, [], {}
    wide = False   # 지금 이 서버 밖에서도 접속할 수 있는가
    networks = {n["Name"]: n for n in docker.networks()}
    all_names = {(c.get("Labels") or {}).get(LABEL + "service") for c in picked}
    for row in picked:
        c = docker.inspect(row["Id"])
        labels, full = (c.get("Config") or {}).get("Labels") or {}, c["Name"].lstrip("/")
        svc = labels.get(LABEL + "service") if project else None
        svc = svc or _key(full, services, "app")
        block = lambda code, detail, svc=svc: blocked.append({"service": svc, "code": code, "detail": detail})   # noqa: E731
        drop = lambda code, detail, svc=svc: dropped.append({"service": svc, "code": code, "detail": detail})   # noqa: E731
        named = not project or not re.fullmatch(rf"{re.escape(project)}[-_]{re.escape(svc)}[-_]\d+", full)   # compose 가 붙인 이름이 아니다
        if svc in services:
            block("replicas", "")
            continue
        if labels.get("com.docker.swarm.service.id"):
            block("swarm", "")
        try:
            base = docker.image(c["Image"])
        except DockerError as e:
            if e.status != 404:
                raise
            base = {}
            block("image_gone", (c.get("Config") or {}).get("Image") or "")
        s, vols = _service(c, base, address, block, drop)
        wide = wide or any(b.get("HostIp") not in policy.LOOPBACK for part in (c.get("HostConfig") or {}, c.get("NetworkSettings") or {}) for bs in (part.get("PortBindings") or part.get("Ports") or {}).values() for b in bs or [])
        ref = s.get("image") or ""
        if not ref or re.fullmatch(r"(sha256:)?[0-9a-f]{12,64}", ref):
            block("image_unnamed", ref)
        elif images.setdefault(ref, c["Image"]) != c["Image"]:
            block("image_mixed", ref)
        if base and not base.get("RepoDigests"):
            notes.add("local_image")
        # ---- 볼륨
        mounts = []
        for vol, to, ro in vols:
            if vol not in volumes:
                try:
                    v = docker.volume(vol)
                except DockerError as e:
                    if e.status != 404:
                        raise
                    v = {}
                if v.get("Driver") != "local" or v.get("Options"):
                    block("volume_driver", vol)
                key = (v.get("Labels") or {}).get(LABEL + "volume") or (vol[len(project) + 1:] if project and vol.startswith(project + "_") else to.rstrip("/").split("/")[-1] if ANON_RE.fullmatch(vol or "") else vol)
                volumes[vol] = _key(key, set(volumes.values()), "data")
            mounts.append({"type": "volume", "source": volumes[vol], "target": to, "read_only": ro})
        # ---- 네트워크. 묶음 밖의 네트워크에는 붙지 않고 같은 이름의 자기 네트워크를 만든다
        mode, mine = (c.get("HostConfig") or {}).get("NetworkMode") or "", {}
        ends = (c.get("NetworkSettings") or {}).get("Networks") or {}
        if mode in ("host", "none") or mode.startswith("container:"):
            s["network_mode"] = mode
        else:
            for n, end in ends.items():
                if n == "bridge":
                    continue
                net = networks.get(n) or {}
                if n not in nets:
                    if net.get("Driver") not in ("bridge", None):
                        block("network_driver", f"{n}: {net.get('Driver')}")
                    nets[n] = _key((net.get("Labels") or {}).get(LABEL + "network") or (n[len(project) + 1:] if project and n.startswith(project + "_") else n), set(nets.values()), "net")
                    if net.get("Options"):
                        dropped.append({"service": None, "code": "network_option", "detail": n})
                    left = sorted((o.get("Names") or ["?"])[0].lstrip("/") for o in rows if o["Id"] not in ids and n in ((o.get("NetworkSettings") or {}).get("Networks") or {}))
                    if left:
                        dropped.append({"service": None, "code": "network_shared", "detail": f"{n}: {', '.join(left)}"})
                if (end or {}).get("IPAMConfig") and any(end["IPAMConfig"].values()):
                    drop("static_ip", n)
                # 다른 컨테이너가 부르던 이름을 남긴다. 직접 붙인 컨테이너 이름도
                mine[nets[n]] = sorted({a for a in (end or {}).get("Aliases") or [] if a not in (svc, full, c["Id"][:12])} | ({full} if named and full != svc else set()))
            if set(mine) - {"default"} or any(mine.values()):
                s["networks"] = {k: {"aliases": a} if a else {} for k, a in mine.items()}
        s["depends_on"] = _depends(labels.get(LABEL + "depends_on"), all_names)
        if not s["depends_on"]:
            del s["depends_on"]
        if named:
            drop("name", f"{full} → {name}-{svc}-1")
        state = (c.get("State") or {}).get("Status")
        if state not in ON:
            notes.add("stopped")
        rp = (c.get("HostConfig") or {}).get("RestartPolicy") or {}
        containers.append({"id": c["Id"], "name": full, "service": svc, "running": state in ON, "volumes": len(vols), "restart": {"Name": rp.get("Name") or "no", "MaximumRetryCount": rp.get("MaximumRetryCount") or 0}})
        services[svc] = {**s, **({"volumes": mounts} if mounts else {})}
    used = {n for s in services.values() for n in s.get("networks") or {}}
    top = {"networks": {k: {"internal": True} if (networks.get(n) or {}).get("Internal") else {} for n, k in nets.items() if k in used or (networks.get(n) or {}).get("Internal")}, "volumes": {k: {} for k in volumes.values()}}
    top = {k: v for k, v in top.items() if v}
    # 정책 검사. 실행할 때 compose 로 펼친 결과로 다시 한다
    cfg = {"name": name, "services": services, **top, "networks": {"default": {}, **top.get("networks", {})}}
    done = {(b["service"], b["code"]) for b in blocked}
    blocked += [{"service": v["service"], "code": v["code"], "detail": str(v["detail"] or "")[:200]} for v in policy.check_compose(cfg, name, stacks_dir=host.path(sj.STACKS), exposure=exposure)["violations"] if (v["service"], v["code"]) not in done]
    for c in rows:
        busy = {m.get("Name") for m in c.get("Mounts") or []} & set(volumes)
        if busy and c["Id"] not in ids and c.get("State") in ON:
            blocked.append({"service": None, "code": "volume_busy", "detail": f"{(c.get('Names') or ['?'])[0].lstrip('/')}: {', '.join(sorted(busy))}"})
    write = lambda services: "\n".join(_yaml(_double({"services": services, **top}), "")) + "\n"   # noqa: E731
    for svc, s in services.items():
        s = dict(s)
        if "ports" in s:
            s["ports"] = [f"{p['host_ip']}:{p['published']}:{p['target']}" + ("" if p["protocol"] == "tcp" else f"/{p['protocol']}") if ":" not in p["host_ip"] else f"[{p['host_ip']}]:{p['published']}:{p['target']}/{p['protocol']}" for p in s["ports"]]
        if "volumes" in s:
            s["volumes"] = [f"{m['source']}:{m['target']}{':ro' if m['read_only'] else ''}" for m in s["volumes"]]
        shown[svc] = s
    return {"raw": write(shown), "text": write({k: _hidden(s) for k, s in shown.items()}), "containers": containers, "volumes": volumes, "blocked": blocked, "dropped": dropped, "notes": sorted(notes), "images": images,
            "ports": [p for s in services.values() for p in s.get("ports") or []], "project": project, "wide": wide}


def _hidden(s):
    """비밀로 보이는 값을 *** 로"""
    s = dict(s)
    hide = lambda k, v: MASK if v and (is_secret(k, v) or URL_RE.search(str(v))) else v   # noqa: E731
    for key in ("environment", "labels", "sysctls"):
        if key in s:
            s[key] = {k: hide(k, v) for k, v in s[key].items()}
    for key in ("command", "entrypoint"):
        if key in s:
            s[key] = hide_args(s[key])
    if (s.get("healthcheck") or {}).get("test"):
        s["healthcheck"] = {**s["healthcheck"], "test": hide_args(s["healthcheck"]["test"])}
    if (s.get("logging") or {}).get("options"):
        s["logging"] = {**s["logging"], "options": {k: hide(k, v) for k, v in s["logging"]["options"].items()}}
    return s


# ---------------- 되돌리기 기록 ----------------
def _record(host, name):
    return os.path.join(host.path(IMPORTS), name + ".json")


def pending(host):
    """끝내지 못한 가져오기의 이름들"""
    try:
        return sorted(n[:-5] for n in os.listdir(host.path(IMPORTS)) if n.endswith(".json") and sj._name(n[:-5]))
    except FileNotFoundError:
        return []


def _undo(host, p, rec):
    """새로 만든 것을 치우고 원래 것을 원래 재시작 정책으로 다시 켠다. 켜지 못한 것의 이름과 이유를 돌려준다."""
    name = rec["name"]
    p.step("import_undo")
    if os.path.exists(sj._state(host, name, "compose.json")):
        sj._compose(host, p, name, ["down", "--remove-orphans"], None, 300)
    for v in rec["volumes"]:
        with contextlib.suppress(DockerError):
            if (host.docker.volume(v).get("Labels") or {}).get("dac.import") == rec["token"]:   # 이번에 만든 것만 지운다
                host.docker.delete("volumes", v)
    shutil.rmtree(sj._stack_dir(host, name), ignore_errors=True)
    shutil.rmtree(sj._state(host, name), ignore_errors=True)
    bad = []
    for c in reversed(rec["containers"]):   # 멈춘 순서의 반대로
        try:
            host.docker.container_post(c["id"], "update", body={"RestartPolicy": c["restart"]})
            if c["running"]:
                p.log(f"$ docker start {c['name']}")
                host.docker.start(c["id"])
        except DockerError as e:
            if e.status != 304:
                bad.append(f"{c['name']}: {e.message}")
    os.unlink(_record(host, name))
    return bad


def recover(host, params, p):
    """도중에 서버가 꺼진 가져오기를 되돌린다. 이미 끝난 것이면 기록만 지운다."""
    bad, names = [], pending(host)
    for name in names:
        with open(_record(host, name), encoding="utf-8") as f:
            rec = json.load(f)
        meta = sj.load_meta(host, name)
        if meta and meta["status"] == "ready":
            os.unlink(_record(host, name))
        else:
            bad += _undo(host, p, rec)
    if bad:
        raise JobError("import_stuck", "\n".join(bad))
    return {"names": names}


# ---------------- 실행 ----------------
def _source(host, vol):
    """복사할 볼륨의 서버 폴더. 도커가 직접 만든 보통 볼륨만."""
    v = host.docker.volume(vol)
    path = host.path(v.get("Mountpoint") or "")
    if v.get("Driver") != "local" or v.get("Options") or os.path.basename(path) != "_data" or os.path.basename(os.path.dirname(path)) != vol or os.path.islink(path) or not os.path.isdir(path):
        raise JobError("import_blocked", f"volume_driver: {vol}")
    return path


def run(host, params, p):
    name, docker = params["name"], host.docker
    if (params["project"] is None) == (params["container"] is None):
        raise JobError("invalid_param", "project")
    p.step("check")
    if pending(host):
        recover(host, {}, p)
    if params["project"] == name or sj.load_meta(host, name) or os.path.lexists(sj._stack_dir(host, name)):
        raise JobError("stack_exists", name)
    pl = plan(host, params["project"], params["container"], name, params["exposure"])
    if pl["blocked"]:
        raise JobError("import_blocked", ", ".join(sorted({f"{b['service'] or '-'}: {b['code']}" for b in pl["blocked"]})))
    if sorted(x[:12] for x in params["ids"]) != sorted(c["id"][:12] for c in pl["containers"]):   # 미리보기와 다른 것을 옮기지 않는다
        raise JobError("import_changed")
    if len(pl["raw"]) > sj.MAX_COMPOSE:
        raise JobError("invalid_param", "text")
    new = {}
    for vol, key in pl["volumes"].items():
        if not KEY_RE.fullmatch(key):
            raise JobError("import_blocked", f"volume_driver: {vol}")
        new[vol] = f"{name}_{key}"
        try:
            docker.volume(new[vol])
        except DockerError as e:
            if e.status == 404:
                continue
            raise JobError("docker_error", e.message) from None
        raise JobError("data_left", new[vol])
    paths = {vol: _source(host, vol) for vol in new}
    if paths:
        fs = os.statvfs(next(iter(paths.values())))
        if fs.f_bavail * fs.f_frsize < sum(map(_size, paths.values())) + SPARE:
            raise JobError("disk_low")
    # 앱을 먼저, 데이터를 가진 것을 나중에 멈춘다
    rec = {"name": name, "token": secrets.token_hex(8), "volumes": list(new.values()), "containers": sorted(pl["containers"], key=lambda c: c["volumes"])}

    @contextlib.contextmanager
    def moved():
        """검사를 모두 통과한 뒤, 새 묶음을 켜기 직전"""
        os.makedirs(host.path(IMPORTS), mode=0o700, exist_ok=True)
        _write(_record(host, name), json.dumps(rec), 0o600)
        p.step("import_stop")
        for c in rec["containers"]:
            docker.container_post(c["id"], "update", body={"RestartPolicy": {"Name": "no"}})
            if c["running"]:
                p.log(f"$ docker stop {c['name']}")
                docker.container_post(c["id"], "stop")
        p.step("import_copy")
        for vol, to in new.items():
            docker.request("POST", "/volumes/create", body={"Name": to, "Driver": "local", "Labels": {"dac.managed": "true", "dac.import": rec["token"], sj.PROJECT: name, LABEL + "volume": pl["volumes"][vol]}})
            p.log(f"볼륨 복사: {vol} → {to}")
            rc, out = host.run(["/usr/bin/cp", "--archive", "--reflink=auto", paths[vol] + "/.", _source(host, to)], log=p.log, timeout=3300)
            if rc != 0:
                raise JobError("copy_failed", out.strip()[-500:])
        with sj._pinned(host, {ref: i for ref, i in pl["images"].items() if "@" not in ref}):   # 같은 이미지로 켠다. 그사이 받은 새 버전으로 바꾸지 않는다
            yield

    try:
        sj.compose(host, {"name": name, "text": pl["raw"], "exposure": params["exposure"], "create": True, "secrets": {}, "version": None, "backup": False}, p,
                   shown=pl["text"], ours={int(x["published"]) for x in pl["ports"]}, before=moved)
    except Exception as e:  # noqa: BLE001 - 무엇이 실패했든 되돌린다
        if not os.path.exists(_record(host, name)):   # 아직 아무것도 멈추지 않았다
            raise
        why = f"{getattr(e, 'code', type(e).__name__)}: {getattr(e, 'detail', None) or getattr(e, 'message', None) or ''}"
        p.log(f"실패: {why}")
        try:
            bad = _undo(host, p, rec)
        except Exception as e2:  # noqa: BLE001 - 기록이 남아 있어 예약 확인이 다시 시도한다
            bad = [str(e2)[:300]]
        raise JobError("import_stuck" if bad else "import_undone", "\n".join([why, *bad])) from None
    os.unlink(_record(host, name))
    sj.note(host, name, p.who, "import", "imported")
    return {"name": name, "project": pl["project"], "containers": [{"name": c["name"], "restart": c["restart"]["Name"]} for c in rec["containers"]], "volumes": list(new)}


JOBS = {"docker_import.run": run, RECOVER: recover}


# ---------------- 미리보기 (중개 서비스에서, 조회) ----------------
def preview(ctx, p):
    only(p, ["project", "container", "name", "exposure"])
    project, container = p.get("project"), p.get("container")
    if (project is None) == (container is None):
        raise ActionError("invalid_param", "project")
    project = text(p, "project", PROJECT_RE) if project is not None else None
    container = text(p, "container", CID_RE) if container is not None else None
    if not sj._name(p.get("name")):
        raise ActionError("invalid_param", "name")
    try:
        pl = plan(ctx.host, project, container, p["name"], choice(p, "exposure", policy.EXPOSURES))
    except JobError as e:
        raise ActionError(e.code, e.detail) from None
    if project == p["name"] or sj.load_meta(ctx.host, p["name"]):
        pl["blocked"].insert(0, {"service": None, "code": "stack_exists", "detail": p["name"]})
    return {"data": {"text": pl["text"], "blocked": pl["blocked"], "dropped": pl["dropped"], "notes": pl["notes"], "volumes": [{"name": v, "key": k} for v, k in pl["volumes"].items()],
                     "containers": [{"id": c["id"][:12], "name": c["name"], "running": c["running"]} for c in pl["containers"]],
                     "ports": [{"published": x["published"], "local": x["host_ip"] in policy.LOOPBACK} for x in pl["ports"]], "wide": pl["wide"]}, "commands": []}


ACTIONS = {"docker_import.preview": ("call", preview, ("project", "container"), True)}
