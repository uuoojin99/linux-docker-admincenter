"""내 서비스 (첫 화면). 1단계에서는 DAC 와 도커가 준비됐는지와 지금 있는 서비스를 보여 준다."""
from flask import Blueprint, render_template

from dac.core import ops

from . import service

bp = Blueprint("services", __name__)


@bp.get("/")
def page():
    return render_template("modules/services.html", active_module="services")


@bp.get("/api/services")
def api_list():
    return ops.done(**service.overview())
