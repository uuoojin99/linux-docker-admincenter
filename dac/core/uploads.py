"""올린 파일을 검사해 DAC_HOME/uploads/<이름표>.zip 으로 저장한다. 푸는 것은 root 실행기가 다시 검사한 뒤에 한다."""
from __future__ import annotations

import contextlib
import os
import secrets
import time
import zipfile

from dac.engine.uploads import MAX_FILES, MAX_ZIP, Upload, UploadError

from .config import dac_home

KEEP_SECONDS = 3600
PATH = "/api/uploads"
LIMIT = MAX_ZIP + 4 * 1024 * 1024   # 여러 파일로 올릴 때의 머리말 몫


def _clean(d) -> None:
    for f in d.iterdir():
        with contextlib.suppress(OSError):
            if time.time() - f.lstat().st_mtime > KEEP_SECONDS:
                f.unlink()


def save(files, paths) -> dict:
    """files: 올린 파일들, paths: 폴더로 올렸을 때 파일마다의 경로. zip 하나면 그대로 저장한다."""
    d = dac_home() / "uploads"
    d.mkdir(mode=0o700, exist_ok=True)
    _clean(d)
    if not files or len(files) > MAX_FILES * 4 or paths and len(paths) != len(files):
        raise UploadError("too_many" if files else "empty")
    token = secrets.token_hex(16)
    path = d / f"{token}.zip"
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w+b") as out:
            if not paths:
                if len(files) != 1:
                    raise UploadError("bad_zip")
                files[0].save(out)
            else:
                with zipfile.ZipFile(out, "w") as z:
                    for f, name in zip(files, paths):
                        with z.open(zipfile.ZipInfo(name), "w", force_zip64=True) as dst:
                            while chunk := f.stream.read(1024 * 1024):
                                dst.write(chunk)
            info = Upload(out).info
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return {"upload": token, **info}
