"""인증·세션·CSRF. LAC lac/core/auth.py 에서 가져왔다 (외부 입구·Tailscale 부분은 뺌).

- 관리자 계정: DAC_HOME/admins.json (0600), 비밀번호는 Werkzeug PBKDF2 해시만 저장.
  첫 계정은 서버 터미널에서만 만든다 (sudo dac passwd <이름>). 웹에서 만들게 하면 먼저 접속한 사람이 가로챌 수 있다.
- 세션: HttpOnly, SameSite=Strict, 절대 만료 8시간, 유휴 30분. 서버 목록(sessions.py)에서 지우면 그 기기는 로그아웃된다.
- CSRF: GET/HEAD/OPTIONS 외 모든 요청에 세션 토큰 필요 (폼 csrf_token 또는 X-CSRF-Token 헤더).
- Host 검사: 127.0.0.1·localhost 가 아닌 이름으로 온 요청은 거부한다 (DNS 리바인딩 방지).
- 로그인 실패 5회 → 해당 IP 5분 잠금 (lockout.py). 성공·실패·잠금은 감사 기록에 남긴다 (비밀번호 제외).
- 2단계 인증(totp.py)을 등록한 계정은 비밀번호 다음에 OTP(또는 복구 코드)를 입력해야 한다.
"""
from __future__ import annotations

import fcntl
import hmac
import json
import os
import re
import secrets
import time
from datetime import datetime
from urllib.parse import urlsplit

from flask import Blueprint, abort, jsonify, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from . import audit, lockout, sessions, totp
from .config import admin_hint, dac_home, write_private
from .i18n import safe_next, t
from .lockout import LOCK_SECONDS

bp = Blueprint("auth", __name__)

USERNAME_RE = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
MIN_PASSWORD_LEN = 8
IDLE_TIMEOUT = 30 * 60
MAX_AGE = 8 * 3600
OTP_PENDING_SECONDS = 5 * 60           # 비밀번호 확인 뒤 OTP 를 입력할 수 있는 시간
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
PUBLIC_ENDPOINTS = {"auth.login", "i18n.set_lang", "static"}
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1"}

_DUMMY_HASH = generate_password_hash("dac-dummy-password")


# ---------------------------------------------------------------- 계정 저장소
def _store_path():
    return dac_home() / "admins.json"


def load_admins() -> dict:
    p = _store_path()
    if not p.exists():
        return {}
    return json.loads(p.read_text(encoding="utf-8")).get("admins", {})


def has_admin() -> bool:
    return bool(load_admins())


class _admins_lock:
    """계정 저장소 읽기-고치기-쓰기를 직렬화 (웹·CLI 가 함께 고칠 수 있음: OTP 사용 단계·복구 코드)."""

    def __enter__(self):
        fd = os.open(dac_home() / ".admins.lock", os.O_WRONLY | os.O_CREAT, 0o600)
        self.f = os.fdopen(fd, "w")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()


def _modify(fn) -> None:
    with _admins_lock():
        admins = load_admins()
        fn(admins)
        write_private(_store_path(), json.dumps({"admins": admins}, ensure_ascii=False, indent=2))


def update_admin(username: str, fn) -> None:
    """fn(계정 항목) 으로 한 계정을 고쳐 저장한다. 없는 계정이면 ValueError."""
    def change(admins: dict) -> None:
        if username not in admins:
            raise ValueError("auth.no_such_admin")
        fn(admins[username])
    _modify(change)


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def set_password(username: str, password: str, *, create: bool | None = None) -> None:
    """비밀번호 저장. create=True 면 새 계정만(있으면 auth.admin_exists), False 면 있는 계정만, None 이면 둘 다."""
    if not USERNAME_RE.fullmatch(username):
        raise ValueError("auth.invalid_username")
    if len(password) < MIN_PASSWORD_LEN:
        raise ValueError("auth.password_too_short")
    now = _now_iso()
    pw_hash = generate_password_hash(password)

    def change(admins: dict) -> None:
        if create is True and username in admins:
            raise ValueError("auth.admin_exists")
        if create is False and username not in admins:
            raise ValueError("auth.no_such_admin")
        entry = admins.get(username, {"created": now})
        entry["password_hash"] = pw_hash
        entry["updated"] = now
        admins[username] = entry
    _modify(change)


def delete_admin(username: str) -> None:
    """계정 삭제. 마지막 계정은 지우지 않는다 (아무도 로그인할 수 없게 됨)."""
    def change(admins: dict) -> None:
        if username not in admins:
            raise ValueError("auth.no_such_admin")
        if len(admins) <= 1:
            raise ValueError("admins.last_admin")
        admins.pop(username)
    _modify(change)


def note_login(username: str) -> None:
    """마지막 로그인 시각 (관리자 계정 화면 표시용). 실패해도 로그인은 막지 않는다."""
    try:
        update_admin(username, lambda e: e.__setitem__("last_login", _now_iso()))
    except (OSError, ValueError):
        pass


def verify(username: str, password: str) -> bool:
    entry = load_admins().get(username)
    # 계정이 없어도 해시 비교를 수행해 응답 시간으로 계정 존재 여부가 드러나지 않게 함
    ok = check_password_hash(entry["password_hash"] if entry else _DUMMY_HASH, password)
    return bool(entry) and ok


# ---------------------------------------------------------------- 세션/CSRF
def current_user() -> str | None:
    return session.get("user")


def csrf_token() -> str:
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


def _is_api() -> bool:
    return request.path.startswith("/api/")


def client_ip() -> str:
    return request.remote_addr or "-"


def _api_error(key: str, status: int):
    return jsonify(ok=False, code=key, detail=None, error=t(key)), status


