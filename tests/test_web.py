"""웹(dac/): 로그인 없이·위조로 할 수 없는 것부터, 그다음 정상 동작. 중개 서비스는 가짜 도커에 연결한다."""
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import _path

_TMP = tempfile.TemporaryDirectory()
os.environ["DAC_HOME"] = os.path.join(_TMP.name, "home")
os.environ["DAC_AUDIT_SYSLOG"] = "0"

from broker import server  # noqa: E402
from dac.core import audit, auth, i18n, lockout, ops, sessions, totp  # noqa: E402
from dac.core.target import BrokerError  # noqa: E402
from dac.engine import actions  # noqa: E402
from dac.engine.dockerapi import Docker  # noqa: E402
from dac.modules.registry import MODULES  # noqa: E402
from dac.web import create_app  # noqa: E402
from fakedocker import FakeDocker  # noqa: E402
from fakehost import fake_host

PW = "test-password-123"
LOCAL = "http://127.0.0.1:5100"


def token(html):
    return re.search(r'name="csrf-token" content="([^"]+)"', html).group(1)


def set_cookie(c, name, value):
    """시험 클라이언트의 쿠키. Werkzeug 2.3 부터 방법이 다르다 (Ubuntu 24.04 의 Flask 3.0)."""
    if hasattr(c, "get_cookie"):
        c.set_cookie(name, value, domain="127.0.0.1")
    else:
        c.set_cookie("127.0.0.1", name, value)


def cookies(c):
    jar = c._cookies.values() if hasattr(c, "get_cookie") else c.cookie_jar
    return "; ".join(f"{getattr(x, 'key', None) or x.name}={x.value}" for x in jar)


class Base(unittest.TestCase):
    def setUp(self):
        for f in ("admins.json", "sessions.json", "audit.jsonl"):
            try:
                os.unlink(os.path.join(os.environ["DAC_HOME"], f))
            except FileNotFoundError:
                pass
        auth.set_password("admin", PW)
        lockout.reset()
        env = mock.patch.dict(os.environ, {"DAC_BROKER_SOCK": os.path.join(_TMP.name, "none.sock")})
        env.start()
        self.addCleanup(env.stop)
        self.app = create_app({"TESTING": True})
        self.c = self.app.test_client()

    def get(self, path, c=None, **kw):
        return (c or self.c).get(path, base_url=LOCAL, **kw)

    def login(self, c=None, user="admin", pw=PW):
        c = c or self.c
        return c.post("/login", base_url=LOCAL, data={
            "username": user, "password": pw, "csrf_token": token(self.get("/login", c).get_data(as_text=True))})

    def send(self, method, path, body=None, c=None, csrf=True):
        c = c or self.c
        h = {"X-CSRF-Token": token(self.get("/", c).get_data(as_text=True))} if csrf else {}
        return c.open(path, base_url=LOCAL, method=method, json=body or {}, headers=h)

    def start_broker(self):
        d = tempfile.TemporaryDirectory()
        fake = FakeDocker(os.path.join(d.name, "docker.sock")).start()
        srv = server.BrokerServer(os.path.join(d.name, "b.sock"), allowed_uids=[os.getuid()], docker=Docker(fake.path),
                                  settings={"stacks_dir": d.name}, host=fake_host(d.name, fake.path), journal=server.Journal(stream=None))
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        os.environ["DAC_BROKER_SOCK"] = srv.server_address

        def stop():
            srv.shutdown()
            srv.server_close()
            fake.stop()
            d.cleanup()
        self.addCleanup(stop)
        return srv


