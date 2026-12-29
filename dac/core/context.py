"""현재 작업 주체 (관리자·인터페이스·출발지)와 대상 서버.

웹 요청 안에서는 Flask 세션·요청에서 읽고, 요청 밖(CLI)에서는 기본값을 쓴다.
대상 서버는 1.0 까지 지금 서버('local') 하나다. 여러 서버(10단계)는 target() 만 바꾸면 된다.
"""
from __future__ import annotations

from flask import has_request_context, request

from . import target as _target


def user() -> str | None:
    if has_request_context():
        from .auth import current_user
        return current_user()
    return None


def source() -> str | None:
    return request.remote_addr if has_request_context() else None


def interface() -> str:
    return "web" if has_request_context() else "cli"


def who() -> dict:
    """audit.record 에 그대로 넘길 user/interface/source."""
    return {"user": user(), "interface": interface(), "source": source()}


def target():
    return _target.LOCAL_TARGET


def host() -> str:
    return target().name
