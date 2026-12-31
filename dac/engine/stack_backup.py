"""묶음 백업·복원 (root 실행기). 표준 라이브러리만 사용.

  /var/lib/dac-broker/backups/<이름>/<id>/   root 전용
      info.json          시각, 이유, 쓰던 이미지의 ID, 파일마다 sha256
      meta.json, compose.json, files.tar.gz (서비스 파일과 비밀번호), vol-<이름>.tar.gz (저장 데이터)

데이터가 바뀌는 중에 복사하면 깨질 수 있어 잠시 멈추고 복사한다. 고치기와 복원은 항상 지금 상태를 먼저 백업하고,
실패하면 그 백업으로 되돌린다.
"""
import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import time

from . import stack_jobs as sj, transfer
from .dockerapi import DockerError
from .engine_jobs import _need_space, _write
from .jobs import JobError
from .params import ActionError, only

BACKUPS = "/var/lib/dac-broker/backups"
ID_RE = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{4}")
KEY_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")
KEEP_AUTO = 5   # 자동 백업은 서비스마다 최근 것만. 직접 만든 백업은 지우지 않는다
SPARE = 1024 ** 3
TAR = ["/usr/bin/tar", "--gzip", "--numeric-owner", "--xattrs", "--acls"]


def _id(v):
    return isinstance(v, str) and ID_RE.fullmatch(v) is not None


SPEC = {
    "docker_backup.create": {"name": sj._name},
    "docker_backup.restore": {"name": sj._name, "id": _id, "confirm": lambda v: isinstance(v, str)},
    "docker_backup.remove": {"name": sj._name, "id": _id},
}


def _dir(host, name, *more):
    return os.path.join(host.path(BACKUPS), name, *more)


def volume_dir(host, name, key):
    """묶음의 볼륨 하나의 호스트 폴더. 없으면 None. DAC 가 만든 보통 볼륨이 아니면 거부한다."""
    if key not in ((sj.load_cfg(host, name) or {}).get("volumes") or {}):
        return None
    if not KEY_RE.fullmatch(key):
        raise JobError("backup_failed", "volume name")
    try:
        v = host.docker.volume(f"{name}_{key}")
    except DockerError as e:
        if e.status == 404:
            return None
        raise JobError("docker_error", e.message) from None
    path = host.path(v.get("Mountpoint") or "")
    if v.get("Driver") != "local" or v.get("Options") or (v.get("Labels") or {}).get("dac.managed") != "true" \
            or os.path.basename(path) != "_data" or os.path.islink(path) or not os.path.isdir(path):
        raise JobError("data_left", f"{name}_{key}")
    return path


def _volumes(host, name):
    """{볼륨 키: 호스트 폴더}. DAC 가 만든 보통 볼륨만."""
    all_ = {key: volume_dir(host, name, key) for key in (sj.load_cfg(host, name) or {}).get("volumes") or {}}
    return {k: v for k, v in all_.items() if v}


def _others(host, name, keys):
    """이 서비스가 아닌 컨테이너가 데이터를 쓰고 있으면 복사하거나 바꾸지 않는다."""
    vols = {f"{name}_{k}" for k in keys}
    for c in host.docker.containers():
        if c.get("State") in ("running", "paused", "restarting") and sj._project_of(c) != name \
                and vols & {m.get("Name") for m in c.get("Mounts") or []}:
            raise JobError("volume_busy", (c.get("Names") or [""])[0].lstrip("/"))


def _size(path):
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(root, f)).st_blocks * 512
    return total


def _tar(host, p, args, code):
    rc, out = host.run([*TAR, *args], log=p.log, timeout=3600)
    if rc != 0:
        raise JobError(code, out.strip()[-500:])


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _running(host, name):
    return any(sj._project_of(c) == name and c.get("State") in ("running", "restarting", "paused") for c in host.docker.containers())


