"""DAC 공통 설정과 데이터 폴더.

데이터 폴더(기본 ~/.config/dac, 설치하면 DAC_HOME=/var/lib/dac)는 0700, 그 안의 파일은 0600 으로 유지한다.
"""
from __future__ import annotations

import os
import secrets
from pathlib import Path

from dac import VERSION  # noqa: F401

INSTALL_DIR = "/opt/dac"


def admin_hint(name: str = "admin") -> str:
    """관리자 계정 만들기 안내 명령: 설치했으면 dac 명령, 저장소에서 바로 실행하면 CLI 모듈."""
    here = str(Path(__file__).resolve().parent.parent.parent)
    return f"sudo dac passwd {name}" if here == INSTALL_DIR else f"python3 -m dac.cli set-password {name}"


def dac_home() -> Path:
    home = Path(os.environ.get("DAC_HOME") or Path.home() / ".config" / "dac")
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(home, 0o700)
    return home


def write_private(path: Path, data: str) -> None:
    """0600 권한으로 원자적으로 파일을 쓴다."""
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(data)
    os.replace(tmp, path)


def secret_key() -> str:
    path = dac_home() / "secret_key"
    if not path.exists():
        write_private(path, secrets.token_hex(32))
    return path.read_text(encoding="utf-8").strip()
