"""웹과 주고받는 파일의 임시 자리. 표준 라이브러리만 사용.

  /var/lib/dac-broker/transfer/<id>/   root 전용
      meta.json     무엇을 어디에 올리는지, 또는 무엇을 받는지
      0, 1, 2 …     파일 내용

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


def _bytes(host, tid, meta, offset):
    with open(path(host, tid, "0"), "rb") as f:
        f.seek(offset)
        return f.read(CHUNK)


# "guarded": 성공을 기록하지 않지만 (조각마다 부른다) 조회는 아니므로 '보기만' 노드에서는 거부한다
ACTIONS = {"docker_transfer.part": ("call", part, (), "guarded"), "docker_transfer.read": ("call", read, (), "guarded")}
