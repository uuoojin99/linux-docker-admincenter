"""이미지. 이미지 이름에는 / 가 들어가므로 주소가 아니라 본문·쿼리로 받는다."""
from flask import Blueprint, render_template, request

from dac.core import ops

bp = Blueprint("images", __name__)


@bp.get("/images")
def page():
    return render_template("modules/images.html", active_module="images")


@bp.get("/api/images")
def api_list():
    return ops.done(ops.query("docker_image.list"))


@bp.get("/api/images/<any(inspect,check_update,hints):what>")
def api_query(what: str):
    return ops.done(ops.query(f"docker_image.{what}", {"image": request.args.get("image", "")}))


@bp.post("/api/images/<any(pull,tag,remove):op>")
def api_run(op: str):
    body = ops.json_body()
    action = f"docker_image.{op}"
    res = ops.perform(action, body, target=str(body.get("image"))[:255])
    return ops.done(job=res["data"]["job"], kind=action) if op == "pull" else ops.done(res)


# ---------------- 비공개 레지스트리 로그인. 토큰은 기록과 응답에 넣지 않는다 ----------------
@bp.get("/api/registries")
def api_registries():
    return ops.done(ops.query("docker_registry.list"))


@bp.post("/api/registries/<any(login,logout):op>")
def api_registry(op: str):
    body = ops.json_body()
    server = str(body.get("server"))[:253]
    return ops.done(ops.perform(f"docker_registry.{op}", body, target=server, audit_params={"server": server, "user": str(body.get("user") or "")[:255]}))
