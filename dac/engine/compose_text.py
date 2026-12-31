"""Compose 글과 설정에서 비밀값을 가리고 다시 채운다. 이미 있는 컨테이너를 Compose 글로 보여 준다. 표준 라이브러리만 사용.

비밀값은 root 만 읽는 compose.json 에만 있다. compose.yaml, 화면, 이전 설정의 글에는 *** 로 적는다.
저장할 때 *** 는 같은 자리의 이전 값으로 채운다. 채울 값이 없으면 거부한다.
"""
import json
import re

from .jobs import JobError

MASK = "***"
NAME_RE = re.compile(r"PASS|SECRET|TOKEN|KEY|CREDENTIAL|PRIVATE", re.I)
URL_RE = re.compile(r"://[^/\s:@]*:[^@\s]+@")
ARG_RE = re.compile(r"(?i)^(-{0,2}[\w.-]*(?:pass|secret|token|key|credential)[\w.-]*[=:]).+", re.S)
VALUE = r"""("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^,}\]]*)"""


def is_secret(name, value):
    if name.upper().endswith("_FILE") and str(value or "").startswith("/"):   # 값이 아니라 파일 위치
        return False
    return bool(NAME_RE.search(name) or URL_RE.search(str(value or "")))


def fill(cfg, old=None, given=None):
    """*** 를 새로 받은 값이나 이전 설정의 같은 자리 값으로 채운다. (설정, 가린 환경변수 이름들)"""
    hidden = set()

    def walk(x, o, path):
        if isinstance(x, dict):
            return {k: walk(v, o.get(k) if isinstance(o, dict) else None, (*path, str(k))) for k, v in x.items()}
        if isinstance(x, list):
            return [walk(v, o[i] if isinstance(o, list) and i < len(o) else None, (*path, str(i))) for i, v in enumerate(x)]
        if not isinstance(x, str) or MASK not in x:
            return x
        if len(path) == 4 and path[0] == "services" and path[2] == "environment":
            hidden.add(path[3])
            new = ((given or {}).get(path[1]) or {}).get(path[3])
            if new is not None and x == MASK:
                return new.replace("$", "$$")   # compose 가 다시 읽을 때 변수로 보지 않게
        if isinstance(o, str) and re.fullmatch(".*".join(map(re.escape, x.split(MASK))), o, re.S):
            return o
        raise JobError("secret_missing", f"{path[1] if len(path) > 1 else '-'}: {path[-1]}")
    return walk(cfg, old, ()), hidden


def secrets_of(cfg, hidden=()):
    """{환경변수 이름: 값들}"""
    out = {}
    for s in ((cfg or {}).get("services") or {}).values():
        env = s.get("environment") if isinstance(s, dict) else None
        for k, v in (env.items() if isinstance(env, dict) else ()):
            if v not in (None, "") and (k in hidden or is_secret(k, v)):
                out.setdefault(k, set()).add(str(v))
    return out


def _mask_key(lines, key):
    """`이름: 값`, `- 이름=값`, `{이름: 값}` 의 값을 바꾼다. (줄들, 찾았는가)"""
    k = re.escape(key)
    as_map = re.compile(rf"""^(\s*)(["']?){k}\2(\s*:)(?:\s+(.*))?$""")
    as_list = re.compile(rf"""^(\s*-\s+)(["']?){k}=(.*)$""")
    flow = re.compile(rf"""([{{\[,]\s*)(?:(["']?){k}\2(\s*:\s+){VALUE}|(["']?){k}=((?:(?!\5)[^,\]])*|(?:(?!\5).)*)\5(?=\s*[,\]]))""")
    out, found, i = [], False, 0
    while i < len(lines):
        ln = lines[i]
        i += 1
        m = as_map.match(ln)
        n = m or as_list.match(ln)
        if not n:
            new = flow.sub(lambda f: f'{f[1]}{f[2]}{key}{f[2]}{f[3]}"{MASK}"' if f[3] else f'{f[1]}"{key}={MASK}"', ln)
            found |= new != ln
            out.append(new)
            continue
        found = True
        note = re.search(r"""\s+#[^"']*$""", ln)
        out.append((f'{m[1]}{m[2]}{key}{m[2]}{m[3]} "{MASK}"' if m else f'{n[1]}"{key}={MASK}"') + (note[0] if note else ""))
        depth = len(n[1]) if m else len(n[1]) - len(n[1].lstrip())
        while i < len(lines) and lines[i].strip() and len(lines[i]) - len(lines[i].lstrip()) > depth:   # 여러 줄로 쓴 값
            i += 1
    return out, found


