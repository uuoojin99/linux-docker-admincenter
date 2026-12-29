"""구성도: 무엇이 무엇과 연결되어 있는지 그림으로 본다."""
from flask import Blueprint, render_template

from dac.core import ops

bp = Blueprint("topology", __name__)


@bp.get("/topology")
def page():
    return render_template("modules/topology.html", active_module="topology")


@bp.get("/api/topology")
def api():
    return ops.done(ops.query("docker_topology.get"))
