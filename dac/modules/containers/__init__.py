"""첫 화면: 컨테이너 상자와 상세, 묶음의 시작·중지·삭제. 값은 중개 서비스가 검사한다."""
from flask import Blueprint, render_template, request

from dac.core import ops, sse

from . import service

bp = Blueprint("containers", __name__)


@bp.get("/")
def page():
    return render_template("modules/containers.html", active_module="containers")


@bp.get("/api/servers")
def api_servers():
    return ops.done(servers=service.servers())


@bp.get("/api/overview")
def api_overview():
    """서버 하나의 첫 화면. 한 서버가 느려도 나머지가 늦어지지 않게 화면이 서버마다 따로 부른다."""
    return ops.done(**service.overview())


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
    """상세 패널: 설정과 고칠 것"""
    data = ops.query("docker_container.inspect", {"container": cid})["data"]
    return ops.done(**data, findings=ops.query("docker_security.container", {"container": cid})["data"]["findings"])


@bp.get("/api/containers/<cid>/yaml")
def api_yaml(cid: str):
    """DAC 밖에서 만든 컨테이너의 설정 (보기 전용)"""
    return ops.done(ops.query("docker_container.yaml", {"container": cid}))


@bp.post("/api/containers/<cid>/<any(start,stop,restart,pause,unpause,kill,rename,update,remove):op>")
def api_run(cid: str, op: str):
    return ops.done(ops.perform(f"docker_container.{op}", {**ops.json_body(), "container": cid}, target=cid))


@bp.get("/api/containers/<cid>/logs")
def api_logs(cid: str):
    tail = request.args.get("tail", "200")
    return sse.stream("docker_container.logs", {"container": cid, "tail": int(tail) if tail.isdigit() else -1})


@bp.post("/api/stacks/<any(start,stop,restart,remove):op>")
def api_stack(op: str):
    body = ops.json_body()
    action = f"docker_stack.{op}"
    res = ops.perform(action, body, target=str(body.get("name"))[:64])
    return ops.done(job=res["data"]["job"], kind=action)


@bp.post("/api/stacks/<name>/secret")
def api_secret(name: str):
    """사용자가 '비밀번호 보기'를 눌렀을 때만. 누가 봤는지 기록하고 값은 기록하지 않는다."""
    return ops.done(ops.perform("docker_stack.secret", {"name": name}, target=name))
