"""이미지 취약점 검사 (Grype). 준비와 검사는 root 실행기에서, 결과 조회는 중개 서비스에서 한다. 표준 라이브러리만 사용.

- 프로그램은 버전과 체크섬을 고정한다. 새 버전은 코드(TOOL)를 고쳐야만 쓸 수 있다.
- 이미지는 믿을 수 없는 내용이다. 검사기는 전용 계정(dac-scan)으로, 네트워크·도커 소켓 없이 파일만 받아 실행한다.
- 취약점 자료는 약 4GB 이고 자주 바뀐다. 며칠 지났을 때만 새로 받는다.

  /var/lib/dac-scan/grype-<버전>   프로그램 (root 소유)
  /var/lib/dac-scan/db             취약점 자료 (dac-scan 소유. 검사할 때는 읽기 전용)
  /var/lib/dac-scan/work           검사할 이미지 파일. 끝나면 지운다
  /var/lib/dac-broker/scans        결과 (root 전용)
"""
import calendar
import contextlib
import json
import os
import pwd
import shutil
import tarfile
import time

from .dockerapi import DockerError
from .engine_jobs import _write
from .jobs import JobError
from .params import IMAGE_ID_RE, ActionError, only, text

VERSION = "0.124.0"
TOOL = {"x86_64": ("amd64", "eac3d7bfde660dcf286c32da3e470e1dd957fe5fe31bf4b32967587b35fb28fe"),
        "aarch64": ("arm64", "aa47fcf12b17facbb55c7d620ce2eb819e2bc4a2fd3f1b5a67c416532cb5f145")}
URL = "https://github.com/anchore/grype/releases/download/v{v}/grype_{v}_linux_{arch}.tar.gz"
MAX_TOOL = 100 * 2 ** 20
USER = "dac-scan"
HOME = "/var/lib/dac-scan"
RESULTS = "/var/lib/dac-broker/scans"
TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "grype.tmpl")

GB = 2 ** 30
DB_NEED = 8 * GB        # 자료 4GB + 바꾸는 동안 함께 있는 이전 자료나 압축 파일 + 여유
DB_FRESH = 3 * 86400    # 이보다 새 자료면 다시 받지 않는다 (Grype 는 5일이 지난 자료를 거부한다)
SCAN_SECONDS = 600
MAX_ROWS = 50000
KEEP_ITEMS = 200
LEVELS = ("critical", "high", "medium", "low")

SANDBOX = ["User=" + USER, "Group=" + USER, "NoNewPrivileges=yes", "CapabilityBoundingSet=", "ProtectSystem=strict", "ProtectHome=yes", "PrivateTmp=yes", "PrivateDevices=yes",
           "ProtectKernelTunables=yes", "ProtectKernelModules=yes", "ProtectControlGroups=yes", "RestrictNamespaces=yes", "RestrictSUIDSGID=yes", "LockPersonality=yes",
           "MemoryMax=1536M", "TasksMax=256", "UMask=0077", "InaccessiblePaths=-/run/docker.sock -/run/dac -/run/containerd -/var/lib/dac"]
OFFLINE = ["PrivateNetwork=yes", "RestrictAddressFamilies=AF_UNIX", f"RuntimeMaxSec={SCAN_SECONDS}"]
ONLINE = ["RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX", f"ReadWritePaths={HOME}/db", "RuntimeMaxSec=1500"]
ENV = {"GRYPE_DB_CACHE_DIR": HOME + "/db", "GRYPE_CHECK_FOR_APP_UPDATE": "false", "GRYPE_DB_AUTO_UPDATE": "false", "HOME": "/nonexistent"}


def command(args, props):
    """검사기를 가둬서 실행하는 명령. args 는 코드에 적힌 것과 root 가 만든 파일 이름뿐이다."""
    return ["/usr/bin/systemd-run", "--quiet", "--pipe", "--wait", "--collect", *(x for p in (*SANDBOX, *props) for x in ("-p", p)),
            *(f"--setenv={k}={v}" for k, v in ENV.items()), f"{HOME}/grype-{VERSION}", "--quiet", *args]


# ---------------- 준비 ----------------
def _own(path, uid_of=None, group_of=None, mode=0o755):
    os.chmod(path, mode)
    if os.geteuid() == 0:
        os.chown(path, pwd.getpwnam(uid_of).pw_uid if uid_of else 0, pwd.getpwnam(group_of).pw_gid if group_of else 0)


def _folders(host):
    """매번 주인과 권한을 바로잡는다."""
    if os.geteuid() == 0:
        try:
            pwd.getpwnam(USER)
        except KeyError:
            raise JobError("vuln_account_missing") from None
    for d, args in ((HOME, {}), (HOME + "/db", {"uid_of": USER, "group_of": USER, "mode": 0o700}), (HOME + "/work", {"group_of": USER, "mode": 0o750}), (RESULTS, {"mode": 0o700})):
        os.makedirs(host.path(d), exist_ok=True)
        _own(host.path(d), **args)


