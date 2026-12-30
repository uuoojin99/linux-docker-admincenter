"""첫 화면의 업무 로직: 서버 하나의 지금 상태."""
from __future__ import annotations

import socket

from dac.core import ops
from dac.core.target import LOCAL_TARGET, BrokerError


def servers() -> list[dict]:
    """화면에 보일 서버. 노드는 15단계에서 더한다."""
    return [{"id": LOCAL_TARGET.name, "name": socket.gethostname().split(".")[0]}]


def overview() -> dict:
    """state: ready | broker_down | docker_missing | docker_stopped | docker_error. 화면은 상태마다 할 일을 안내한다."""
    try:
        return {"state": "ready", **ops.query("docker_container.overview")["data"]}
    except BrokerError as exc:
        if exc.code == "server_not_found":
            raise
        if exc.code == "broker_unavailable":
            return {"state": "broker_down"}
        if exc.code == "docker_unavailable":
            engine = ops.query("docker_engine.status")["data"]
            if not engine["running"]:
                return {"state": "docker_missing" if engine["reason"] == "not_found" else "docker_stopped"}
        detail = exc.detail.get("message") if isinstance(exc.detail, dict) else exc.detail
        return {"state": "docker_error", "error": f"{exc.code}: {detail}"}