def mask(text, cfg, hidden=()):
    """글의 비밀값을 *** 로 바꾼다. 다른 줄에 같은 값을 적은 것도 바꾼다."""
    lines = text.split("\n")
    rest = []
    for key, values in secrets_of(cfg, hidden).items():
        lines, found = _mask_key(lines, key)
        # "postgres" 처럼 흔한 낱말은 이미지 이름까지 바꾸게 되므로 이름으로 찾았으면 둔다
        rest += [v for v in values if v != MASK and (not found or len(v) >= 6 and not re.fullmatch(r"[a-z]+|[0-9.]+", v))]
    out = "\n".join(lines)
    for v in sorted({w for v in rest for w in (v, v.replace("$$", "$"))}, key=len, reverse=True):
        out = out.replace(v, MASK)
    return out


def redact(message, text):
    """오류 원문에 비밀값이 섞이지 않게 한다."""
    for m in re.finditer(r"""([\w.-]+)["']?\s*[:=]\s*(\S.*)""", text):
        if is_secret(m[1], m[2]):
            v = m[2].strip().strip("\"'")
            if len(v) >= 3:
                message = message.replace(v, MASK)
    return re.sub(r"(invalid interpolation format for [\w.-]+).*", r"\1", message, flags=re.S)   # 값의 일부만 잘라 보여 준다


# ---------------- 이미 있는 컨테이너 → Compose 글 (보기 전용) ----------------
FLAG_RE = re.compile(r"(?i)^-{1,2}[\w.-]*(?:pass|secret|token|credential|api-?key)[\w.-]*$")
INLINE_RE = re.compile(r"""(?i)((?:^|\s)-{1,2}[\w.-]*(?:pass|secret|token|credential|api-?key)[\w.-]*[= ]\s*)("[^"]*"|'[^']*'|[^\s"']+)""")


def hide_args(args):
    """명령의 비밀값을 가린다: --password=값, --requirepass 값, sh -c 안에 적은 것"""
    out = []
    for i, a in enumerate(args):
        a = str(a)
        if i and FLAG_RE.fullmatch(str(args[i - 1])) or URL_RE.search(a):
            out.append(MASK)
        elif re.search(r"\s", a):
            out.append(INLINE_RE.sub(rf"\1{MASK}", a))
        else:
            out.append(ARG_RE.sub(rf"\1{MASK}", a))
    return out