def _tool(host, p):
    path = host.path(f"{HOME}/grype-{VERSION}")
    if os.path.exists(path):
        return
    p.step("vuln_tool")
    try:
        arch, sha = TOOL[os.uname().machine]
    except KeyError:
        raise JobError("vuln_arch") from None
    url, packed, new = URL.format(v=VERSION, arch=arch), host.path(HOME + "/work/tool.tar.gz"), path + ".new"
    p.log(f"$ curl -LO {url}")
    try:
        host.fetch(url, packed, sha, MAX_TOOL)
        with tarfile.open(packed) as t:   # 이름이 grype 인 보통 파일 하나만 꺼낸다
            m = t.getmember("grype")
            if not m.isreg():
                raise ValueError("grype")
            with t.extractfile(m) as src, open(new, "wb") as dst:
                shutil.copyfileobj(src, dst)
        _own(new)
        os.replace(new, path)
    except (OSError, ValueError, KeyError, tarfile.TarError) as e:
        raise JobError("vuln_tool_failed", str(e)[:500]) from None
    finally:
        for f in (packed, new):
            with contextlib.suppress(FileNotFoundError):
                os.unlink(f)
    for n in os.listdir(host.path(HOME)):   # 이전 버전
        if n.startswith("grype-") and n != f"grype-{VERSION}":
            os.unlink(host.path(f"{HOME}/{n}"))


def _db_built(host):
    """쓸 수 있는 자료를 만든 시각. 없거나 망가졌으면 None."""
    rc, out = host.run(command(["db", "status", "-o", "json"], OFFLINE), timeout=SCAN_SECONDS + 30)
    try:
        d = json.loads(out[out.index("{"):])
        return calendar.timegm(time.strptime(d["built"], "%Y-%m-%dT%H:%M:%SZ")) if rc == 0 and d["valid"] is True else None
    except (ValueError, KeyError, TypeError):
        return None


def _database(host, p):
    p.step("vuln_db")
    built = _db_built(host)
    if built is None or time.time() - built > DB_FRESH:
        if host.free_bytes() >= DB_NEED:
            p.log("$ grype db update")
            rc, out = host.run(command(["db", "update"], ONLINE), log=p.log, timeout=1530)
            built = _db_built(host)
            if built is None:
                raise JobError("vuln_db_failed", out.strip()[-1000:] or f"exit {rc}")
        elif built is None:
            raise JobError("vuln_disk_low")
        else:
            p.log("디스크 여유가 적어 취약점 자료를 새로 받지 않음")
    size = sum(os.path.getsize(os.path.join(r, f)) for r, _d, fs in os.walk(host.path(HOME + "/db")) for f in fs)
    _write(host.path(RESULTS + "/db.json"), json.dumps({"built": built, "bytes": size}), 0o600)
    return built


# ---------------- 검사 ----------------
def summarize(lines):
    """[ID, 심각도, 프로그램, 버전, 상태, [고친 버전], 주소] 한 줄씩 → 같은 ID 는 하나로 센다"""
    seen = {}
    for ln in lines:
        vid, level, pkg, version, state, fixes, url = json.loads(ln)
        level = str(level).lower()
        if level not in LEVELS:   # negligible, unknown
            continue
        v = seen.setdefault(str(vid)[:60], {"id": str(vid)[:60], "level": level, "packages": [], "fix": False, "url": url if isinstance(url, str) and url.startswith("https://") and len(url) < 300 else None})
        if LEVELS.index(level) < LEVELS.index(v["level"]):
            v["level"] = level
        row = {"name": str(pkg)[:100], "version": str(version)[:60], "fixed": ", ".join(map(str, fixes or []))[:100] if state == "fixed" else None}
        v["fix"] = v["fix"] or state == "fixed"
        if row not in v["packages"] and len(v["packages"]) < 10:
            v["packages"].append(row)
    items = sorted(seen.values(), key=lambda v: (not v["fix"], LEVELS.index(v["level"]), v["id"]))   # 고칠 수 있는 것부터
    return {"counts": {x: sum(v["level"] == x for v in items) for x in LEVELS}, "fixable": {x: sum(v["level"] == x and v["fix"] for v in items) for x in LEVELS},
            "items": items[:KEEP_ITEMS], "hidden": max(0, len(items) - KEEP_ITEMS)}


