"""현재 작업 주체 (관리자·인터페이스·출발지)와 대상 서버.

웹 요청 안에서는 Flask 세션·요청에서 읽고, 요청 밖(CLI)에서는 기본값을 쓴다.
대상 서버는 주소의 ?server= 로 고르고, 없으면 지금 서버('local')다.
"""
from __future__ import annotations

from flask import has_request_context, request

from . import nodes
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
    """모르는 서버면 지금 서버로 대신하지 않고 거부한다. 엉뚱한 서버의 것을 멈추지 않게."""
    name = request.args.get("server", "local") if has_request_context() else "local"
    if name == _target.LOCAL_TARGET.name:
        return _target.LOCAL_TARGET
    node = nodes.get(name)
    if node is None:
        raise _target.BrokerError("server_not_found")
    return node


def host() -> str:
    return target().name
