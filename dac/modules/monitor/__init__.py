"""서버: 자원 그래프, 알림, 최근 이벤트. 컨테이너 상세의 그래프도 여기서 읽는다."""
from flask import Blueprint, render_template, request

from dac.core import audit, context, i18n, notify, ops
from dac.core.target import BrokerError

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


# ---------------- 밖으로 보내는 알림. 모든 서버의 것을 이 서버의 웹이 모아 보낸다. 주소는 비밀값이라 기록에 남기지 않는다 ----------------
def _notify(op, fn):
    body = ops.json_body()
    rec = dict(host="local", target="notify", params={"kind": str(body.get("kind"))[:20]}, **context.who())
    try:
        fn(body.get("kind"), body.get("url"), i18n.get_lang())
    except BrokerError as exc:
        audit.record(f"docker_notify.{op}", "failure", message=exc.code, **rec)
        raise
    audit.record(f"docker_notify.{op}", "success", **rec)
    return ops.done(**notify.settings())


@bp.get("/api/notify")
def api_notify():
    return ops.done(**notify.settings())


@bp.post("/api/notify")
def api_notify_save():
    return _notify("save", notify.save)


@bp.post("/api/notify/test")
def api_notify_test():
    return _notify("test", notify.test)


@bp.post("/api/notify/remove")
def api_notify_remove():
    return _notify("remove", lambda *_a: notify.remove())