def _scan_one(host, p, image):
    size = host.docker.image(image).get("Size") or 0
    if host.free_bytes() < 3 * size + GB:   # 내보낸 파일 + 검사기가 푸는 자리
        raise JobError("disk_low")
    tar = f"{HOME}/work/image.tar"
    rows = []

    def take(line):
        if line.startswith("["):
            rows.append(line)
        if len(rows) > MAX_ROWS:
            raise JobError("vuln_scan_failed", "too many rows")
    try:
        with open(host.path(tar), "wb") as f:
            _own(host.path(tar), group_of=USER, mode=0o640)
            host.docker.save(image, f, 3 * size + GB)
        rc, out = host.run(command([f"docker-archive:{tar}", "-o", "template", "-t", HOME + "/work/grype.tmpl"], OFFLINE), log=take, timeout=SCAN_SECONDS + 30)
        if rc != 0:
            raise JobError("vuln_scan_failed", out.strip()[-1000:] or f"exit {rc}")
        try:
            return summarize(rows)
        except (ValueError, TypeError):
            raise JobError("vuln_scan_failed", "output") from None
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(host.path(tar))


def _in_use(docker):
    """{이미지 ID: (이름들, 컨테이너 이름들)}"""
    out = {}
    for c in docker.containers():
        if IMAGE_ID_RE.fullmatch(c.get("ImageID") or ""):
            names, users = out.setdefault(c["ImageID"], (set(), set()))
            names.add(c.get("Image") or "?")
            users.add((c.get("Names") or ["?"])[0].lstrip("/"))
    return out


def scan(host, params, p):
    images = [params["image"]] if params["image"] else sorted(_in_use(host.docker))
    if not images:
        raise JobError("vuln_no_images")
    _folders(host)
    _tool(host, p)
    built = _database(host, p)
    tmpl = host.path(HOME + "/work/grype.tmpl")
    shutil.copyfile(TEMPLATE, tmpl)
    _own(tmpl, group_of=USER, mode=0o640)
    p.step("vuln_scan")
    failed = []
    for n, image in enumerate(images):
        p.percent(100 * n // len(images))
        p.log(f"$ grype {image[:19]}")
        try:
            res = _scan_one(host, p, image)
            p.log(json.dumps(res["counts"]))
        except (JobError, DockerError) as e:   # 하나가 실패해도 나머지를 계속한다
            code = e.code if isinstance(e, JobError) else "image_not_found" if e.status == 404 else "docker_error"
            detail = e.detail if isinstance(e, JobError) else e.message[:500]
            p.log(f"{code}: {detail or ''}")
            failed.append((code, detail))
            res = {"error": code}
        _write(_result_path(host, image), json.dumps({"image": image, "scanned": time.time(), "db_built": built, **res}), 0o600)
    _forget(host, {*images, *(i["Id"] for i in host.docker.images())})
    if len(failed) == len(images):
        raise JobError(*failed[0])
    p.percent(100)
    return {"scanned": len(images) - len(failed), "failed": len(failed)}


def _result_path(host, image):
    return host.path(f"{RESULTS}/{image.split(':')[1]}.json")


def _forget(host, keep):
    """지운 이미지의 결과는 지운다."""
    for n in os.listdir(host.path(RESULTS)):
        i = "sha256:" + n[:-len(".json")]
        if IMAGE_ID_RE.fullmatch(i) and i not in keep:
            os.unlink(host.path(f"{RESULTS}/{n}"))


def clear(host, params, p):
    """프로그램과 자료(약 4GB)를 지운다. 검사 결과는 남긴다."""
    p.step("vuln_clear")
    shutil.rmtree(host.path(HOME), ignore_errors=True)
    with contextlib.suppress(FileNotFoundError):
        os.unlink(host.path(RESULTS + "/db.json"))
    return {}


SPEC = {"docker_security.scan_images": {"image": lambda v: v is None or isinstance(v, str) and IMAGE_ID_RE.fullmatch(v) is not None},
        "docker_security.clear": {}}
JOBS = {"docker_security.scan_images": scan, "docker_security.clear": clear}


# ---------------- 조회 (중개 서비스에서) ----------------
def _load(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return None


def images(ctx, p):
    """쓰고 있는 이미지와 마지막 검사 결과(개수만)"""
    only(p, [])
    rows = []
    for i, (names, users) in _in_use(ctx.docker).items():
        r = _load(_result_path(ctx.host, i))
        rows.append({"id": i, "names": sorted(names), "used_by": sorted(users), "result": r and {k: v for k, v in r.items() if k not in ("items", "hidden", "image")}})
    rows.sort(key=lambda r: r["names"])
    return {"data": {"images": rows, "db": _load(ctx.host.path(RESULTS + "/db.json")), "free_bytes": ctx.host.free_bytes(), "need_bytes": DB_NEED}, "commands": []}


def result(ctx, p):
    only(p, ["image"])
    r = _load(_result_path(ctx.host, text(p, "image", IMAGE_ID_RE)))
    if not r or "items" not in r:
        raise ActionError("scan_not_found")
    return {"data": r, "commands": []}


ACTIONS = {"docker_security.images": ("call", images, (), True), "docker_security.result": ("call", result, ("image",), True)}
