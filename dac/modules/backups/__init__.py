"""백업: 서비스별 백업 만들기, 복원, 삭제."""
from flask import Blueprint, render_template

from dac.core import admins, ops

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


@bp.post("/api/backups/fetch")
def api_fetch():
    """백업에는 비밀번호가 들어 있어 관리자 비밀번호를 다시 묻는다. 내용은 /api/transfer/<id> 로 나눠 받는다."""
    body = ops.json_body()
    name, bid = str(body.get("name"))[:64], str(body.get("id"))[:64]
    bad = admins.check_me(body, "docker_backup.fetch", name)
    if bad:
        return bad
    return ops.done(ops.perform("docker_backup.fetch", {"name": name, "id": bid}, target=name, audit_params={"backup": bid}))
