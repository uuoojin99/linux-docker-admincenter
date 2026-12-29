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

DENIED = {"policy_denied", "invalid_param", "unknown_action", "forbidden_peer", "bad_request", "request_too_large"}
STATUS = {"job_busy": 409, "job_not_found": 404, "broker_unavailable": 503, "docker_unavailable": 503, "busy": 503, "invalid_param": 400, "bad_request": 400,
          "request_too_large": 413, "policy_denied": 403, "unknown_action": 403, "forbidden_peer": 403}


def _actor() -> dict:
    return {"user": context.user(), "source": context.source()}


def perform(action: str, params: dict, *, target: str | None = None, audit_params: dict | None = None,
            timeout: int = 90) -> dict:
    """audit_params: 기록에 남길 값 (기본은 params). compose 설정처럼 비밀값이 들어갈 수 있으면 반드시 따로 준다."""
    tgt = context.target()
    logged = params if audit_params is None else audit_params
    rec = dict(host=tgt.name, target=target, params=logged, **context.who())
    try:
        res = tgt.call(action, params, actor=_actor(), timeout=timeout)
    except BrokerError as exc:
        codes = ""
        if exc.code == "policy_denied" and isinstance(exc.detail, list):   # 값 원문은 남기지 않는다
            codes = ": " + ",".join(sorted({str(v.get("code")) for v in exc.detail}))
        audit.record(action, "denied" if exc.code in DENIED else "failure", message=exc.code + codes, **rec)
        raise
    audit.record(action, "success", command=res.get("commands") or None, **rec)
    return res


def query(action: str, params: dict | None = None) -> dict:
    return context.target().call(action, params or {}, actor=_actor(), timeout=30)


def error_text(code: str) -> str:
    key = f"broker.{code}"
    msg = t(key)
    return msg if msg != key else t("broker.internal_error")


def broker_error(exc: BrokerError):
    """Flask 오류 처리기."""
    detail = exc.detail
    if exc.code == "policy_denied" and isinstance(detail, list):
        detail = [{**v, "text": t(f"policy.{v.get('code')}")} for v in detail]
    return jsonify(ok=False, code=exc.code, detail=detail, error=error_text(exc.code)), STATUS.get(exc.code, 500)


def json_body() -> dict:
    """요청 본문 JSON 객체. 아니면 400."""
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
