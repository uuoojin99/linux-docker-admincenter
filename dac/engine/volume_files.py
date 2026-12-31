"""DAC 묶음의 볼륨에 든 파일 보기·올리기·받기 (root 실행기). 표준 라이브러리만 사용.

볼륨의 주인은 컨테이너이고 컨테이너가 켜져 있을 수 있다. 검사한 뒤에 폴더를 링크로 바꿔치기해도 볼륨 밖을 건드리지 않게,
볼륨 폴더에서 한 칸씩 O_NOFOLLOW 로 열고 그 자리에서만 읽고 쓴다. 전체 경로로는 아무것도 열지 않는다.
"""
import contextlib
import gzip
import os
import re
import secrets
import stat
import struct
import tarfile
import time
import zipfile
import zlib

from . import engine_jobs, security, stack_backup as sb, stack_jobs as sj, transfer
from .dockerapi import DockerError
from .jobs import JobError
from .params import ActionError, only

MB = 1024 ** 2
FILE_MAX, TOTAL_MAX, COUNT_MAX, LIST_MAX = 20 * MB, 100 * MB, 1000, 500
DB_RE = re.compile(r"(^|/)(postgres|mysql|mariadb|mongo|redis|valkey|elasticsearch|opensearch|influxdb|clickhouse|cassandra|couchdb|postgis|timescaledb)[^/]*$")
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
WAIT = 25


# ---------------- 값 검사 ----------------
def split(v, empty=False):
    """볼륨 안의 위치 → 이름들. 밖을 가리키거나 이상한 이름이면 None."""
    if not isinstance(v, str) or len(v) > 1024:
        return None
    if v == "":
        return [] if empty else None
    parts = v.split("/")
    for x in parts:
        try:
            raw = x.encode()
        except UnicodeEncodeError:
            return None
        if x in ("", ".", "..") or "\\" in x or len(raw) > 200 or any(ord(c) < 32 or ord(c) == 127 for c in x):
            return None
    return parts if len(parts) <= 20 else None


def _folder(v):
    return split(v, True) is not None


def _file(v):
    return split(v) is not None


def _key(v):
    return isinstance(v, str) and sb.KEY_RE.fullmatch(v) is not None


_AT = {"name": sj._name, "volume": _key}
SPEC = {
    "docker_volume.files": {**_AT, "path": _folder},
    "docker_volume.fetch": {**_AT, "path": _file},
    "docker_volume.upload": {**_AT, "path": _folder, "id": lambda v: isinstance(v, str) and transfer.ID_RE.fullmatch(v) is not None, "replace": lambda v: isinstance(v, bool)},
}


# ---------------- 볼륨 안을 다니는 도구 ----------------
def _open_dir(fd, name):
    try:
        return os.open(name, DIR_FLAGS, dir_fd=fd)
    except FileNotFoundError:
        raise JobError("file_not_found", name) from None
    except OSError:   # 링크거나 폴더가 아님
        raise JobError("file_unsafe", name) from None


def _place(host, name, key):
    sj._active(host, name)
    path = sb.volume_dir(host, name, key)
    if not path:
        raise JobError("volume_not_found", key)
    return path


@contextlib.contextmanager
def _at(root, parts, make=None):
    """parts 자리의 폴더를 연다. make: 없으면 만들고 이 목록에 적는다."""
    fd = os.open(root, DIR_FLAGS)
    try:
        for i, x in enumerate(parts):
            if make is not None:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(x, 0o755, dir_fd=fd)
                    make.append(parts[:i + 1])
                    new = _open_dir(fd, x)
                    try:
                        own = os.fstat(fd)
                        os.fchown(new, own.st_uid, own.st_gid)
                        os.fchmod(new, 0o755)
                    finally:
                        os.close(new)
            nxt = _open_dir(fd, x)
            os.close(fd)
            fd = nxt
        yield fd
    finally:
        os.close(fd)


def _lstat(fd, name):
    try:
        return os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None


