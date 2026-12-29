"""문제 해결: 원인과 해결 버튼, 서비스 기록."""
from flask import Blueprint, render_template

from dac.core import ops

bp = Blueprint("problems", __name__)


@bp.get("/problems")
def page():
    return render_template("modules/problems.html", active_module="problems")


@bp.get("/api/problems")
def api_problems():
    return ops.done(ops.query("docker_stack.diagnose"))


@bp.get("/api/stacks/<name>/log")
def api_log(name: str):
    return ops.done(ops.query("docker_stack.log", {"name": name}))
