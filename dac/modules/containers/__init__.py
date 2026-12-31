"""첫 화면: 컨테이너 상자와 상세, 묶음의 시작·중지·삭제. 값은 중개 서비스가 검사한다."""
from flask import Blueprint, render_template, request

from dac.core import logfile, ops, sse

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


@bp.get("/api/containers/<cid>")
def api_inspect(cid: str):
    """상세 패널: 설정과 고칠 것"""
    data = ops.query("docker_container.inspect", {"container": cid})["data"]
    return ops.done(**data, findings=ops.query("docker_security.container", {"container": cid})["data"]["findings"])


@bp.get("/api/containers/<cid>/trouble")
def api_trouble(cid: str):
    """'고칠 것' 띠: 고장 난 컨테이너의 마지막 로그 한 줄과 상태 검사 출력. 비밀로 보이는 값은 가려져 온다."""
    return ops.done(ops.query("docker_container.trouble", {"container": cid}))


@bp.get("/api/containers/<cid>/yaml")
def api_yaml(cid: str):
    """DAC 밖에서 만든 컨테이너의 설정 (보기 전용)"""
    return ops.done(ops.query("docker_container.yaml", {"container": cid}))


@bp.post("/api/containers/<cid>/<any(start,stop,restart,unpause,remove):op>")
def api_run(cid: str, op: str):
    return ops.done(ops.perform(f"docker_container.{op}", {**ops.json_body(), "container": cid}, target=cid))


@bp.get("/api/containers/<cid>/logs")
def api_logs(cid: str):
    tail = request.args.get("tail", "200")
    return sse.stream("docker_container.logs", {"container": cid, "tail": int(tail) if tail.isdigit() else -1})


# ---------------- 로그: 시각, 기간, 묶음 합쳐 보기, 내려받기 ----------------
def _log_params(key: str, value: str) -> dict:
    """숫자가 아닌 값은 중개 서비스가 거부하게 -1 로 보낸다."""
    num = {k: int(v) if v.isdecimal() and len(v) < 10 else -1 for k in ("tail", "minutes") if (v := request.args.get(k)) is not None}
    return {key: value, **({"tail": 5000} if "minutes" in num else {}), **num}


@bp.get("/api/logs/<any(container,name):key>/<value>")
def api_log(key: str, value: str):
    return sse.stream("docker_log.read", _log_params(key, value))


@bp.get("/api/logs/<any(container,name):key>/<value>/file")
def api_log_file(key: str, value: str):
    p = _log_params(key, value)
    return logfile.response({k: v for k, v in p.items() if k != "tail"}, value[:64])


@bp.post("/api/stacks/<any(start,stop,restart,remove,upgrade):op>")
def api_stack(op: str):
    body = ops.json_body()
    action = f"docker_stack.{op}"
    res = ops.perform(action, body, target=str(body.get("name"))[:64])
    return ops.done(job=res["data"]["job"], kind=action)


@bp.post("/api/stacks/<name>/secret")
def api_secret(name: str):
    """사용자가 '비밀번호 보기'를 눌렀을 때만. 누가 봤는지 기록하고 값은 기록하지 않는다."""
    return ops.done(ops.perform("docker_stack.secret", {"name": name}, target=name))


# ---------------- 만들기와 편집. 정책 검사는 root 실행기가 하고, 글은 기록에 남기지 않는다 ----------------
@bp.get("/api/compose/options")
def api_options():
    """화면이 기본값을 정하는 데 필요한 것 (쓰고 있는 이름·포트, 이 서버의 주소)"""
    return ops.done(ops.query("docker_stack.options"))


@bp.post("/api/compose")
def api_save():
    body = ops.json_body()
    name = str(body.get("name"))[:64]
    res = ops.perform("docker_stack.compose", body, target=name, audit_params={"name": name, "exposure": str(body.get("exposure"))[:20]})
    return ops.done(job=res["data"]["job"], kind="docker_stack.compose")


@bp.get("/api/stacks/<name>/source")
def api_source(name: str):
    """편집기가 여는 글. 비밀값은 *** 로 가려져 온다."""
    return ops.done(ops.query("docker_stack.source", {"name": name}))


@bp.get("/api/stacks/<name>/history")
def api_history(name: str):
    """변경 이력: 누가, 언제, 바뀐 줄, 결과. 비밀값은 *** 로 가려져 온다."""
    return ops.done(ops.query("docker_stack.history", {"name": name}))


@bp.get("/api/stacks/<name>/versions/<vid>")
def api_version(name: str, vid: str):
    return ops.done(ops.query("docker_stack.version", {"name": name, "id": vid}))


@bp.post("/api/stacks/<name>/reveal")
def api_reveal(name: str):
    """'값 보기'를 눌렀을 때만. 누가 봤는지 기록하고 값은 기록하지 않는다."""
    body = {**ops.json_body(), "name": name}
    return ops.done(ops.perform("docker_stack.reveal", body, target=name, audit_params={k: str(body.get(k))[:128] for k in ("service", "key")}))


# ---------------- DAC 밖의 컨테이너 가져오기 ----------------
@bp.get("/api/import")
def api_import_preview():
    """만들어질 글, 복사할 볼륨, 가져올 수 없는 이유, 버리는 설정. 비밀값은 *** 로 가려져 온다."""
    params = {k: request.args[k] for k in ("project", "container", "name", "exposure") if request.args.get(k)}
    return ops.done(ops.query("docker_import.preview", params, timeout=60))


@bp.post("/api/import")
def api_import():
    body = {"project": None, "container": None, **ops.json_body()}
    res = ops.perform("docker_import.run", body, target=str(body.get("name"))[:64], audit_params={k: str(body.get(k) or "")[:128] for k in ("project", "container", "exposure")})
    return ops.done(job=res["data"]["job"], kind="docker_import.run")
