"""작업 대상 서버: 이 서버의 중개 서비스. SSH 로 연결한 노드는 ssh_target.py, 목록은 nodes.py."""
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


    def stream(self, action: str, params: dict, *, actor: dict | None = None, idle: int = 15):
        try:
            return broker_client.StreamCall(action, params, actor=actor, idle=idle)
        except (broker_client.BrokerUnavailable, OSError) as exc:
            raise BrokerError("broker_unavailable", str(exc)) from None

    def view(self) -> str | None:
        """보기만 되는 이유 (노드에만 있다)"""
        return None

    def check_writable(self) -> None:
        pass


LOCAL_TARGET = LocalTarget()
