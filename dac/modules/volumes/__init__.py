"""볼륨 (전문가 화면). 백업과 복원은 5단계에서 더한다."""
from flask import Blueprint, render_template

from dac.core import ops

bp = Blueprint("volumes", __name__)


@bp.get("/volumes")
def page():
    return render_template("modules/volumes.html", active_module="volumes")


@bp.get("/api/volumes")
def api_list():
    return ops.done(ops.query("docker_volume.list"))


@bp.get("/api/volumes/sizes")
def api_sizes():
    return ops.done(ops.query("docker_volume.sizes", timeout=90))


@bp.post("/api/volumes/<any(create,remove):op>")
def api_run(op: str):
    body = ops.json_body()
    return ops.done(ops.perform(f"docker_volume.{op}", body, target=str(body.get("volume") or body.get("name"))[:128]))
