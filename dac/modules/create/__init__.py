"""서비스 만들기 (쉬운 화면). 만든 서비스의 시작·중지·삭제·비밀번호 보기 API 도 여기에 있다."""
from flask import Blueprint, render_template, request

from dac.core import audit, context, ops, uploads
from dac.engine import catalog
from dac.engine.uploads import UploadError

bp = Blueprint("create", __name__)


@bp.get("/create")
def page():
    return render_template("modules/create.html", active_module="create")


@bp.get("/api/create")
def api_options():
    """화면이 기본값을 정하는 데 필요한 것 (템플릿 정보, 쓰고 있는 이름·포트, 이 서버의 주소)"""
    keys = ("id", "kind", "exposures", "port", "memory_mb", "diagram", "scheme", "domain", "extra_ports", "upload", "upload_required")
    templates = [{k: t[k] for k in keys if k in t} for t in catalog.load_all().values()]
    return ops.done(templates=templates, **ops.query("docker_stack.options")["data"])


@bp.post(uploads.PATH)
def api_upload():
    """zip 하나(file) 또는 폴더의 파일들(file + path)."""
    rec = dict(host=context.target().name, target=None, params=None, **context.who())
    try:
        info = uploads.save(request.files.getlist("file"), request.form.getlist("path"))
    except UploadError as e:
        audit.record("docker_stack.upload", "denied", message=e.code, **rec)
        return ops.bad(f"upload.error.{e.code}")
    audit.record("docker_stack.upload", "success", message=f"{info['kind']}, {info['files']} files", **rec)
    return ops.done(**info)


@bp.post("/api/stacks/<any(create,start,stop,restart,update,remove):op>")
def api_run(op: str):
    body = ops.json_body()
    action = f"docker_stack.{op}"
    res = ops.perform(action, body, target=str(body.get("name"))[:64])
    return ops.done(job=res["data"]["job"], kind=action)


@bp.post("/api/stacks/<name>/secret")
def api_secret(name: str):
    """사용자가 '비밀번호 보기'를 눌렀을 때만. 누가 봤는지 기록하고 값은 기록하지 않는다."""
    return ops.done(ops.perform("docker_stack.secret", {"name": name}, target=name))