def _space(fd, need):
    fs = os.fstatvfs(fd)
    if fs.f_bavail * fs.f_frsize < need + sb.SPARE:
        raise JobError("files_disk_low")


def databases(host, name, key):
    """이 볼륨을 쓰고 있는 켜진 데이터베이스의 이름. 데이터 파일이 섞이면 망가진다."""
    out = []
    for c in host.docker.containers():
        if c.get("State") in ("running", "paused", "restarting") and f"{name}_{key}" in {m.get("Name") for m in c.get("Mounts") or []}:
            labels = c.get("Labels") or {}
            image = labels.get("com.docker.compose.image.name") or c.get("Image") or ""
            cfg = ((sj.load_cfg(host, name) or {}).get("services") or {}).get(labels.get("com.docker.compose.service")) or {}
            refs = [re.sub(r":[^:/]*$", "", str(x).split("@")[0]) for x in (image, cfg.get("image") or "")]
            if labels.get("dac.tier") == "db" or any(map(DB_RE.search, refs)) or {p.get("PrivatePort") for p in c.get("Ports") or []} & security.DB_PORTS:
                out.append((c.get("Names") or ["?"])[0].lstrip("/"))
    return sorted(out)


# ---------------- 보기와 받기 ----------------
def files(host, params, p):
    with _at(_place(host, params["name"], params["volume"]), split(params["path"], True)) as fd:
        seen = []
        with os.scandir(fd) as it:
            for e in it:
                seen.append((not e.is_dir(follow_symlinks=False), e.name))
                if len(seen) >= 200_000:
                    break
        seen.sort()
        rows = []
        for _f, n in seen[:LIST_MAX]:
            st = _lstat(fd, n)
            if not st:
                continue
            kind = "dir" if stat.S_ISDIR(st.st_mode) else "file" if stat.S_ISREG(st.st_mode) else "link" if stat.S_ISLNK(st.st_mode) else "other"
            show = os.fsencode(n).decode("utf-8", "replace")
            rows.append({"name": show, "kind": kind if split(n) else "other", "size": st.st_size if kind == "file" else None, "time": int(st.st_mtime)})
    return {"rows": rows, "total": len(seen)}


def fetch(host, params, p):
    """받을 파일을 임시 자리로 복사한다."""
    parts = split(params["path"])
    with _at(_place(host, params["name"], params["volume"]), parts[:-1]) as fd:
        try:
            src = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=fd)
        except FileNotFoundError:
            raise JobError("file_not_found", parts[-1]) from None
        except OSError:
            raise JobError("file_unsafe", parts[-1]) from None
        with os.fdopen(src, "rb") as f:
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode):
                raise JobError("file_unsafe", parts[-1])
            data = f.read(FILE_MAX + 1) if st.st_size <= FILE_MAX else None   # 읽는 사이에 커질 수 있다
    if data is None or len(data) > FILE_MAX:
        raise JobError("file_too_big", parts[-1])
    try:
        tid = transfer.create(host, {"kind": "download", "file": parts[-1], "size": len(data)})
    except ActionError as e:
        raise JobError(e.code, e.detail) from None
    engine_jobs._write(transfer.path(host, tid, "0"), "", 0o600)
    with open(transfer.path(host, tid, "0"), "wb") as f:
        f.write(data)
    return {"id": tid, "file": parts[-1], "size": len(data)}


# ---------------- 올리기 ----------------
class _Limited:
    """압축을 푼 양이 한도를 넘으면 멈춘다."""

    def __init__(self, f, limit):
        self.f, self.left = f, limit

    def read(self, n=-1):
        data = self.f.read(min(n if n >= 0 else self.left + 1, self.left + 1))
        self.left -= len(data)
        if self.left < 0:
            raise JobError("files_too_big")
        return data


def _entry(path, mode):
    """압축 파일 속 이름과 권한. 폴더는 끝의 / 를 떼고 준다."""
    parts = split(path.rstrip("/"))
    if parts is None:
        raise JobError("file_bad_path", path[:200].encode("utf-8", "replace").decode())
    if mode & 0o6000:
        raise JobError("file_unsafe", path[:200])
    return parts