class DenyWithoutLogin(Base):
    def test_every_route_needs_login(self):
        public = {"auth.login", "i18n.set_lang", "static"}
        seen = 0
        for rule in self.app.url_map.iter_rules():
            if rule.endpoint in public:
                continue
            path = re.sub(r"<[^>]+>", "x", rule.rule)
            for m in rule.methods - {"HEAD", "OPTIONS"}:
                with self.subTest(path=path, m=m):
                    r = self.c.open(path, base_url=LOCAL, method=m)
                    if m == "GET":
                        self.assertIn(r.status_code, (302, 401))
                        self.assertTrue(r.status_code == 401 or "/login" in r.headers["Location"])
                    else:
                        self.assertEqual(r.status_code, 400)   # CSRF 에서 먼저 막힘
                    seen += 1
        self.assertGreater(seen, 15)

    def test_foreign_host_name(self):
        for host in ("evil.example", "127.0.0.1.evil.example", "192.168.0.10:5100"):
            with self.subTest(host=host):
                self.assertEqual(self.c.get("/login", headers={"Host": host}).status_code, 400)
        with self.app.test_request_context("/"):   # 시험 클라이언트는 깨진 주소를 보내지 못한다
            with mock.patch("dac.core.auth.request", mock.Mock(host="[bad")):
                self.assertFalse(auth._host_ok())
        for host in ("127.0.0.1:5100", "localhost:15100", "[::1]:5100"):
            self.assertEqual(self.c.get("/login", headers={"Host": host}).status_code, 200)

    def test_csrf(self):
        self.login()
        self.assertEqual(self.send("POST", "/api/admins", csrf=False).get_json()["code"], "error.csrf")
        r = self.c.post("/api/admins", base_url=LOCAL, json={}, headers={"X-CSRF-Token": "가"})
        self.assertEqual(r.status_code, 400)

    def test_forged_login_form(self):
        r = self.c.post("/login", base_url=LOCAL, data={"username": "admin", "password": PW},
                        headers={"Origin": "http://evil.example", "Sec-Fetch-Site": "cross-site"})
        self.assertEqual(r.status_code, 400)

    def test_lockout_and_password_never_logged(self):
        for _ in range(5):
            self.assertEqual(self.login(pw="wrong-password-9").status_code, 401)
        self.login(user="my-secret-typed-as-name", pw="wrong-password-9")
        self.assertEqual(self.login().status_code, 401)   # 맞는 비밀번호도 잠금 중에는 거부
        text = json.dumps(audit.entries())
        for secret in ("wrong-password-9", PW, "my-secret-typed-as-name"):
            self.assertNotIn(secret, text)
        self.assertEqual(audit.entries()[-1]["message"], "locked")

    def test_open_redirect(self):
        for nxt in ("//evil.example", "https://evil.example", "/\\evil.example"):
            r = self.c.post(f"/login?next={nxt}", base_url=LOCAL, data={
                "username": "admin", "password": PW, "csrf_token": token(self.get("/login").get_data(as_text=True))})
            self.assertNotIn("evil", r.headers["Location"])
            self.c = self.app.test_client()

    def test_otp_needed(self):
        secret = totp.new_secret()
        totp.enroll("admin", secret, totp.code_at(secret, time.time() - 30))
        self.assertIn("otp", self.login().get_data(as_text=True))
        self.assertEqual(self.get("/api/overview").status_code, 401)
        form = {"stage": "otp", "csrf_token": token(self.get("/login").get_data(as_text=True))}
        self.assertEqual(self.c.post("/login", base_url=LOCAL, data={**form, "otp": "000000x"}).status_code, 401)
        r = self.c.post("/login", base_url=LOCAL, data={**form, "otp": totp.code_at(secret)})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.get("/api/overview").status_code, 200)


class DenyStaleSession(Base):
    def test_revoked_deleted_and_expired(self):
        self.login()
        sessions.remove_others(None)
        self.assertEqual(self.get("/api/overview").status_code, 401)
        auth.set_password("second", PW)
        self.login(user="second")
        auth.delete_admin("second")
        self.assertEqual(self.get("/api/overview").status_code, 401)
        for ahead in (auth.IDLE_TIMEOUT + 5, auth.MAX_AGE + 5):
            c = self.app.test_client()
            self.login(c)
            now = time.time()
            with mock.patch("dac.core.auth.time.time", return_value=now + ahead):
                self.assertEqual(self.get("/api/overview", c).status_code, 401)


    def test_background_tab_does_not_keep_the_login_alive(self):
        self.login()
        now, bg = time.time(), {"X-DAC-Background": "1"}
        ask = lambda at: mock.patch("dac.core.auth.time.time", return_value=now + at)   # noqa: E731
        for at, h, want in ((1000, bg, 200), (auth.IDLE_TIMEOUT - 5, bg, 200), (auth.IDLE_TIMEOUT + 5, bg, 401)):
            with ask(at):
                self.assertEqual(self.c.get("/api/overview", base_url=LOCAL, headers=h).status_code, want, at)
        self.login()
        for at, h, want in ((1000, {}, 200), (auth.IDLE_TIMEOUT + 500, bg, 200)):   # 직접 쓰면 늘어난다
            with ask(at):
                self.assertEqual(self.c.get("/api/overview", base_url=LOCAL, headers=h).status_code, want, at)


