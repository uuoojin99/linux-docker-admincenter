"""백업: 서비스별 백업 만들기, 복원, 삭제."""
from flask import Blueprint, render_template

from dac.core import ops

bp = Blueprint("backups", __name__)


@bp.get("/backups")
def page():
    return render_template("modules/backups.html", active_module="backups")


@bp.get("/api/backups")
def api_list():
    return ops.done(stacks=ops.query("docker_stack.list")["data"], backups=ops.query("docker_backup.list")["data"], schedules=ops.query("docker_backup.schedules")["data"])


@bp.post("/api/backups/<any(create,restore,remove):op>")
def api_run(op: str):
    body = ops.json_body()
    action = f"docker_backup.{op}"
    res = ops.perform(action, body, target=str(body.get("name"))[:64])
    return ops.done(job=res["data"]["job"], kind=action)


@bp.post("/api/backups/<any(schedule,unschedule):op>")
def api_schedule(op: str):
    body = ops.json_body()
    return ops.done(ops.perform(f"docker_backup.{op}", body, target=str(body.get("name"))[:64]))
