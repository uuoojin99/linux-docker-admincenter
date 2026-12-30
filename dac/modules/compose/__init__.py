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


@bp.post("/api/stacks/<name>/source")
def api_source(name: str):
    """비밀값이 들어 있을 수 있어 누가 봤는지 기록한다."""
    return ops.done(ops.perform("docker_stack.source", {"name": name}, target=name))
