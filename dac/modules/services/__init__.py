"""내 서비스 (첫 화면)와 묶음의 시작·중지·삭제·비밀번호 보기 API."""
from flask import Blueprint, render_template

from dac.core import ops

from . import service

bp = Blueprint("services", __name__)


@bp.get("/")
def page():
    return render_template("modules/services.html", active_module="services")


@bp.get("/api/services")
def api_list():
    return ops.done(**service.overview())


@bp.post("/api/stacks/<any(start,stop,restart,remove):op>")
def api_run(op: str):
    body = ops.json_body()
    action = f"docker_stack.{op}"
    res = ops.perform(action, body, target=str(body.get("name"))[:64])
    return ops.done(job=res["data"]["job"], kind=action)


@bp.post("/api/stacks/<name>/secret")
def api_secret(name: str):
    """사용자가 '비밀번호 보기'를 눌렀을 때만. 누가 봤는지 기록하고 값은 기록하지 않는다."""
    return ops.done(ops.perform("docker_stack.secret", {"name": name}, target=name))
