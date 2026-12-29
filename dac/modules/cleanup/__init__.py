"""자원 정리 (전문가 화면). 미리보기만 만들고, 지우기는 화면이 항목마다 삭제 작업을 부른다."""
from flask import Blueprint, render_template

from dac.core import ops

bp = Blueprint("cleanup", __name__)


@bp.get("/cleanup")
def page():
    return render_template("modules/cleanup.html", active_module="cleanup")


@bp.get("/api/cleanup")
def api_preview():
    return ops.done(ops.query("docker_system.cleanup_preview", timeout=90))


@bp.post("/api/cleanup/cache")
def api_cache():
    return ops.done(ops.perform("docker_system.prune_cache", ops.json_body(), target="build cache"))
