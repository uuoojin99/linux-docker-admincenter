"""Audit 모듈 - 감사 로그 조회·필터·요약·내보내기. 기록 삭제·수정 기능 없음."""
import json
from datetime import datetime

from flask import Blueprint, Response, jsonify, render_template, request

from dac.core import audit, context, ops
from dac.core.auth import current_user

from . import service

bp = Blueprint("audit", __name__)


def _filters():
    return service.parse_filters(request.args)


@bp.get("/audit")
def page():
    return render_template("modules/audit.html", active_module="audit")


@bp.get("/api/audit")
def api_query():
    try:
        f = _filters()
        page_no, per = int(request.args.get("page") or 1), int(request.args.get("per_page") or 50)
    except ValueError as exc:
        return ops.bad(str(exc) if str(exc).startswith("audit.") else "audit.invalid_filter")
    return jsonify(audit.query(f, page=page_no, per_page=per))


@bp.get("/api/audit/summary")
def api_summary():
    try:
        f = _filters()
    except ValueError as exc:
        return ops.bad(str(exc))
    return jsonify(audit.summary(f))


@bp.get("/api/audit/facets")
def api_facets():
    return jsonify(audit.facets())


@bp.get("/api/audit/export")
def api_export():
    fmt = request.args.get("format") or "csv"
    if fmt not in ("csv", "json"):
        return ops.bad("audit.invalid_format")
    try:
        f = _filters()
    except ValueError as exc:
        return ops.bad(str(exc))
    rows = audit.export_rows(f)
    params = {k: request.args.get(k) for k in ("days", "since", "until", *service.FILTER_KEYS) if request.args.get(k)}
    audit.record("audit.export", "success", user=current_user(), source=context.source(),
                 target=fmt, params=params or None, message=f"{len(rows)} entries")
    name = f"dac-audit-{datetime.now():%Y%m%d-%H%M%S}.{fmt}"
    if fmt == "csv":
        body, mime = "﻿" + audit.export_csv(rows), "text/csv; charset=utf-8"  # BOM: 엑셀에서 한글이 깨지지 않게
    else:
        body, mime = json.dumps(rows, ensure_ascii=False, indent=1), "application/json; charset=utf-8"
    return Response(body, mimetype=mime.split(";")[0], headers={
        "Content-Type": mime, "Content-Disposition": f'attachment; filename="{name}"'})