def snapshot(host, p, name, reason):
    """멈춘 상태로 복사하고 백업 ID 를 돌려준다. 다시 시작하는 것은 부른 쪽이 한다."""
    vols = _volumes(host, name)
    _others(host, name, vols)
    base = _dir(host, name)
    os.makedirs(base, mode=0o700, exist_ok=True)
    for d in (host.path(BACKUPS), base):
        os.chmod(d, 0o700)
    fs = os.statvfs(base)
    if fs.f_bavail * fs.f_frsize < sum(map(_size, [*vols.values(), sj._stack_dir(host, name)])) + SPARE:
        raise JobError("disk_low")
    if _running(host, name):
        p.step("down")
        sj._compose(host, p, name, ["stop"], "down_failed", 300)
    p.step("backup")
    bid = time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)
    tmp = _dir(host, name, ".partial")
    shutil.rmtree(tmp, ignore_errors=True)
    os.mkdir(tmp, 0o700)
    try:
        _tar(host, p, ["--create", "--file", os.path.join(tmp, "files.tar.gz"), "--directory", sj._stack_dir(host, name), "."], "backup_failed")
        for key, path in vols.items():
            _tar(host, p, ["--create", "--file", os.path.join(tmp, f"vol-{key}.tar.gz"), "--directory", path, "."], "backup_failed")
        for f in ("meta.json", "compose.json"):
            shutil.copyfile(sj._state(host, name, f), os.path.join(tmp, f))
        meta = sj.load_meta(host, name)
        sums = {f: _sha(os.path.join(tmp, f)) for f in sorted(os.listdir(tmp))}
        size = sum(os.path.getsize(os.path.join(tmp, f)) for f in sums)
        for f in sums:
            os.chmod(os.path.join(tmp, f), 0o600)
        _write(os.path.join(tmp, "info.json"), json.dumps({"id": bid, "name": name, "created": time.time(), "reason": reason, "template": meta["template"],
                                                           "bytes": size, "volumes": sorted(vols), "sums": sums, "images": sj.images_wanted(host, name)}), 0o600)
        os.rename(tmp, _dir(host, name, bid))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    auto = [b for b in backups(host, name) if b["reason"] not in ("manual", "scheduled")]   # 예약 백업은 정한 개수만큼 schedule.py 가 남긴다
    for b in auto[KEEP_AUTO:]:
        shutil.rmtree(_dir(host, name, b["id"]))
    return bid


def backups(host, name):
    """최근 것부터"""
    out = []
    try:
        ids = os.listdir(_dir(host, name))
    except FileNotFoundError:
        return out
    for i in sorted(filter(ID_RE.fullmatch, ids), reverse=True):
        with contextlib.suppress(OSError, ValueError):
            with open(_dir(host, name, i, "info.json"), encoding="utf-8") as f:
                out.append(json.load(f))
    return sorted(out, key=lambda b: b["created"], reverse=True)


def _verified(host, name, bid):
    """백업이 처음 만든 그대로인지 확인한다."""
    info = next((b for b in backups(host, name) if b["id"] == bid), None)
    if not info:
        raise JobError("backup_not_found")
    need = {"meta.json", "compose.json", "files.tar.gz", *(f"vol-{k}.tar.gz" for k in info["volumes"])}
    try:
        ok = need == set(info["sums"]) and all(KEY_RE.fullmatch(k) for k in info["volumes"]) and all(_sha(_dir(host, name, bid, f)) == s for f, s in info["sums"].items())
    except OSError:
        ok = False
    if not ok:
        raise JobError("backup_broken")
    return info


