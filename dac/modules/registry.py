"""화면 목록. 메뉴는 네 개이고, 한 메뉴에 화면이 여럿이면 탭으로 보인다.

새 화면: dac/modules/<id>/__init__.py 에 Blueprint `bp` 를 만들고 (화면 함수 이름은 page), 여기에 한 줄과
i18n 의 module.<id>.name, module.<id>.desc 를 추가한다. 메뉴는 늘리지 않는다 (CLAUDE.md 화면 규칙 1).
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Module:
    id: str
    path: str
    menu: str
    tab: bool = True


MENUS = ("containers", "resources", "servers", "audit")   # 문구는 nav.<이름>
MODULES: tuple[Module, ...] = (
    Module("containers", "/", "containers"),
    Module("compose", "/compose", "containers", tab=False),
    Module("images", "/images", "resources"),
    Module("volumes", "/volumes", "resources"),
    Module("networks", "/networks", "resources"),
    Module("backups", "/backups", "resources"),
    Module("cleanup", "/cleanup", "resources"),
    Module("monitor", "/servers", "servers"),
    Module("engine", "/engine", "servers"),
    Module("audit", "/audit", "audit"),
)
BY_ID = {m.id: m for m in MODULES}


def nav(active: str | None) -> dict:
    """base.html 이 그릴 메뉴와 탭"""
    now = BY_ID[active].menu if active in BY_ID else None
    first = {}
    for m in MODULES:
        first.setdefault(m.menu, m.path)
    tabs = [m for m in MODULES if m.menu == now and m.tab]
    return {"menus": [(k, first[k], k == now) for k in MENUS], "tabs": tabs if len(tabs) > 1 else []}
