"""DAC 웹 앱 (Flask).

계층
  화면   : dac/templates, dac/static
  요청   : dac/modules/<id>/__init__.py (라우트), service.py (업무 로직)
  보안   : dac/core/auth.py, audit.py, ops.py
  root   : broker/ → dac/engine. 이 프로세스는 도커 소켓에 닿지 않고 ops 로만 요청한다.
"""
from __future__ import annotations

import importlib
from datetime import timedelta

from flask import Flask, abort, jsonify, render_template, request
from flask.sessions import SecureCookieSessionInterface
from werkzeug.exceptions import HTTPException

from dac.core import admins, auth, i18n, nodes, ops, sessions
from dac.core.config import VERSION, secret_key
from dac.core.target import BrokerError
from dac.modules.registry import MODULES, nav

CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")


class _Sessions(SecureCookieSessionInterface):
    """화면 코드(static)에는 쿠키를 넣지 않는다. 넣으면 브라우저가 화면을 옮길 때마다 모두 다시 받는다."""

    def save_session(self, app, session, response):
        if request.endpoint != "static":
            super().save_session(app, session, response)


def create_app(config: dict | None = None) -> Flask:
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=secret_key(),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_NAME="dac_session",
        PERMANENT_SESSION_LIFETIME=timedelta(seconds=auth.MAX_AGE),
        MAX_CONTENT_LENGTH=1024 * 1024,
        JSON_AS_ASCII=False,
    )
    app.config.update(config or {})
    app.session_interface = _Sessions()
    for bp in (i18n.bp, auth.bp, sessions.bp, admins.bp):
        app.register_blueprint(bp)
    for m in MODULES:
        app.register_blueprint(importlib.import_module(f"dac.modules.{m.id}").bp)
    app.before_request(auth.guard)
    app.before_request(_known_server)
    app.register_error_handler(HTTPException, _http_error)
    app.register_error_handler(BrokerError, ops.broker_error)

    @app.context_processor
    def inject():
        lang = i18n.get_lang()
        return {"t": i18n.t, "lang": lang, "other_lang": "en" if lang == "ko" else "ko",
                "catalog": i18n.CATALOGS[lang], "csrf_token": auth.csrf_token, "current_user": auth.current_user(),
                "nav": nav, "version": VERSION, "demo": app.config.get("DEMO"), "server": request.args.get("server", "local"),
                "servers": ["local", *nodes.names()] if auth.current_user() else []}

    @app.after_request
    def security_headers(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "same-origin"
        # 화면 코드에는 개인 정보가 없다. 저장해 두고, 바뀌었는지만 묻게 한다 (바뀌지 않았으면 304)
        resp.headers["Cache-Control"] = "no-cache" if request.endpoint == "static" else "no-store"
        resp.headers["Content-Security-Policy"] = CSP
        return resp

    return app


def _known_server():
    """없는 서버의 화면을 이 서버의 화면으로 대신하지 않는다. /api/ 는 context.target() 이 거부한다."""
    name = request.args.get("server", "local")
    if not request.path.startswith("/api/") and name != "local" and auth.current_user() and name not in nodes.names():
        abort(404)


def _http_error(exc: HTTPException):
    if exc.code is not None and exc.code < 400:   # 주소 끝 / 이동 등
        return exc
    code = exc.code or 500
    key = f"error.{code}" if code in (400, 401, 403, 404, 405, 413) else "error.500"
    msg = i18n.t(key)
    if request.path.startswith("/api/"):
        return jsonify(ok=False, code=key, detail=None, error=msg), code
    return render_template("error.html", status=code, message=msg, detail=exc.description if code == 400 else ""), code