def _put_back(host, p, name, info):
    """백업한 파일·설정·저장 데이터로 바꾸고 시작한다."""
    src = _dir(host, name, info["id"])
    p.step("restore")
    if sj.load_cfg(host, name):
        sj._compose(host, p, name, ["down", "--remove-orphans"], "down_failed", 300)
    new = os.path.join(host.path(sj.STACKS), ".new-" + name)
    shutil.rmtree(new, ignore_errors=True)
    os.mkdir(new, 0o755)
    try:
        _tar(host, p, ["--extract", "--preserve-permissions", "--file", os.path.join(src, "files.tar.gz"), "--directory", new], "restore_failed")
        shutil.rmtree(sj._stack_dir(host, name), ignore_errors=True)
        os.rename(new, sj._stack_dir(host, name))
    finally:
        shutil.rmtree(new, ignore_errors=True)
    with open(os.path.join(src, "meta.json"), encoding="utf-8") as f:
        meta = json.load(f)
    with open(os.path.join(src, "compose.json"), encoding="utf-8") as f:
        cfg = json.load(f)
    sj._save_meta(host, meta, status="creating")
    cfg = sj.readdress(host, meta, cfg)
    sj.save(host, name, cfg, meta["exposure"])   # 백업한 뒤에 정책이 엄격해졌을 수 있으므로 다시 검사한다
    images = info.get("images") or {}   # 데이터를 쓰던 그 이미지. 그사이 지웠으면 같은 태그의 지금 것을 쓴다
    sj._retag(host, images)
    now = sj.image_ids(host, images)
    sj._compose(host, p, name, ["pull", "--ignore-buildable", "--policy", "missing"], "pull_failed")
    if any("build" in x and now.get(sj.ref_of(name, n, x), 0) != images.get(sj.ref_of(name, n, x)) for n, x in cfg["services"].items()):
        p.step("build")
        sj._compose(host, p, name, ["build"], "build_failed")
    sj._compose(host, p, name, ["create", "--no-build"], "up_failed", 600)   # 볼륨을 만든다. 아직 시작하지 않는다
    vols = _volumes(host, name)
    _others(host, name, vols)
    p.step("restore")
    for key in info["volumes"]:
        if key not in vols:
            raise JobError("restore_failed", key)
        for e in os.scandir(vols[key]):
            shutil.rmtree(e.path) if e.is_dir(follow_symlinks=False) else os.unlink(e.path)
        _tar(host, p, ["--extract", "--preserve-permissions", "--file", os.path.join(src, f"vol-{key}.tar.gz"), "--directory", vols[key]], "restore_failed")
    p.step("up")
    sj._up(host, p, name)
    sj._save_meta(host, meta, status="ready")


@contextlib.contextmanager
def undoable(host, p, name, reason, code):
    """지금 상태를 백업하고 실행한다. 실패하면 백업으로 되돌린 뒤 code 로 알린다."""
    before = sj.load_meta(host, name)
    try:
        bid = snapshot(host, p, name, reason)
    except BaseException:
        if before["status"] == "ready":
            _again(host, p, name)
        raise
    try:
        yield bid
    except Exception as e:  # noqa: BLE001 - 무엇이 실패했든 되돌린다
        why = f"{getattr(e, 'code', type(e).__name__)}: {getattr(e, 'detail', None) or ''}"
        p.log(f"실패: {why}")
        sj._log_services(host, p, name)
        if before["status"] != "ready":
            sj._save_meta(host, sj.load_meta(host, name) or before, status="failed")
            raise
        p.step("undo_update")
        try:
            _put_back(host, p, name, _verified(host, name, bid))
        except Exception as e2:  # noqa: BLE001
            sj._save_meta(host, before, status="ready")   # 백업은 남아 있다. 문제 해결과 백업 화면에서 다시 시도할 수 있다
            raise JobError("undo_failed", f"{why}\n{getattr(e2, 'code', type(e2).__name__)}: {getattr(e2, 'detail', None) or ''}") from None
        raise JobError(code, why) from None


def _again(host, p, name):
    """멈추기만 하고 실패했으면 다시 켠다."""
    with contextlib.suppress(JobError):
        sj.up_same(host, p, name)


def take(host, p, name, reason, was):
    """백업하고 ID 를 돌려준다. 실패하면 멈춘 서비스를 다시 켠다. 성공하면 부른 쪽이 켠다."""
    try:
        return snapshot(host, p, name, reason)
    except BaseException:
        if was:
            _again(host, p, name)
        raise


# ---------------- 작업 ----------------
def create(host, params, p):
    name = params["name"]
    meta = sj._active(host, name)
    if meta["status"] != "ready":
        raise JobError("stack_not_ready")
    was = _running(host, name)
    bid = take(host, p, name, "manual", was)
    if was:
        p.step("up")
        sj.up_same(host, p, name)
    return {"name": name, "id": bid}


