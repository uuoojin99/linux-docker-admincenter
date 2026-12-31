"""중개 서비스 호출의 단일 통로 (LAC lac/core/ops.py 와 같은 역할).

perform(): 바꾸는 작업과 정책 검사. 결과와 관계없이 감사 기록을 남긴다.
query()  : 화면이 자주 부르는 조회. 감사 기록을 남기지 않는다.
응답 형식: 성공 {"ok": true, "data", "commands"}, 실패 {"ok": false, "code", "detail"} (+ 화면용 문구 "error").
"""
from __future__ import annotations

from flask import abort, jsonify, request

from . import audit, context
from .i18n import t
from .target import BrokerError

DENIED = {"policy_denied", "invalid_param", "unknown_action", "forbidden_peer", "bad_request", "request_too_large", "node_readonly", "node_version", "node_auth", "node_host_key"}
STATUS = {"node_unreachable": 503, "ssh_missing": 503, "node_busy": 503, "node_auth": 502, "node_host_key": 502, "node_bad_response": 502, "node_readonly": 403, "node_version": 409, "node_exists": 409, "job_busy": 409, "server_not_found": 404, "job_not_found": 404, "container_not_found": 404, "image_not_found": 404, "container_running": 409, "not_broken": 409, "network_not_found": 404, "volume_not_found": 404,
          "network_system": 409, "stack_not_found": 404, "version_not_found": 404, "secret_not_found": 404, "alert_not_found": 404, "metrics_unavailable": 503, "network_in_use": 409, "volume_in_use": 409, "subnet_conflict": 409,
          "name_in_use": 409, "image_in_use": 409, "image_tag_exists": 409, "registry_error": 502, "registry_denied": 403, "registry_not_found": 404, "pull_login": 502, "pull_not_found": 502, "pull_limit": 502, "too_many_streams": 503,
          "file_not_found": 404, "transfer_not_found": 404, "transfer_busy": 503, "file_unsafe": 403, "file_bad_path": 400, "file_too_big": 413, "files_too_big": 413, "files_too_many": 413, "files_disk_low": 507, "volume_db_running": 409, "data_left": 409,
          "notify_url": 400, "notify_dns": 502, "notify_internal": 400, "notify_connect": 502, "notify_refused": 502,
          "backup_not_found": 404, "backup_broken": 409,
          "broker_unavailable": 503, "docker_unavailable": 503, "busy": 503, "invalid_param": 400, "bad_request": 400,
          "request_too_large": 413, "policy_denied": 403, "unknown_action": 403, "forbidden_peer": 403}


def actor() -> dict:
    return {"user": context.user(), "source": context.source()}


def perform(action: str, params: dict, *, target: str | None = None, audit_params: dict | None = None,
            timeout: int = 90) -> dict:
    """audit_params: 기록에 남길 값 (기본은 params). compose 설정처럼 비밀값이 들어갈 수 있으면 반드시 따로 준다."""
    tgt = context.target()
    logged = params if audit_params is None else audit_params
    rec = dict(host=tgt.name, target=target, params=logged, **context.who())
    try:
        tgt.check_writable()
        res = tgt.call(action, params, actor=actor(), timeout=timeout)
    except BrokerError as exc:
        codes = ""
        if exc.code == "policy_denied" and isinstance(exc.detail, list):   # 값 원문은 남기지 않는다
            codes = ": " + ",".join(sorted({str(v.get("code")) for v in exc.detail}))
        audit.record(action, "denied" if exc.code in DENIED else "failure", message=exc.code + codes, **rec)
        raise
    if isinstance(res.get("data"), dict) and res["data"].get("name"):   # 기록에는 ID 대신 이름을 남긴다
        rec["target"] = res["data"]["name"]
    job = res["data"].get("job") if isinstance(res.get("data"), dict) else None   # 결과가 아니라 요청이 성공한 것이다
    audit.record(action, "success", command=res.get("commands") or None, message=f"job requested: {job}" if job else None, **rec)
    return res


def guarded(action: str, params: dict, tgt=None, who: dict | None = None) -> dict:
    """파일의 조각처럼 자주 부르지만 조회는 아닌 것. 감사 기록은 시작할 때 perform() 이 남긴다."""
    tgt = tgt or context.target()
    tgt.check_writable()
    return tgt.call(action, params, actor=who or actor())


def query(action: str, params: dict | None = None, timeout: int = 30) -> dict:
    return context.target().call(action, params or {}, actor=actor(), timeout=timeout)


def error_text(code: str) -> str:
    for key in (f"broker.{code}", f"job.error.{code}"):   # 실행기의 결과를 기다려 바로 답하는 작업은 작업의 오류를 준다
        msg = t(key)
        if msg != key:
            return msg
    return t("broker.internal_error")


def broker_error(exc: BrokerError):
    """Flask 오류 처리기."""
    detail = exc.detail
    if exc.code == "policy_denied" and isinstance(detail, list):
        detail = [{**v, "text": t(f"policy.{v.get('code')}")} for v in detail]
    return jsonify(ok=False, code=exc.code, detail=detail, error=error_text(exc.code)), STATUS.get(exc.code, 500)


def json_body() -> dict:
    """요청 본문 JSON 객체. 아니면 400."""
    if (request.content_length or 0) > (request.max_content_length or 0):
        abort(413)
    data = request.get_json(silent=True)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        abort(400, description=t("error.400"))
    return data


def bad(key: str, status: int = 400, **kw):
    """입력 오류 응답 (번역된 문구)."""
    return jsonify(ok=False, code=key, detail=None, error=t(key, **kw)), status


def done(res: dict | None = None, **data):
    """성공 응답."""
    res = res or {}
    return jsonify(ok=True, data=data or res.get("data"), commands=res.get("commands", []))
