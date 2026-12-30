"""보안 점검: 위험한 설정과 고치는 방법."""
from flask import Blueprint, render_template, request

from dac.core import ops

bp = Blueprint("security", __name__)


@bp.get("/security")
def page():
    return render_template("modules/security.html", active_module="security")


@bp.get("/api/security")
def api():
    return ops.done(ops.query("docker_security.scan"))


@bp.get("/api/security/images")
def api_images():
    return ops.done(ops.query("docker_security.images"))


@bp.get("/api/security/result")
def api_result():
    return ops.done(ops.query("docker_security.result", {"image": request.args.get("image", "")}))


@bp.post("/api/security/<any(scan_images,clear):op>")
def api_run(op: str):
    body = ops.json_body()
    action = f"docker_security.{op}"
    res = ops.perform(action, body, target=str(body.get("image") or "")[:80] or None)
    return ops.done(job=res["data"]["job"], kind=action)
