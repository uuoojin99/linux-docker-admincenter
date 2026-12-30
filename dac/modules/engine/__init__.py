"""도커 관리: 설치, 켜기, 업그레이드, 설정, 제거. 작업 진행 상황 API 도 여기에 있다."""
from flask import Blueprint, render_template, request

from dac.core import ops

bp = Blueprint("engine", __name__)

# 웹 주소 → 중개 서비스 작업. 값은 중개 서비스와 실행기가 검사한다
ACTIONS = {k: f"docker_engine.{k}" for k in ("install", "start", "upgrade", "configure", "remove")}


@bp.get("/engine")
def page():
    return render_template("modules/engine.html", active_module="engine")


@bp.get("/api/engine")
def api_state():
    data = ops.query("docker_engine.check")["data"]
    active = [j for j in ops.query("docker_job.list")["data"] if j["state"] in ("queued", "running")]
    data["job"] = {"job": active[0]["id"], "kind": active[0]["kind"]} if active else None
    return ops.done(**data)


@bp.post("/api/engine/<any(install,start,upgrade,configure,remove):name>")
def api_run(name: str):
    action = ACTIONS[name]
    res = ops.perform(action, ops.json_body(), target="docker")
    return ops.done(job=res["data"]["job"], kind=action)


@bp.get("/api/jobs/<job_id>")
def api_job(job_id: str):
    offset = request.args.get("offset", "0")
    return ops.done(**ops.query("docker_job.get", {"id": job_id, "offset": int(offset) if offset.isdigit() else -1})["data"])


@bp.get("/api/engine/security")
def api_security():
    """도커 자체의 위험한 설정"""
    return ops.done(ops.query("docker_security.engine"))