def _zip_name(i):
    if i.flag_bits & 0x800:
        return i.filename
    try:
        raw = i.filename.encode("cp437")
    except UnicodeEncodeError:
        return i.filename
    for enc in ("utf-8", "cp949"):   # 윈도우에서 만든 한글 이름
        with contextlib.suppress(UnicodeDecodeError):
            return raw.decode(enc)
    return i.filename


def _zip_ok(f):
    """목록이 지나치게 크면 읽기 전에 거부한다 (목록은 통째로 메모리에 올라온다)."""
    f.seek(0, os.SEEK_END)
    size = f.tell()
    f.seek(max(0, size - 65557))
    tail = f.read()
    at = tail.rfind(b"PK\5\6")
    if at < 0 or len(tail) - at < 22:
        raise JobError("archive_unreadable")
    count, cd = struct.unpack("<HL", tail[at + 10:at + 16])
    if count > COUNT_MAX * 2 or cd > 2 * MB:
        raise JobError("files_too_many")
    f.seek(0)


def _unpack(path):
    """압축 파일 → (이름들, 내용을 읽을 것, 크기). 폴더는 내용이 None."""
    with open(path, "rb") as f:
        head = f.read(4)
        f.seek(0)
        if head[:2] == b"PK":
            _zip_ok(f)
            with zipfile.ZipFile(f) as z:
                for i in z.infolist():
                    mode, name = i.external_attr >> 16, _zip_name(i)
                    if name.startswith("__MACOSX/"):
                        continue
                    kind = stat.S_IFMT(mode)
                    if kind and not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
                        raise JobError("file_unsafe", name[:200])
                    parts = _entry(name, mode)
                    if name.endswith("/"):
                        yield parts, None, 0
                    else:
                        with z.open(i) as src:
                            yield parts, src, i.file_size
        elif head[:2] == b"\x1f\x8b":
            with gzip.GzipFile(fileobj=f) as g, tarfile.open(fileobj=_Limited(g, TOTAL_MAX + 8 * MB), mode="r|") as tar:
                for m in tar:
                    name = m.name[2:] if m.name.startswith("./") else m.name
                    if name in ("", "."):
                        continue
                    if not (m.isdir() or m.isreg()) or m.issparse():
                        raise JobError("file_unsafe", name[:200])
                    parts = _entry(name, m.mode)
                    yield parts, None if m.isdir() else tar.extractfile(m), m.size
                    tar.members = []   # 지나간 것은 기억하지 않는다
        else:
            raise JobError("archive_unreadable")


def _copy(src, dst, limit):
    n = 0
    while True:
        data = src.read(MB)
        if not data:
            return n
        n += len(data)
        if n > limit:
            raise JobError("file_too_big" if limit == FILE_MAX else "files_too_big")
        dst.write(data)


def _loaded(host, params):
    """다 받은 올리기 요청. 시작할 때 말한 것과 같은 자리여야 한다."""
    try:
        meta = transfer.load(host, params["id"], "upload")
    except ActionError as e:
        raise JobError(e.code) from None
    if any(meta[k] != params[k] for k in ("name", "volume", "path")):
        raise JobError("invalid_param", "id")
    for n, f in enumerate(meta["files"]):
        try:
            size = os.path.getsize(transfer.path(host, params["id"], str(n)))
        except FileNotFoundError:
            size = 0 if f["size"] else -1
            if size < 0:
                engine_jobs._write(transfer.path(host, params["id"], str(n)), "", 0o600)
                size = 0
        if size != f["size"]:
            raise JobError("transfer_incomplete", f["path"])
    return meta