class DenyAdminChanges(Base):
    def test_needs_my_password(self):
        self.login()
        for method, path, body in (("POST", "/api/admins", {"username": "eve", "password": PW}),
                                   ("POST", "/api/account/totp/begin", {}),
                                   ("POST", "/api/account/password", {"password": "new-password-123"})):
            self.assertEqual(self.send(method, path, {**body, "my_password": "bad"}).get_json()["code"], "admins.bad_my_password")
        self.assertEqual(list(auth.load_admins()), ["admin"])

    def test_cannot_delete_self(self):
        self.login()
        r = self.send("DELETE", "/api/admins/admin", {"confirm": "admin", "my_password": PW})
        self.assertEqual(r.get_json()["code"], "admins.not_self")


class DenyThroughOps(Base):
    """웹에서 보낸 금지 설정과 모르는 작업이 거부되고, 웹과 중개 서비스 양쪽에 남는다 (1단계 완료 기준)."""

    def test_denied_and_recorded_on_both_sides(self):
        srv = self.start_broker()
        cfg = {"name": "x", "services": {"web": {"image": "a:1", "privileged": True, "environment": {"P": "s3cr3t"}}}}
        for action, params, code in (("docker_stack.check", {"name": "x", "config": cfg}, "policy_denied"),
                                     ("docker_api.raw", {"path": "/containers"}, "unknown_action")):
            with self.app.test_request_context("/", base_url=LOCAL, environ_base={"REMOTE_ADDR": "127.0.0.1"}):
                from flask import session
                session["user"] = "admin"
                with self.assertRaises(BrokerError) as e:
                    ops.perform(action, params, target="x", audit_params={"name": "x"})
                body, status = ops.broker_error(e.exception)
            self.assertEqual((e.exception.code, status, body.get_json()["ok"]), (code, 403, False))
            for rec in (audit.entries()[-1], srv.journal.entries[-1]):
                self.assertEqual((rec["action"], rec["result"], rec["user"]), (action, "denied", "admin"))
                self.assertNotIn("s3cr3t", json.dumps(rec))

    def test_audit_fields_match_broker_journal(self):
        srv = self.start_broker()
        self.login()
        srv.journal.record(action="a.b", result="denied", uid=os.getuid(), pid=1)
        self.assertEqual(set(srv.journal.entries[-1]), set(audit.entries()[-1]))


