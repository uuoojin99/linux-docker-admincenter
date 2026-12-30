"""Compose 직접 작성. 정책 검사는 root 실행기가 하고, 원문은 기록에 남기지 않는다."""
from flask import Blueprint, render_template

from dac.core import ops

bp = Blueprint("compose", __name__)


@bp.get("/compose")
def page():
    return render_template("modules/compose.html", active_module="compose")


@bp.get("/api/compose/options")
def api_options():
    """화면이 기본값을 정하는 데 필요한 것 (쓰고 있는 이름·포트, 이 서버의 주소)"""
    return ops.done(ops.query("docker_stack.options"))


@bp.post("/api/compose")
def api_save():
    body = ops.json_body()
    name = str(body.get("name"))[:64]
    res = ops.perform("docker_stack.compose", body, target=name, audit_params={"name": name, "exposure": str(body.get("exposure"))[:20]})
    return ops.done(job=res["data"]["job"], kind="docker_stack.compose")


@bp.get("/api/stacks/<name>/source")
def api_source(name: str):
    """편집기가 여는 글. 비밀값은 *** 로 가려져 온다."""
    return ops.done(ops.query("docker_stack.source", {"name": name}))


@bp.get("/api/stacks/<name>/versions/<vid>")
def api_version(name: str, vid: str):
    return ops.done(ops.query("docker_stack.version", {"name": name, "id": vid}))


@bp.post("/api/stacks/<name>/reveal")
def api_reveal(name: str):
    """'값 보기'를 눌렀을 때만. 누가 봤는지 기록하고 값은 기록하지 않는다."""
    body = {**ops.json_body(), "name": name}
    return ops.done(ops.perform("docker_stack.reveal", body, target=name, audit_params={k: str(body.get(k))[:128] for k in ("service", "key")}))
