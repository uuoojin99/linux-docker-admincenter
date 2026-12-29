"""내 서비스 화면의 업무 로직."""
from __future__ import annotations

from dac.core import ops
from dac.core.target import BrokerError


def group(containers: list[dict]) -> list[dict]:
    """컨테이너 목록 → 서비스 목록. 묶음(compose 프로젝트)이 없으면 컨테이너 하나가 서비스 하나다."""
    found: dict[tuple, dict] = {}
    for c in containers:
        key = ("stack", c["stack"]) if c.get("stack") else ("container", c["name"])
        s = found.setdefault(key, {"name": key[1], "total": 0, "running": 0, "managed": True})
        s["total"] += 1
        s["running"] += c.get("state") == "running"
        s["managed"] = s["managed"] and bool(c.get("managed"))
    for s in found.values():
        s["state"] = "running" if s["running"] == s["total"] else "stopped" if not s["running"] else "partial"
    return sorted(found.values(), key=lambda s: (not s["managed"], s["name"]))


def overview() -> dict:
    """state: ready | broker_down | docker_missing | docker_stopped | docker_error. 화면은 상태마다 할 일을 안내한다."""
    try:
        engine = ops.query("docker_engine.status")["data"]
        if not engine["running"]:
            return {"state": "docker_missing" if engine["reason"] == "not_found" else "docker_stopped", "services": [], "stacks": []}
        rows = ops.query("docker_container.list")["data"]
        stacks = ops.query("docker_stack.list")["data"]
    except BrokerError as exc:
        if exc.code == "broker_unavailable":
            return {"state": "broker_down", "services": [], "stacks": []}
        detail = exc.detail.get("message") if isinstance(exc.detail, dict) else exc.detail
        return {"state": "docker_error", "services": [], "stacks": [], "error": f"{exc.code}: {detail}"}
    mine = {s["name"] for s in stacks}
    return {"state": "ready", "engine": engine.get("engine"), "stacks": stacks, "services": group([c for c in rows if c.get("stack") not in mine])}
