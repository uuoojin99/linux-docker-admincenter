"""다국어(ko/en) 처리.

- 번역 카탈로그: dac/i18n/<lang>.json (평면 키, 값은 문자열 또는 문자열 목록)
- 언어 선택: 쿠키 dac_lang (기본 ko, 1년 유지). 웹·API 오류 메시지 모두 적용.
- 템플릿: {{ t('key', name=...) }}, JS: DAC.t('key', {name: ...}) - 같은 카탈로그 사용.
- 키 누락 시 ko → 키 문자열 순으로 대체(테스트에서 ko/en 키 동기화를 검사).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from flask import Blueprint, has_request_context, redirect, request

LANGS = ("ko", "en")
DEFAULT_LANG = "ko"
COOKIE = "dac_lang"

def _catalog(lang: str) -> dict:
    path = Path(__file__).resolve().parent.parent / "i18n" / f"{lang}.json"
    return json.loads(path.read_text(encoding="utf-8"))


CATALOGS: dict[str, dict[str, Any]] = {lang: _catalog(lang) for lang in LANGS}

bp = Blueprint("i18n", __name__)


def get_lang() -> str:
    lang = request.cookies.get(COOKIE, DEFAULT_LANG) if has_request_context() else DEFAULT_LANG
    return lang if lang in LANGS else DEFAULT_LANG


def t(key: str, lang: str | None = None, **kwargs) -> Any:
    lang = lang or get_lang()
    val = CATALOGS[lang].get(key)
    if val is None:
        val = CATALOGS[DEFAULT_LANG].get(key, key)
    if kwargs and isinstance(val, str):
        try:
            val = val.format(**kwargs)
        except (KeyError, IndexError, ValueError):
            pass
    return val


def safe_next(target: str | None, default: str = "/") -> str:
    """오픈 리다이렉트 방지: 같은 사이트의 절대 경로만 허용."""
    if not target or not target.startswith("/") or target.startswith("//") or "\\" in target:
        return default
    return target


@bp.get("/lang/<code>")
def set_lang(code: str):
    resp = redirect(safe_next(request.args.get("next")))
    if code in LANGS:
        resp.set_cookie(COOKIE, code, max_age=365 * 24 * 3600, samesite="Strict", httponly=False)
    return resp