# ---------------- 정상 동작 ----------------
class Pages(Base):
    def test_pages_and_headers(self):
        self.login()
        for path in ("/", *(m.path for m in MODULES), "/admins", "/sessions"):
            for lang in i18n.LANGS:
                set_cookie(self.c, "dac_lang", lang)
                r = self.get(path)
                html = r.get_data(as_text=True)
                self.assertEqual(r.status_code, 200, path)
                self.assertNotRegex(html.split('id="i18n-data"')[0], r">\s*(module|services|audit|admins|sessions|common|nav|menu)\.[a-z_.]+\s*<")
                self.assertNotRegex(html, r"<script>|<style|\sstyle=|\son[a-z]+=")   # CSP: 인라인 금지
        self.assertIn("script-src 'self'", r.headers["Content-Security-Policy"])
        self.assertNotIn("unsafe", r.headers["Content-Security-Policy"])

    def test_cookie(self):
        cookie = self.login().headers["Set-Cookie"]
        for part in ("dac_session=", "HttpOnly", "SameSite=Strict"):
            self.assertIn(part, cookie)

    def test_api_error_shape(self):
        self.login()
        r = self.get("/api/nope")
        self.assertEqual((r.status_code, r.get_json()["ok"], r.get_json()["code"]), (404, False, "error.404"))

    def test_overview_states(self):
        self.login()
        self.assertEqual(self.get("/api/overview").get_json()["data"], {"state": "broker_down", "view": None})
        srv = self.start_broker()
        d = self.get("/api/overview").get_json()["data"]
        self.assertEqual((d["state"], [c["name"] for c in d["containers"]]), ("ready", ["priv1", "tty1", "web1"]))
        srv.docker.sock = "/nonexistent.sock"   # 도커가 멈춤
        self.assertIn(self.get("/api/overview").get_json()["data"]["state"], ("docker_stopped", "docker_missing"))

    def test_unknown_server_is_refused(self):
        """모르는 서버를 지금 서버로 대신하지 않는다."""
        srv = self.start_broker()
        self.login()
        self.assertEqual(self.get("/api/servers").get_json()["data"]["servers"][0]["id"], "local")
        self.assertEqual(self.get("/api/overview?server=local").status_code, 200)
        n = len(srv.journal.entries)
        for name in ("nope", "", "../local"):
            self.assertEqual(self.get(f"/api/overview?server={name}").status_code, 404)
            self.assertEqual(self.send("POST", f"/api/containers/web1/stop?server={name}").status_code, 404)
        self.assertEqual(len(srv.journal.entries), n)

    def test_only_static_files_are_kept_by_the_browser(self):
        self.login()
        for p in ("/", "/api/servers", "/nodes"):
            self.assertEqual(self.get(p).headers["Cache-Control"], "no-store", p)
        r = self.get("/static/js/common.js")
        self.assertEqual((r.headers["Cache-Control"], r.headers.get("Vary"), r.headers.get("Set-Cookie")), ("no-cache", None, None))   # 쿠키마다 따로 받지 않게
        self.assertEqual(self.get("/static/js/common.js", headers={"If-Modified-Since": r.headers["Last-Modified"]}).status_code, 304)

    def test_four_menus(self):
        self.login()
        for path, tabs in (("/", 0), ("/images", 5), ("/engine", 3), ("/audit", 0)):
            html = self.get(path).get_data(as_text=True)
            nav = html.split('class="mainnav"')[1].split("</nav>")[0]
            self.assertEqual((nav.count("<a "), nav.count("aria-current")), (4, 1), path)
            self.assertEqual(html.split('class="tabs"')[1].split("</nav>")[0].count("<a ") if tabs else html.count('class="tabs"'), tabs, path)

    def csrf(self):
        import re
        return re.search(r'name="csrf_token" value="([^"]+)"', self.get("/").get_data(as_text=True))[1]

    def test_body_limit(self):
        self.login()
        r = self.c.post("/api/stacks/stop", data=b"0" * (2 * 1024 * 1024), headers={"X-CSRF-Token": self.csrf()}, base_url="http://127.0.0.1")
        self.assertEqual(r.status_code, 413)

    def test_removed_addresses(self):
        self.login()
        for m, p in (("GET", "/create"), ("GET", "/api/create"), ("POST", "/api/uploads"), ("POST", "/api/stacks/create"), ("POST", "/api/stacks/update"), ("GET", "/dashboard"), ("GET", "/topology"), ("GET", "/api/problems"), ("GET", "/api/security")):
            self.assertIn(self.send(m, p, {}).status_code if m == "POST" else self.get(p).status_code, (404, 405), p)

    def test_admin_and_totp_flow(self):
        self.login()
        self.assertEqual(self.send("POST", "/api/admins", {"username": "kim", "password": PW, "my_password": PW}).status_code, 200)
        self.assertEqual(self.send("DELETE", "/api/admins/kim", {"confirm": "kim", "my_password": PW}).status_code, 200)
        r = self.send("POST", "/api/account/totp/begin", {"my_password": PW}).get_json()
        self.assertEqual(self.send("POST", "/api/account/totp/confirm", {"code": "1"}).get_json()["code"], "totp.bad_code")
        done = self.send("POST", "/api/account/totp/confirm", {"code": totp.code_at(r["secret"])}).get_json()
        self.assertEqual(len(done["codes"]), 10)
        self.assertNotIn(r["secret"], json.dumps(audit.entries()))
        off = self.send("POST", "/api/account/totp/disable", {"my_password": PW, "code": done["codes"][0]})
        self.assertEqual(off.status_code, 200)
        self.assertFalse(totp.enabled("admin"))

    def test_audit_api(self):
        self.login()
        for path in ("/api/audit", "/api/audit/summary", "/api/audit/facets", "/api/audit/export?format=csv"):
            self.assertEqual(self.get(path).status_code, 200, path)
        self.assertEqual(self.get("/api/audit?since=bad").status_code, 400)


