"""첫 화면의 업무 로직: 서버 하나의 지금 상태."""
from __future__ import annotations

import socket

from dac.core import context, nodes, ops
from dac.core.target import LOCAL_TARGET, BrokerError


def servers() -> list[dict]:
    """화면에 보일 서버: 이 서버와 등록한 노드"""
    return [{"id": LOCAL_TARGET.name, "name": socket.gethostname().split(".")[0]}, *({"id": n["name"], "name": n["name"]} for n in nodes.load())]


def overview() -> dict:
    """state: ready | broker_down | docker_missing | docker_stopped | docker_error. 화면은 상태마다 할 일을 안내한다.
    view: 보기만 되는 이유 (노드의 버전이 다르거나 노드에서 막음). 연결하지 못한 노드는 오류로 답한다."""
    return {"view": context.target().view(), **_state()}


def _state() -> dict:
    try:
        return {"state": "ready", **ops.query("docker_container.overview", timeout=15)["data"]}
    except BrokerError as exc:
        if exc.code == "server_not_found" or exc.code.startswith("node_"):
            raise
        if exc.code == "broker_unavailable":
            return {"state": "broker_down"}
        if exc.code == "docker_unavailable":
            engine = ops.query("docker_engine.status")["data"]
            if not engine["running"]:
                return {"state": "docker_missing" if engine["reason"] == "not_found" else "docker_stopped"}
        detail = exc.detail.get("message") if isinstance(exc.detail, dict) else exc.detail
        return {"state": "docker_error", "error": f"{exc.code}: {detail}"}
