"""컨테이너 (전문가 화면). 값은 중개 서비스가 검사한다. 일괄 작업은 화면이 항목마다 따로 요청한다."""
from flask import Blueprint, render_template, request

from dac.core import ops, sse

bp = Blueprint("containers", __name__)


@bp.get("/containers")
def page():
    return render_template("modules/containers.html", active_module="containers")


@bp.get("/api/containers")
def api_list():
    return ops.done(ops.query("docker_container.list"))


@bp.post("/api/containers")
def api_create():
    body = ops.json_body()
    logged = {k: body.get(k) for k in ("image", "ports", "exposure", "volumes", "restart", "memory_mb", "cpus")}
    env = body.get("env")   # 값은 비밀값일 수 있어 이름만 남긴다
    logged["env"] = [str(e.get("name")) for e in env if isinstance(e, dict)] if isinstance(env, list) else None
    return ops.done(ops.perform("docker_container.create", body, target=str(body.get("name"))[:100], audit_params=logged))


@bp.get("/api/containers/<cid>")
def api_inspect(cid: str):
    return ops.done(ops.query("docker_container.inspect", {"container": cid}))


@bp.post("/api/containers/<cid>/<any(start,stop,restart,pause,unpause,kill,rename,update,remove):op>")
def api_run(cid: str, op: str):
    return ops.done(ops.perform(f"docker_container.{op}", {**ops.json_body(), "container": cid}, target=cid))


@bp.get("/api/containers/<cid>/logs")
def api_logs(cid: str):
    tail = request.args.get("tail", "200")
    return sse.stream("docker_container.logs", {"container": cid, "tail": int(tail) if tail.isdigit() else -1})
