"""19-3단계: 밖으로 보내는 알림. 거부되어야 하는 주소부터. 밖으로는 접속하지 않는다."""
import json
import os
import socket
import stat
import threading
import unittest
from unittest import mock

import test_web
from dac.core import config, notify
from dac.core.target import BrokerError

URL = "https://hooks.example.com/services/T0/B0/s3cr3t-hook"
PUBLIC = "93.184.216.34"


def names(*ips):
    return mock.patch.object(notify.socket, "getaddrinfo", lambda *_a, **_k: [(0, 0, 0, "", (ip, 443)) for ip in ips])


class Base(test_web.Base):
    def setUp(self):
        super().setUp()
        notify.remove()
        self.addCleanup(notify.remove)
        self.login()

    def post(self, path, body=None):
        return self.c.post(path, base_url=test_web.LOCAL, json=body or {}, headers={"X-CSRF-Token": test_web.token(self.get("/").get_data(as_text=True))})


class Deny(Base):
    def test_only_https_names(self):
        for u in ("http://hooks.example.com/x", "https://127.0.0.1/x", "https://[::1]/x", "https://2130706433/x", "https://0x7f.1/x", "https://localhost/x", "https://a:b@example.com/x", "https://example.com@evil.com/x",
                  "https://example.com/x#a", "https://example.com/a b", "https://example.com/\r\nHost: a", "https://example.com:99999/", "https://예.com/x", "file:///etc/passwd", "https://", "", None, 1, "https://example.com\\@a.com/", "https://e.com/" + "a" * 2000):
            with self.subTest(u), self.assertRaises(BrokerError) as e:
                notify.parse(u)
            self.assertEqual(e.exception.code, "notify_url")

    def test_internal_addresses_after_the_name_is_resolved(self):
        for ip in ("127.0.0.1", "10.0.0.5", "172.17.0.1", "192.168.0.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "224.0.0.1", "255.255.255.255", "::1", "::", "fe80::1%eth0", "fc00::1", "::ffff:127.0.0.1", "::ffff:10.0.0.1", "64:ff9b::7f00:1", "2002:7f00:1::", "ff02::1"):
            with self.subTest(ip), names(ip), self.assertRaises(BrokerError) as e:
                notify.resolve("a.example.com", 443)
            self.assertEqual(e.exception.code, "notify_internal")
        with names(PUBLIC, "127.0.0.1"), self.assertRaises(BrokerError):   # 하나라도 내부면
            notify.resolve("a.example.com", 443)
        with names(PUBLIC, "2606:2800:220:1::1"):
            self.assertEqual(notify.resolve("a.example.com", 443), PUBLIC)

    def test_connects_to_the_address_that_was_checked(self):
        """확인한 뒤에 이름이 내부 주소로 바뀌어도 확인한 주소로 간다."""
        got = []
        with names(PUBLIC), mock.patch.object(notify.socket, "create_connection", lambda a, t: got.append(a) or (_ for _ in ()).throw(OSError())), self.assertRaises(BrokerError) as e:
            notify.send("json", URL, {})
        self.assertEqual((got, e.exception.code), ([(PUBLIC, 443)], "notify_connect"))

    def test_redirects_are_not_followed(self):
        asked = []

        class Conn:
            def __init__(self, host, port, ip):
                asked.append(host)

            def request(self, *a):
                pass

            def close(self):
                pass

            def getresponse(self):
                return mock.Mock(status=302)
        with names(PUBLIC), mock.patch.object(notify, "_Conn", Conn), self.assertRaises(BrokerError) as e:
            notify.send("json", URL, {})
        self.assertEqual((asked, e.exception.code, e.exception.detail), (["hooks.example.com"], "notify_refused", "302"))

    def test_certificate_is_checked(self):
        c = notify._Conn("a.example.com", 443, PUBLIC)._context
        self.assertEqual((c.check_hostname, c.verify_mode.name), (True, "CERT_REQUIRED"))

    def test_login_and_csrf(self):
        anon = self.app.test_client()
        self.assertEqual(anon.get("/api/notify", base_url=test_web.LOCAL).status_code, 401)
        for p in ("", "/test", "/remove"):
            self.assertEqual(self.c.post("/api/notify" + p, base_url=test_web.LOCAL, json={}).status_code, 400)

    def test_address_is_secret(self):
        with names(PUBLIC):
            r = self.post("/api/notify", {"kind": "slack", "url": URL})
        self.assertEqual(r.status_code, 200)
        path = config.dac_home() / "notify.json"
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        with names(PUBLIC), mock.patch.object(notify.socket, "create_connection", side_effect=OSError(URL)):
            bad = self.post("/api/notify/test", {"kind": "slack"})
        self.assertEqual((bad.status_code, bad.get_json()["code"]), (502, "notify_connect"))
        with open(config.dac_home() / "audit.jsonl") as f:
            log = f.read()
        for text in (r.get_data(as_text=True), bad.get_data(as_text=True), self.get("/api/notify").get_data(as_text=True), self.get("/servers").get_data(as_text=True), log):
            self.assertNotIn("s3cr3t-hook", text)
            self.assertNotIn("/services", text)
        self.assertEqual(self.get("/api/notify").get_json()["data"]["url"], "https://hooks.example.com/…")
        self.assertIn("docker_notify.save", log)

    def test_bad_settings_are_not_saved(self):
        for body in ({"kind": "mail", "url": URL}, {"kind": "slack", "url": "http://a.com/x"}, {"kind": "slack"}):
            self.assertEqual(self.post("/api/notify", body).status_code, 400, body)
        with names("127.0.0.1"):
            self.assertEqual(self.post("/api/notify", {"kind": "slack", "url": URL}).get_json()["code"], "notify_internal")
        self.assertFalse(self.get("/api/notify").get_json()["data"]["on"])


class Watch(Base):
    def setUp(self):
        super().setUp()
        with names(PUBLIC):
            notify.save("json", URL, "ko")
        self.alerts, self.sent, self.fail = {"local": []}, [], None
        test = self

        class Tgt:
            def __init__(self, name):
                self.name = name

            def call(self, action, params, *, actor=None, timeout=90):
                test.assertEqual((action, params), ("docker_metric.now", {}))   # 조회만 한다
                if test.alerts[self.name] is None:
                    raise BrokerError("node_unreachable")
                return {"data": {"alerts": test.alerts[self.name]}}

        def send(kind, url, body):
            if test.fail:
                raise BrokerError(test.fail)
            test.sent.append([(e["server"], e["code"], e["name"], e["state"]) for e in body["events"]])
        for p in (mock.patch.object(notify, "send", send), mock.patch.object(notify, "LOCAL_TARGET", Tgt("local")), mock.patch.object(notify.nodes, "names", lambda: [n for n in self.alerts if n != "local"]),
                  mock.patch.object(notify.nodes, "get", Tgt)):
            p.start()
            self.addCleanup(p.stop)
        self.w, self.t = notify.Watcher(), 1000

    def on(self, code="crashed", name="api", started=5, **kw):
        return {"id": 1, "code": code, "name": name, "started": started, "ended": None, "acked": 0, **kw}

    def tick(self, after=60, w=None):
        self.t += after
        self.sent.clear()
        (w or self.w).tick(self.t)
        return self.sent[0] if self.sent else None

    def test_once_when_it_starts_and_once_when_it_ends(self):
        self.assertIsNone(self.tick())
        self.alerts["local"] = [self.on()]
        self.assertEqual(self.tick(), [("local", "crashed", "api", "firing")])
        self.assertIsNone(self.tick())
        self.assertIsNone(self.tick(w=notify.Watcher()))   # DAC 를 다시 켜도 또 보내지 않는다
        self.alerts["local"] = [self.on(ended=9)]
        self.assertEqual(self.tick(), [("local", "crashed", "api", "resolved")])
        self.assertIsNone(self.tick())
        self.alerts["local"] = [self.on(started=50)]
        self.assertEqual(self.tick(), [("local", "crashed", "api", "firing")])
        self.alerts["local"] = [self.on(started=90)]   # 살펴보는 사이에 풀렸다가 다시 생겼다
        self.assertEqual(self.tick(), [("local", "crashed", "api", "firing")])
        self.alerts["local"] = [self.on("restarting", started=95)]   # 문제가 바뀌었으면 새 문제만
        self.assertEqual(self.tick(), [("local", "restarting", "api", "firing")])

    def test_always_on_risks_are_not_sent(self):
        self.alerts["local"] = [self.on("docker_socket"), self.on("nonsense"), self.on(acked=1)]
        self.assertIsNone(self.tick())

    def test_sending_fails_then_works(self):
        self.alerts["local"] = [self.on()]
        self.fail = "notify_refused"
        self.assertIsNone(self.tick())
        self.assertEqual(self.get("/api/notify").get_json()["data"]["failed"]["code"], "notify_refused")
        self.fail = None
        self.assertIsNone(self.tick(30))    # 곧바로 되풀이하지 않는다
        self.assertEqual(self.tick(120), [("local", "crashed", "api", "firing")])
        self.assertIsNone(self.get("/api/notify").get_json()["data"]["failed"])

    def test_nodes_and_lost_connection(self):
        self.alerts["db1"] = [self.on("disk", "")]
        self.assertEqual(self.tick(), [("db1", "disk", "", "firing")])
        self.alerts["db1"] = None
        self.assertEqual([self.tick() for _ in range(2)], [None, None])   # 잠깐 끊긴 것
        self.assertEqual(self.tick(), [("db1", "lost", "", "firing")])    # 끊긴 서버의 알림이 풀렸다고 하지 않는다
        self.assertIsNone(self.tick())
        self.alerts["db1"] = [self.on("disk", "")]
        self.assertEqual(self.tick(), [("db1", "lost", "", "resolved")])
        del self.alerts["db1"]
        self.assertIsNone(self.tick())   # 연결을 지운 서버

    def test_off_means_nothing_is_asked(self):
        notify.remove()
        self.alerts["local"] = None
        self.assertIsNone(self.tick())
        self.assertEqual(self.w.misses, {})

    def test_loop_survives_errors(self):
        done = threading.Event()

        def boom(_now):
            done.set()
            raise RuntimeError(URL)
        self.w.tick = boom
        with mock.patch.object(notify, "EVERY", 0.01), mock.patch.object(notify, "print", create=True) as out:
            self.w.start()
            done.wait(3)
            done.clear()
            self.assertTrue(done.wait(3))   # 오류 뒤에도 계속 돈다
            self.w.stop.set()
        self.assertNotIn("s3cr3t", str(out.call_args_list))


class Text(unittest.TestCase):
    def test_messages(self):
        ev = [{"server": "local", "code": "crashed", "name": "a_b", "state": "firing", "since": 1, "level": "bad"}, {"server": "n1", "code": "lost", "name": "", "state": "resolved", "since": 1, "level": "bad"}]
        for lang in ("ko", "en"):
            text = notify.message("slack", ev, lang)["text"]
            self.assertEqual((len(text.split("\n")), "[local · a_b]" in text, "{" in text), (3, True, False), text)
        many = notify.message("discord", ev * 40, "ko")
        self.assertLessEqual(len(many["content"]), 1900)
        self.assertEqual(many["allowed_mentions"], {"parse": []})
        self.assertEqual(notify._body("slack", "<!channel> &", [])["text"], "&lt;!channel&gt; &amp;")
        self.assertEqual(notify._name("a<b>\n@everyone|x" + "y" * 200)[:14], "ab@everyonexyy")

    def test_every_alert_has_a_title(self):
        for code in (*notify.COUNTED, notify.LOST):
            for lang in ("ko", "en"):
                self.assertNotIn(notify._title(code, lang), (code, ""), code)

    def test_real_tls_failure_is_an_error(self):
        """인증서가 맞지 않으면 보내지 않는다."""
        s = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(s.close)

        def serve():
            c, _ = s.accept()
            c.recv(100)
            c.close()
        threading.Thread(target=serve, daemon=True).start()
        with mock.patch.object(notify, "resolve", lambda *_a: "127.0.0.1"), self.assertRaises(BrokerError) as e:
            notify.send("json", f"https://a.example.com:{s.getsockname()[1]}/x", {})
        self.assertEqual(e.exception.code, "notify_connect")


if __name__ == "__main__":
    unittest.main()
