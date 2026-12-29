"""왼쪽 메뉴에 나오는 화면 목록. 만든 화면만 넣는다.

새 화면: dac/modules/<id>/__init__.py 에 Blueprint `bp` 를 만들고 (화면 함수 이름은 page), 여기에 한 줄과
i18n 의 module.<id>.name, module.<id>.desc 를 추가한다.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Module:
    id: str
    icon: str
    path: str
    group: str   # 메뉴 아이콘 색 묶음 (style.css .nav-ic.g-*)


MODULES: tuple[Module, ...] = (
    Module("services", "server", "/", "home"),
    Module("create", "plus", "/create", "home"),
    Module("backups", "save", "/backups", "file"),
    Module("problems", "check-shield", "/problems", "tool"),
    Module("monitor", "cpu", "/monitor", "home"),
    Module("topology", "network", "/topology", "acct"),
    Module("security", "shield", "/security", "tool"),
    Module("dashboard", "gauge", "/dashboard", "home"),
    Module("containers", "package", "/containers", "sys"),
    Module("images", "archive", "/images", "file"),
    Module("networks", "network", "/networks", "acct"),
    Module("volumes", "hard-drive", "/volumes", "file"),
    Module("compose", "file-text", "/compose", "sys"),
    Module("cleanup", "trash", "/cleanup", "tool"),
    Module("engine", "settings", "/engine", "sys"),
    Module("audit", "list", "/audit", "tool"),
)
BY_ID = {m.id: m for m in MODULES}
