"""보안 점검: 위험한 설정과 고치는 방법."""
from flask import Blueprint, render_template

from dac.core import ops

bp = Blueprint("security", __name__)


@bp.get("/security")
def page():
    return render_template("modules/security.html", active_module="security")


@bp.get("/api/security")
def api():
    return ops.done(ops.query("docker_security.scan"))