class Texts(unittest.TestCase):
    def test_same_keys_and_placeholders(self):
        ko, en = i18n.CATALOGS["ko"], i18n.CATALOGS["en"]
        self.assertEqual(set(ko), set(en))
        for k in ko:
            self.assertEqual(set(re.findall(r"\{(\w+)\}", ko[k])), set(re.findall(r"\{(\w+)\}", en[k])), k)

    def test_used_keys_exist(self):
        ko = i18n.CATALOGS["ko"]
        missing = set()
        for root, _, files in os.walk(os.path.join(_path.ROOT, "dac")):
            for f in files:
                if f.endswith((".py", ".js", ".html")):
                    text = open(os.path.join(root, f), encoding="utf-8").read()
                    for k in re.findall(r"""\b(?:t|bad)\(\s*["']([a-z_]+\.[a-z0-9_.]*[a-z0-9_])["']\s*[,)]""", text):
                        if k not in ko:
                            missing.add((f, k))
                    if f.endswith(".js"):   # t(조건 ? "a.b" : "c.d") 처럼 바로 적지 않은 것도 찾는다
                        for k in re.findall(r"""["'`]([a-z_]+\.[a-z0-9_.]*[a-z0-9_])["'`]""", text):
                            if k.split(".")[0] in {x.split(".")[0] for x in ko} and k not in ko:
                                missing.add((f, k))
        self.assertEqual(missing, set())
        for m in MODULES:
            for k in (f"module.{m.id}.name", f"module.{m.id}.desc"):
                self.assertIn(k, ko)
        for a in actions.REGISTRY:
            self.assertIn(f"audit.module.{audit.module_of(a)}", ko)
        self.assertEqual([c for c in ops.STATUS if f"broker.{c}" not in ko and f"job.error.{c}" not in ko], [])


class Deploy(unittest.TestCase):
    def read(self, name):
        with open(os.path.join(_path.ROOT, "deploy", name), encoding="utf-8") as f:
            return f.read()

    def test_web_unit_has_no_privileges(self):
        u = self.read("dac-web.service")
        for line in ("User=dac", "NoNewPrivileges=yes", "CapabilityBoundingSet=\n", "InaccessiblePaths=-/run/docker.sock"):
            self.assertIn(line, u)
        self.assertNotIn("SupplementaryGroups", u)

    def test_scripts_never_touch_docker_data(self):
        for name in ("install.sh", "uninstall.sh", "dac"):
            code = "\n".join(ln for ln in self.read(name).splitlines() if not ln.lstrip().startswith("#"))
            self.assertNotRegex(code, r"docker (rm|volume|system|compose)|rm -rf[^\n]*(/srv|/var/lib/docker)|usermod")

    def test_scripts_parse_and_reject_bad_arguments(self):
        for name in ("install.sh", "uninstall.sh", "dac"):
            path = os.path.join(_path.ROOT, "deploy", name)
            self.assertEqual(subprocess.run(["sh", "-n", path]).returncode, 0)
        if os.getuid() != 0:   # 일반 계정에서는 아무것도 바꾸지 않고 멈춘다
            for args in (["install.sh"], ["install.sh", "--port", "80"], ["install.sh", "--x"], ["install.sh", "--node", "ssh-rsa AAAA"], ["install.sh", "--node", "command=\"x\" ssh-ed25519 " + "A" * 68], ["install.sh", "--node", "ssh-ed25519 " + "A" * 68 + "\nssh-ed25519 " + "B" * 68], ["install.sh", "--read-only"], ["dac", "node", "off"], ["uninstall.sh"], ["dac", "restart"]):
                r = subprocess.run(["sh", os.path.join(_path.ROOT, "deploy", args[0]), *args[1:]], capture_output=True, text=True)
                self.assertEqual(r.returncode, 1, args)

    def test_node_key_gives_only_the_relay(self):
        text = self.read("install.sh")
        self.assertIn(r'restrict,command=\"/usr/bin/python3 -I -S $APP/broker/relay.py\" %s', text)
        self.assertIn("--allow-user dac --allow-node dac-node", self.read("dac-broker.service"))
        code = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))
        self.assertNotRegex(code, r">+ *\"?/etc/ssh|sed -i[^\n]*sshd|visudo|sudoers")      # 노드의 SSH 설정은 바꾸지 않는다

    def test_app_binds_loopback_only(self):
        with open(os.path.join(_path.ROOT, "app.py"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn('host="127.0.0.1"', text)
        self.assertNotIn("DAC_HOST", text)


if __name__ == "__main__":
    unittest.main()
