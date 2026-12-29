"""대시보드 (전문가 화면): 엔진과 컨테이너 상태, 서버 자원, 밖으로 열린 포트."""
from flask import Blueprint, render_template

from dac.core import ops

from . import service

bp = Blueprint("dashboard", __name__)


@bp.get("/dashboard")
def page():
    return render_template("modules/dashboard.html", active_module="dashboard")


@bp.get("/api/dashboard")
def api():
    return ops.done(**service.overview())