def _q(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return f"{v:g}" if isinstance(v, float) else str(v)
    v = str(v)
    plain = re.fullmatch(r"[A-Za-z_/][\w./@:-]*|\d+[kmg]", v) and not v.endswith(":") and not re.fullmatch(r"(?i)yes|no|on|off|true|false|null|y|n", v)
    return v if plain else json.dumps(v, ensure_ascii=False)


def _yaml(x, pad):
    out = []
    for k, v in x.items():
        if isinstance(v, dict) and v:
            out += [f"{pad}{_q(k)}:", *_yaml(v, pad + "  ")]
        elif isinstance(v, list):
            out += [f"{pad}{_q(k)}:", *(f"{pad}  - {_q(i)}" for i in v)]
        else:
            out.append(f"{pad}{_q(k)}:" + ("" if v in (None, {}) else f" {_q(v)}"))
    return out


def _bytes(n):
    return next((f"{n // u}{s}" for u, s in ((2 ** 30, "g"), (2 ** 20, "m"), (2 ** 10, "k")) if n % u == 0), str(n))


def from_inspect(c, image=None):
    """docker inspect 결과를 Compose 글로 바꾼다. 이미지의 기본값과 같은 것은 뺀다. 비밀로 보이는 값은 가린다."""
    cfg, hc, base = c.get("Config") or {}, c.get("HostConfig") or {}, (image or {}).get("Config") or {}
    name = (c.get("Name") or "app").lstrip("/")
    hide = lambda k, v: MASK if v and is_secret(k, v) else v   # noqa: E731
    env = dict(str(e).partition("=")[::2] for e in cfg.get("Env") or [] if e not in (base.get("Env") or []))
    labels = {k: hide(k, v) for k, v in (cfg.get("Labels") or {}).items() if not k.startswith(("com.docker.compose.", "dac.", "desktop.docker.")) and (base.get("Labels") or {}).get(k) != v}
    s = {"image": cfg.get("Image"), "container_name": name}
    for key, field in (("entrypoint", "Entrypoint"), ("command", "Cmd")):
        v = cfg.get(field)
        if v and v != base.get(field):
            s[key] = hide_args([v] if isinstance(v, str) else v)
    s["ports"] = [f"{b.get('HostIp') + ':' if b.get('HostIp') else ''}{b.get('HostPort')}:{k.replace('/tcp', '')}" for k, bs in (hc.get("PortBindings") or {}).items() for b in bs or []]
    s["environment"] = {k: hide(k, v) for k, v in env.items()}
    s["volumes"] = [f"{m.get('Name') or m.get('Source')}:{m.get('Destination')}{'' if m.get('RW') else ':ro'}" for m in c.get("Mounts") or [] if m.get("Type") in ("volume", "bind")]
    mode = hc.get("NetworkMode") or ""
    nets = [n for n in (c.get("NetworkSettings") or {}).get("Networks") or {} if n not in ("bridge", "host", "none")]
    if mode in ("host", "none") or mode.startswith("container:"):
        s["network_mode"] = mode
    s["networks"] = nets
    s["mem_limit"] = _bytes(hc["Memory"]) if hc.get("Memory") else None
    s["cpus"] = hc["NanoCpus"] / 1e9 if hc.get("NanoCpus") else None
    rp = hc.get("RestartPolicy") or {}
    s["restart"] = f"on-failure:{rp['MaximumRetryCount']}" if rp.get("Name") == "on-failure" and rp.get("MaximumRetryCount") else rp.get("Name") or "no"
    s["user"] = cfg.get("User") if cfg.get("User") != base.get("User") else None
    s["working_dir"] = cfg.get("WorkingDir") if cfg.get("WorkingDir") != base.get("WorkingDir") else None
    s["labels"] = labels
    for key, field in (("privileged", "Privileged"), ("read_only", "ReadonlyRootfs"), ("init", "Init"), ("cap_add", "CapAdd"), ("cap_drop", "CapDrop"), ("security_opt", "SecurityOpt"), ("extra_hosts", "ExtraHosts"), ("dns", "Dns")):
        s[key] = hc.get(field) or None
    s["devices"] = [f"{d.get('PathOnHost')}:{d.get('PathInContainer')}" for d in hc.get("Devices") or []]
    for key, field in (("pid", "PidMode"), ("ipc", "IpcMode"), ("userns_mode", "UsernsMode")):
        s[key] = hc.get(field) if hc.get(field) == "host" or str(hc.get(field)).startswith("container:") else None
    s = {k: v for k, v in s.items() if v not in (None, [], {}, "")}
    vols = sorted({m["Name"] for m in c.get("Mounts") or [] if m.get("Type") == "volume" and m.get("Name")})
    top = {"services": {re.sub(r"[^a-zA-Z0-9._-]", "-", name): s}, **({"networks": {n: {"external": True} for n in nets}} if nets else {}), **({"volumes": {v: {"external": True} for v in vols}} if vols else {})}
    return "\n".join(_yaml(top, "")) + "\n"
