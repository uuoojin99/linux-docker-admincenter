"""네트워크 (전문가 화면). 값은 중개 서비스가 검사한다."""
from flask import Blueprint, render_template

from dac.core import ops

bp = Blueprint("networks", __name__)


@bp.get("/networks")
def page():
    return render_template("modules/networks.html", active_module="networks")


@bp.get("/api/networks")
def api_list():
    return ops.done(ops.query("docker_network.list"))


@bp.post("/api/networks/<any(create,remove,connect,disconnect):op>")
def api_run(op: str):
    body = ops.json_body()
    return ops.done(ops.perform(f"docker_network.{op}", body, target=str(body.get("network") or body.get("name"))[:128]))
