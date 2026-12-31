"""서버: 자원 그래프, 알림, 최근 이벤트. 컨테이너 상세의 그래프도 여기서 읽는다."""
from flask import Blueprint, render_template, request

from dac.core import ops

bp = Blueprint("monitor", __name__)


@bp.get("/servers")
def page():
    return render_template("modules/monitor.html", active_module="monitor")


@bp.get("/api/monitor")
def api_now():
    return ops.done(ops.query("docker_metric.now"))


@bp.get("/api/monitor/points")
def api_points():
    return ops.done(ops.query("docker_metric.query", {"name": request.args.get("name", ""), "period": request.args.get("period", "hour")}))


@bp.get("/api/alerts/count")
def api_count():
    return ops.done(ops.query("docker_alert.count"))


@bp.get("/api/updates")
def api_updates():
    return ops.done(ops.query("docker_image.update_status"))


@bp.post("/api/updates")
def api_updates_save():
    """새 버전을 하루 한 번 확인할지"""
    return ops.done(ops.perform("docker_image.update_check", ops.json_body()))


@bp.post("/api/alerts/ack")
def api_ack():
    return ops.done(ops.perform("docker_alert.ack", ops.json_body()))
