"""작업 대상 서버. 지금은 이 서버의 중개 서비스 하나뿐이다."""
from __future__ import annotations

from . import broker_client


class BrokerError(Exception):
    """중개 서비스가 거부했거나 실패함. code 는 중개 서비스의 코드 그대로."""

    def __init__(self, code: str, detail=None):
        super().__init__(code)
        self.code = code
        self.detail = detail


class LocalTarget:
    name = "local"

    def call(self, action: str, params: dict, *, actor: dict | None = None, timeout: int = 90) -> dict:
        try:
            res = broker_client.call(action, params, actor=actor, timeout=timeout)
        except broker_client.BrokerUnavailable as exc:
            raise BrokerError("broker_unavailable", str(exc)) from None
        if not res.get("ok"):
            raise BrokerError(res.get("code") or "internal_error", res.get("detail"))
        return res


LOCAL_TARGET = LocalTarget()