def upload(host, params, p):
    meta = _loaded(host, params)
    root, base = _place(host, params["name"], params["volume"]), split(params["path"], True)
    busy = databases(host, params["name"], params["volume"])
    if busy:
        raise JobError("volume_db_running", ", ".join(busy))
    src = lambda n: transfer.path(host, params["id"], str(n))   # noqa: E731
    p.step("check")
    temps, made, total = [], [], 0

    def items():
        if meta["unpack"]:
            yield from _unpack(src(0))
            return
        for n, f in enumerate(meta["files"]):
            with open(src(n), "rb") as h:
                yield split(f["path"]), h, f["size"]

    keep = False
    try:
        with _at(root, []) as fd:
            _space(fd, TOTAL_MAX if meta["unpack"] else sum(f["size"] for f in meta["files"]))
        p.step("copy_files")
        count, names = 0, set()
        for parts, body, _size in items():
            count += 1
            if count > COUNT_MAX:
                raise JobError("files_too_many")
            if body is None:
                with _at(root, base + parts, made):
                    continue
            if tuple(parts) in names:
                raise JobError("file_bad_path", "/".join(parts))
            names.add(tuple(parts))
            with _at(root, base + parts[:-1], made) as fd:
                own, tmp = os.fstat(fd), f".dac-{secrets.token_hex(8)}"
                out = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=fd)
                temps.append((parts, tmp))
                with os.fdopen(out, "wb") as dst:
                    total += _copy(body, dst, FILE_MAX)
                    if total > TOTAL_MAX:
                        raise JobError("files_too_big")
                    os.fchown(dst.fileno(), own.st_uid, own.st_gid)
                    os.fchmod(dst.fileno(), 0o644)
            p.percent(min(99, count * 100 // max(count + 1, len(meta["files"]))))
        same = []
        for parts, _tmp in temps:
            with _at(root, base + parts[:-1]) as fd:
                st = _lstat(fd, parts[-1])
                if st and stat.S_ISDIR(st.st_mode):
                    raise JobError("file_is_dir", "/".join(parts))
                if st and not stat.S_ISREG(st.st_mode):
                    raise JobError("file_unsafe", "/".join(parts))
                if st:
                    same.append("/".join(parts))
        if same and not params["replace"]:
            keep = True   # 덮어쓸지 묻고 같은 파일로 다시 부른다
            raise JobError("file_exists", "\n".join(same[:20]) + (f"\n… +{len(same) - 20}" if len(same) > 20 else ""))
        while temps:
            parts, tmp = temps[-1]
            with _at(root, base + parts[:-1]) as fd:
                st = _lstat(fd, parts[-1])
                if st and stat.S_ISREG(st.st_mode):   # 실행 권한 등은 그대로 둔다
                    new = os.open(tmp, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
                    try:
                        os.fchmod(new, st.st_mode & 0o777)
                    finally:
                        os.close(new)
                os.replace(tmp, parts[-1], src_dir_fd=fd, dst_dir_fd=fd)
            temps.pop()
            made.clear()
        p.log(f"{params['name']}_{params['volume']}: {len(names)}")
        return {"name": params["name"], "files": len(names), "bytes": total}
    except (zipfile.BadZipFile, tarfile.TarError, zlib.error, EOFError, RuntimeError, NotImplementedError, gzip.BadGzipFile, struct.error) as e:   # RuntimeError: 암호가 걸린 zip
        raise JobError("archive_unreadable", type(e).__name__) from None
    except OSError as e:
        raise JobError("file_failed", os.strerror(e.errno) if e.errno else None) from None
    finally:
        for parts, tmp in temps:
            with contextlib.suppress(OSError, JobError), _at(root, base + parts[:-1]) as fd:
                os.unlink(tmp, dir_fd=fd)
        for parts in sorted(made, key=len, reverse=True):   # 비었을 때만 지워진다
            with contextlib.suppress(OSError, JobError), _at(root, parts[:-1]) as fd:
                os.rmdir(parts[-1], dir_fd=fd)
        if not keep:
            transfer.drop(host, params["id"])


JOBS = {"docker_volume.files": files, "docker_volume.fetch": fetch, "docker_volume.upload": upload}


# ---------------- 중개 서비스 ----------------
def _ask(kind):
    """실행기에 맡기고 결과를 기다려 바로 돌려준다. 몇 초 안에 끝나는 것만."""
    def fn(ctx, p):
        try:
            engine_jobs.validate(kind, p, SPEC)
            jid, end = ctx.jobs.submit(kind, p, ctx.actor), time.monotonic() + WAIT
            while True:
                j = ctx.jobs.get(jid)
                if j["state"] not in ("queued", "running"):
                    break
                if time.monotonic() > end:
                    raise JobError("job_busy")
                time.sleep(0.05)
            ctx.jobs.forget(jid)
        except JobError as e:
            raise ActionError(e.code, e.detail) from None
        if j["state"] != "success":
            raise ActionError(j["code"], j["detail"])
        return {"data": j["result"], "commands": []}
    return fn


def folders(ctx, p):
    """묶음의 볼륨과, 어느 서비스의 어디에 연결되는지"""
    only(p, ["name"])
    if not sj._name(p.get("name")):
        raise ActionError("invalid_param", "name")
    try:
        sj._active(ctx.host, p["name"])
        cfg = sj.load_cfg(ctx.host, p["name"]) or {}
        out = []
        for key in cfg.get("volumes") or {}:
            used = [{"service": n, "target": m.get("target"), "readonly": bool(m.get("read_only"))} for n, s in cfg["services"].items() for m in s.get("volumes") or [] if m.get("type") == "volume" and m.get("source") == key]
            try:
                ctx.docker.volume(f"{p['name']}_{key}")
            except DockerError as e:
                if e.status != 404:
                    raise
                continue
            out.append({"key": key, "used": used, "databases": databases(ctx.host, p["name"], key)})
    except JobError as e:
        raise ActionError(e.code, e.detail) from None
    return {"data": out, "commands": []}


def begin(ctx, p):
    """올릴 파일들의 이름과 크기를 받고 임시 자리를 만든다."""
    only(p, ["name", "volume", "path", "files", "unpack"])
    fs, unpack = p.get("files"), p.get("unpack")
    if not sj._name(p.get("name")) or not _key(p.get("volume")) or not isinstance(unpack, bool) or not isinstance(fs, list) or not fs:
        raise ActionError("invalid_param", "files")
    if not _folder(p.get("path")):
        raise ActionError("file_bad_path")
    if len(fs) > (1 if unpack else COUNT_MAX):
        raise ActionError("files_too_many")
    for f in fs:
        if not isinstance(f, dict) or set(f) != {"path", "size"} or not isinstance(f["size"], int) or isinstance(f["size"], bool) or f["size"] < 0:
            raise ActionError("invalid_param", "files")
        if not _file(f["path"]):
            raise ActionError("file_bad_path", str(f["path"])[:200])
        if f["size"] > (TOTAL_MAX if unpack else FILE_MAX):
            raise ActionError("file_too_big", f["path"])
    if len({f["path"] for f in fs}) != len(fs):
        raise ActionError("invalid_param", "files")
    total = sum(f["size"] for f in fs)
    if total > TOTAL_MAX:
        raise ActionError("files_too_big")
    try:
        sj._active(ctx.host, p["name"])
        busy = databases(ctx.host, p["name"], p["volume"])
    except JobError as e:
        raise ActionError(e.code, e.detail) from None
    if busy:
        raise ActionError("volume_db_running", ", ".join(busy))
    if ctx.host.free_bytes() < total + sb.SPARE:
        raise ActionError("files_disk_low")
    return {"data": {"id": transfer.create(ctx.host, {"kind": "upload", **{k: p[k] for k in ("name", "volume", "path", "unpack", "files")}})}, "commands": []}


ACTIONS = {
    "docker_volume.folders": ("call", folders, (), True),
    "docker_volume.files": ("call", _ask("docker_volume.files"), (), True),
    "docker_volume.fetch": ("call", _ask("docker_volume.fetch"), ("name", "volume", "path"), False),
    "docker_volume.begin": ("call", begin, ("name", "volume", "path"), False),
}
