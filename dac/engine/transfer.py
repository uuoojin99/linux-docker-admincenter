"""웹과 주고받는 파일의 임시 자리. 표준 라이브러리만 사용.

  /var/lib/dac-broker/transfer/<id>/   root 전용
      meta.json     무엇을 어디에 올리는지, 또는 무엇을 받는지
      0, 1, 2 …     파일 내용. 백업을 받을 때는 없다 (백업 폴더에서 바로 읽는다)

중개 서비스는 여기에만 쓰고 읽는다. 볼륨에 넣고 꺼내는 것은 root 실행기(volume_files.py)가 한다.
한 요청에 담는 양이 정해져 있어(웹 1MiB, 중개 서비스 4MiB) 조각으로 나눠 받는다.
"""
import base64
import binascii
import json
import os
import re
import secrets
import shutil
import tarfile
import time

from .params import ActionError, integer, only, text

DIR = "/var/lib/dac-broker/transfer"
ID_RE = re.compile(r"[0-9a-f]{32}")
TTL = 3600
OPEN = 4                    # 동시에 열어 둘 수 있는 수
CHUNK = 1024 * 1024         # 받을 때 한 번에 보내는 양


def path(host, tid, *more):
    if not isinstance(tid, str) or not ID_RE.fullmatch(tid):
        raise ActionError("invalid_param", "id")
    return os.path.join(host.path(DIR), tid, *more)


def purge(host, now=None):
    """오래된 것을 지운다. 남은 수를 돌려준다."""
    base, now, left = host.path(DIR), time.time() if now is None else now, 0
    try:
        names = os.listdir(base)
    except FileNotFoundError:
        return 0
    for n in names:
        p = os.path.join(base, n)
        try:
            old = now - os.lstat(p).st_mtime > TTL
        except OSError:
            continue
        if old:
            shutil.rmtree(p, ignore_errors=True)
        else:
            left += 1
    return left


def create(host, meta):
    if purge(host) >= OPEN:
        raise ActionError("transfer_busy")
    tid = secrets.token_hex(16)
    os.makedirs(host.path(DIR), mode=0o700, exist_ok=True)
    os.mkdir(path(host, tid), 0o700)
    fd = os.open(path(host, tid, "meta.json"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({**meta, "created": time.time()}, f)
    return tid


def load(host, tid, kind):
    try:
        with open(path(host, tid, "meta.json"), encoding="utf-8") as f:
            meta = json.load(f)
    except FileNotFoundError:
        raise ActionError("transfer_not_found") from None
    if meta.get("kind") != kind:
        raise ActionError("transfer_not_found")
    return meta


def drop(host, tid):
    shutil.rmtree(path(host, tid), ignore_errors=True)


def part(ctx, p):
    """올리는 파일의 한 조각. 차례대로만 받는다."""
    only(p, ["id", "file", "offset", "data"])
    meta = load(ctx.host, p.get("id"), "upload")
    n = integer(p, "file", 0, len(meta["files"]) - 1, 0)
    size = meta["files"][n]["size"]
    offset = integer(p, "offset", 0, size, 0)
    try:
        data = base64.b64decode(p.get("data") if isinstance(p.get("data"), str) else "?", validate=True)
    except (binascii.Error, ValueError):
        raise ActionError("invalid_param", "data") from None
    if offset + len(data) > size:
        raise ActionError("invalid_param", "size")
    fd = os.open(path(ctx.host, p["id"], str(n)), os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "ab") as f:
        if f.tell() != offset:
            raise ActionError("invalid_param", "offset")
        f.write(data)
    return {"data": {"offset": offset + len(data)}, "commands": []}


def read(ctx, p):
    """받는 파일의 한 조각. 끝까지 주면 지운다."""
    only(p, ["id", "offset"])
    text(p, "id", ID_RE)
    meta = load(ctx.host, p["id"], "download")
    offset = integer(p, "offset", 0, meta["size"], 0)
    data = _bytes(ctx.host, p["id"], meta, offset)
    if len(data) != min(CHUNK, meta["size"] - offset):
        raise ActionError("transfer_changed")
    if offset + len(data) >= meta["size"]:
        drop(ctx.host, p["id"])
    return {"data": {"data": base64.b64encode(data).decode(), "size": meta["size"], "file": meta["file"]}, "commands": []}


def cancel(ctx, p):
    """그만둔 것을 바로 치워 다음 사람이 기다리지 않게 한다."""
    only(p, ["id"])
    drop(ctx.host, text(p, "id", ID_RE))
    return {"data": {}, "commands": []}


# ---------------- 여러 파일을 묶어서 주기. 디스크에 새로 만들지 않고 요청한 자리만 그때그때 읽는다 ----------------
def _header(f, folder, at):
    info = tarfile.TarInfo(f"{folder}/{f['name']}")
    info.size, info.mtime, info.mode = f["size"], int(at), 0o600
    return info.tobuf(tarfile.GNU_FORMAT)


def bundle(files, folder, at):
    """files: [{name, size}]. 압축하지 않은 tar 의 크기"""
    return sum(len(_header(f, folder, at)) + -(-f["size"] // 512) * 512 for f in files) + 1024


def _tar_bytes(host, meta, offset):
    b, out, pos = meta["bundle"], b"", 0
    end = min(meta["size"], offset + CHUNK)
    for f in b["files"]:
        head = _header(f, b["folder"], b["at"])
        for data, size in ((head, len(head)), (None, f["size"]), (b"", -f["size"] % 512)):
            a, z = max(offset, pos), min(end, pos + size)
            if a < z:
                if data is None:
                    with open(host.path(os.path.join(b["base"], f["name"])), "rb") as src:
                        if os.fstat(src.fileno()).st_size != f["size"]:
                            raise ActionError("transfer_changed")
                        src.seek(a - pos)
                        out += src.read(z - a)
                else:
                    out += data[a - pos:z - pos] if data else bytes(z - a)
            pos += size
    return out + bytes(max(0, end - max(offset, pos)))


def _bytes(host, tid, meta, offset):
    if meta.get("bundle"):
        os.utime(path(host, tid))   # 받는 동안에는 오래된 것으로 보지 않는다
        try:
            return _tar_bytes(host, meta, offset)
        except FileNotFoundError:
            raise ActionError("transfer_changed") from None
    with open(path(host, tid, "0"), "rb") as f:
        f.seek(offset)
        return f.read(CHUNK)


# "guarded": 성공을 기록하지 않지만 (조각마다 부른다) 조회는 아니므로 '보기만' 노드에서는 거부한다
ACTIONS = {"docker_transfer.part": ("call", part, (), "guarded"), "docker_transfer.read": ("call", read, (), "guarded"), "docker_transfer.cancel": ("call", cancel, (), "guarded")}
