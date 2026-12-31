"""볼륨과, 묶음의 볼륨에 든 파일. 백업과 복원은 backups 에 있다."""
import base64

from flask import Blueprint, abort, render_template, request

from dac.core import download, ops

bp = Blueprint("volumes", __name__)


@bp.get("/volumes")
def page():
    return render_template("modules/volumes.html", active_module="volumes")


@bp.get("/api/volumes")
def api_list():
    return ops.done(ops.query("docker_volume.list"))


@bp.get("/api/volumes/sizes")
def api_sizes():
    return ops.done(ops.query("docker_volume.sizes", timeout=90))


@bp.post("/api/volumes/<any(create,remove):op>")
def api_run(op: str):
    body = ops.json_body()
    return ops.done(ops.perform(f"docker_volume.{op}", body, target=str(body.get("volume") or body.get("name"))[:128]))


# ---------------- 볼륨의 파일. 내용은 조각으로 나눠 주고받는다. 기록에는 위치만 남긴다 ----------------
@bp.get("/api/stacks/<name>/folders")
def api_folders(name: str):
    return ops.done(ops.query("docker_volume.folders", {"name": name}))


@bp.get("/api/stacks/<name>/files")
def api_files(name: str):
    return ops.done(ops.query("docker_volume.files", {"name": name, "volume": request.args.get("volume"), "path": request.args.get("path", "")}, timeout=60))


@bp.post("/api/stacks/<name>/files/get")
def api_fetch(name: str):
    """받을 파일을 준비한다. 누가 무엇을 받았는지 여기서 기록한다."""
    body = {**ops.json_body(), "name": name}
    return ops.done(ops.perform("docker_volume.fetch", body, target=name, audit_params=_where(body)))


@bp.post("/api/stacks/<name>/files/begin")
def api_begin(name: str):
    body = {**ops.json_body(), "name": name}
    files = body.get("files") if isinstance(body.get("files"), list) else []
    return ops.done(ops.perform("docker_volume.begin", body, target=name, audit_params={**_where(body), "files": len(files), "first": str(files[0].get("path") if files and isinstance(files[0], dict) else "")[:200]}))


@bp.post("/api/stacks/<name>/files/put")
def api_put(name: str):
    body = {**ops.json_body(), "name": name}
    res = ops.perform("docker_volume.upload", body, target=name, audit_params={**_where(body), "replace": body.get("replace") is True})
    return ops.done(job=res["data"]["job"], kind="docker_volume.upload")


def _where(body):
    return {k: str(body.get(k) or "")[:200] for k in ("volume", "path")}


@bp.post("/api/transfer/<tid>/<int:n>")
def api_part(tid: str, n: int):
    """올리는 파일의 한 조각 (본문 그대로)"""
    offset = request.args.get("offset", "")
    if not offset.isdigit() or request.content_length is None:
        abort(400)
    if request.content_length > (request.max_content_length or 0):
        abort(413)
    data = base64.b64encode(request.get_data(cache=False)).decode()
    return ops.done(ops.guarded("docker_transfer.part", {"id": tid, "file": n, "offset": int(offset), "data": data}))


@bp.get("/api/transfer/<tid>")
def api_download(tid: str):
    return download.response(tid)


@bp.delete("/api/transfer/<tid>")
def api_cancel(tid: str):
    return ops.done(ops.guarded("docker_transfer.cancel", {"id": tid}))
