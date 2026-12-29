"""이미지 (전문가 화면). 이미지 이름에는 / 가 들어가므로 주소가 아니라 본문·쿼리로 받는다."""
from flask import Blueprint, render_template, request

from dac.core import ops

bp = Blueprint("images", __name__)


@bp.get("/images")
def page():
    return render_template("modules/images.html", active_module="images")


@bp.get("/api/images")
def api_list():
    return ops.done(ops.query("docker_image.list"))


@bp.get("/api/images/<any(inspect,check_update):what>")
def api_query(what: str):
    return ops.done(ops.query(f"docker_image.{what}", {"image": request.args.get("image", "")}))


@bp.post("/api/images/<any(pull,tag,remove):op>")
def api_run(op: str):
    body = ops.json_body()
    action = f"docker_image.{op}"
    res = ops.perform(action, body, target=str(body.get("image"))[:255])
    return ops.done(job=res["data"]["job"], kind=action) if op == "pull" else ops.done(res)