def _same_origin_post() -> bool:
    """브라우저가 붙인 출처 정보로 이 사이트 화면에서 보낸 제출인지 (둘 중 하나라도 다른 곳이면 False)."""
    site = request.headers.get("Sec-Fetch-Site")
    origin = request.headers.get("Origin")
    if site is not None and site != "same-origin":
        return False
    if origin is None or origin == "null":
        return site == "same-origin"
    return urlsplit(origin).netloc == request.host


def _host_ok() -> bool:
    try:
        return urlsplit("//" + request.host).hostname in ALLOWED_HOSTS
    except ValueError:
        return False


def _check_session(now: float) -> None:
    """만료·강제 로그아웃·삭제된 계정의 세션을 지운다."""
    user, sid = current_user(), session.get("sid")
    if not user:
        if session.get("otp_pending") and now - session["otp_pending"].get("at", 0) > OTP_PENDING_SECONDS:
            session.pop("otp_pending", None)
        return
    if not sessions.valid(sid, user) or user not in load_admins():
        session.clear()
        audit.record("auth.session_expired", "denied", user=user, source=client_ip(), message="revoked")
    elif now - session.get("last_seen", 0) > IDLE_TIMEOUT or now - session.get("login_at", 0) > MAX_AGE:
        session.clear()
        sessions.remove(sid)
        audit.record("auth.session_expired", "success", user=user, source=client_ip())
    elif request.headers.get("X-DAC-Background") != "1":   # 가려진 탭이 스스로 읽는 것은 쓰는 것으로 치지 않는다
        session["last_seen"] = now
        sessions.touch(sid, now)


def guard():
    """app.before_request 로 등록: Host, 세션 만료, CSRF, 로그인 검사."""
    if not _host_ok():
        return "Bad host", 400, {"Content-Type": "text/plain; charset=utf-8"}
    if request.endpoint == "static":   # 누구나 볼 수 있는 화면 코드. 세션을 읽으면 쿠키마다 따로 저장된다
        return None
    _check_session(time.time())

    if request.method == "POST" and request.endpoint == "auth.login" and current_user():
        # 같은 로그인 양식이 두 번 제출된 경우: 앞의 제출로 이미 로그인됐으므로 가려던 곳으로 보낸다.
        return redirect(safe_next(request.args.get("next")))
    if request.method not in SAFE_METHODS:
        sent = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token", "")
        expected = session.get("csrf", "")
        if not expected or not hmac.compare_digest(sent.encode(), expected.encode()):
            if _is_api():
                return _api_error("error.csrf", 400)
            if request.endpoint != "auth.login":
                abort(400, description=t("error.csrf"))
            if not _same_origin_post():   # 다른 사이트의 위조 제출. 같은 화면의 이중 제출은 받아들인다
                session.pop("otp_pending", None)
                csrf_token()
                return _render_login(t("auth.csrf_retry"), status=400)
            csrf_token()

    if request.endpoint in PUBLIC_ENDPOINTS or current_user():
        return None
    if _is_api():
        return _api_error("error.401", 401)
    return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))


# ---------------------------------------------------------------- 라우트
def _finish_login(username: str, ip: str, method: str | None = None):
    lockout.clear(f"web:{ip}")
    session.clear()
    session.permanent = True
    session["user"] = username
    session["login_at"] = session["last_seen"] = time.time()
    session["sid"] = sessions.create(username, "local", ip, None, sessions.client_ua())
    note_login(username)
    csrf_token()
    audit.record("auth.login", "success", user=username, source=ip, message=method)
    return redirect(safe_next(request.args.get("next")))


def _render_login(error=None, stage="password", status=200):
    return render_template("login.html", error=error, has_admin=has_admin(), admin_hint=admin_hint(), stage=stage,
                           next=safe_next(request.args.get("next"))), status


def _login_failed(username: str, ip: str, message: str | None, error: str, stage: str = "password"):
    lockout.fail(f"web:{ip}")
    # 이름 칸에 비밀번호를 잘못 넣는 일이 있으므로, 있는 계정일 때만 이름을 남긴다
    audit.record("auth.login", "failure", user=username if username in load_admins() else None, source=ip, message=message)
    return _render_login(error, stage=stage, status=401)


@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        if current_user():
            return redirect(safe_next(request.args.get("next")))
        if request.args.get("restart"):
            session.pop("otp_pending", None)
        return _render_login(stage="otp" if session.get("otp_pending") else "password")

    ip = client_ip()
    if lockout.locked(f"web:{ip}"):
        session.pop("otp_pending", None)
        audit.record("auth.login", "denied", source=ip, message="locked")
        return _render_login(t("auth.locked", minutes=LOCK_SECONDS // 60), status=401)

    if request.form.get("stage") == "otp":
        pending = session.get("otp_pending")
        if not pending:
            return _render_login(t("auth.otp_expired"), status=401)
        username = pending.get("user")
        method = totp.verify(username, request.form.get("otp", "")[:16]) if username in load_admins() else None
        if method:
            return _finish_login(username, ip, method)
        return _login_failed(username, ip, "otp", t("auth.otp_failed"), stage="otp")

    username = request.form.get("username", "").strip()
    session.pop("otp_pending", None)
    if not verify(username, request.form.get("password", "")):
        return _login_failed(username, ip, None, t("auth.failed"))
    if not totp.enabled(username):
        return _finish_login(username, ip)
    session.clear()
    session["otp_pending"] = {"user": username, "at": time.time()}
    csrf_token()
    return _render_login(stage="otp")


@bp.post("/logout")
def logout():
    user = current_user()
    sessions.remove(session.get("sid"))
    session.clear()
    if user:
        audit.record("auth.logout", "success", user=user, source=client_ip())
    return redirect(url_for("auth.login"))