def restore(host, params, p):
    name = params["name"]
    if params["confirm"] != name:
        raise JobError("invalid_param", "confirm")
    p.step("verify")
    info = _verified(host, name, params["id"])
    if info["name"] != name:
        raise JobError("backup_broken")
    cur = sj.load_meta(host, name)
    if cur and cur["status"] == "creating":
        raise JobError("stack_not_ready")
    if not cur or cur["status"] != "ready":   # 지운 서비스: 그 사이 다른 것이 이름이나 포트를 쓰고 있으면 거부한다
        if not cur and os.path.lexists(sj._stack_dir(host, name)) or any(sj._project_of(c) == name for c in host.docker.containers()):
            raise JobError("stack_exists", name)
        if not cur:
            sj._check_volumes(host, name, info["volumes"], False)
        with open(_dir(host, name, info["id"], "compose.json"), encoding="utf-8") as f:
            cfg = json.load(f)
        want = {int(x["published"]) for s in cfg["services"].values() for x in s.get("ports") or [] if str(x.get("published") or "").isdigit()}
        busy = want & sj.busy_ports(host, host.docker.containers())
        if busy:
            raise JobError("port_in_use", str(min(busy)))
    _need_space(host)
    if cur and sj.load_cfg(host, name):
        with undoable(host, p, name, "before_restore", "restore_undone"):
            _put_back(host, p, name, info)
    else:
        try:
            _put_back(host, p, name, info)
        except BaseException:
            meta = sj.load_meta(host, name)
            if meta:
                sj._save_meta(host, meta, status="failed")
            raise
    return {"name": name}


def remove(host, params, p):
    d = _dir(host, params["name"], params["id"])
    if not os.path.isdir(d):
        raise JobError("backup_not_found")
    p.step("remove_backup")
    shutil.rmtree(d)
    with contextlib.suppress(OSError):   # 비었을 때만 지워진다
        os.rmdir(_dir(host, params["name"]))
    return {"name": params["name"]}


JOBS = {"docker_backup.create": create, "docker_backup.restore": restore, "docker_backup.remove": remove}


# ---------------- 조회 ----------------
def backup_list(ctx, p):
    only(p, [])
    try:
        names = sorted(n for n in os.listdir(ctx.host.path(BACKUPS)) if sj._name(n))
    except FileNotFoundError:
        names = []
    rows = [{k: b[k] for k in ("id", "name", "created", "reason", "template", "bytes")} for n in names for b in backups(ctx.host, n)]
    return {"data": rows, "commands": []}


def backup_fetch(ctx, p):
    """백업 하나를 받을 준비. 비밀번호가 들어 있다. 웹이 관리자 비밀번호를 다시 묻고, 여기서도 기록한다."""
    only(p, ["name", "id"])
    if not sj._name(p.get("name")) or not _id(p.get("id")):
        raise ActionError("invalid_param", "id")
    name, bid = p["name"], p["id"]
    info = next((b for b in backups(ctx.host, name) if b["id"] == bid and b["name"] == name), None)
    if not info:
        raise ActionError("backup_not_found")
    names = ["info.json", *sorted(info["sums"])]
    if not all(re.fullmatch(r"(meta|compose)\.json|files\.tar\.gz|vol-[A-Za-z0-9][A-Za-z0-9_.-]{0,99}\.tar\.gz", n) for n in names[1:]):
        raise ActionError("backup_broken")
    try:
        files = [{"name": n, "size": os.stat(_dir(ctx.host, name, bid, n), follow_symlinks=False).st_size} for n in names]
    except OSError:
        raise ActionError("backup_broken") from None
    folder = f"{name}-{bid}"
    size = transfer.bundle(files, folder, info["created"])
    tid = transfer.create(ctx.host, {"kind": "download", "file": f"dac-{folder}.tar", "size": size, "bundle": {"base": f"{BACKUPS}/{name}/{bid}", "folder": folder, "at": info["created"], "files": files}})
    return {"data": {"id": tid, "file": f"dac-{folder}.tar", "size": size}, "commands": []}


ACTIONS = {"docker_backup.list": ("call", backup_list, (), True), "docker_backup.fetch": ("call", backup_fetch, ("name", "id"), False)}
