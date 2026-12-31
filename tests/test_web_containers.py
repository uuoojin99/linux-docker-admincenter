"""3단계 웹: 컨테이너 API, 감사 기록의 비밀값, 실제 waitress 위의 실시간 로그. 도커는 가짜다."""
import json
import os
import socket
import threading
import unittest

import _path  # noqa: F401
import test_web
from broker import server
from dac.core import audit, download, sse
from dac.engine import policy, transfer
from dac.engine.dockerapi import Docker
from dac.engine.jobs import Store
from fakecontainers import SECRET, StatefulDocker
from fakehost import fake_host
from fakedocker import wait_until


class Base(test_web.Base):
    def setUp(self):
        super().setUp()
        d = self.enterTemp()
        self.fake = StatefulDocker(os.path.join(d, "d.sock")).start()
        self.srv = server.BrokerServer(os.path.join(d, "b.sock"), allowed_uids=[os.getuid()], docker=Docker(self.fake.path),
                                       settings={"stacks_dir": d}, host=fake_host(d, self.fake.path), journal=server.Journal(stream=None), jobs=Store(os.path.join(d, "jobs")))
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        os.environ["DAC_BROKER_SOCK"] = self.srv.server_address
        self.addCleanup(self.fake.stop)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.login()

    def enterTemp(self):
        import tempfile
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        return t.name

    def log(self):
        with open(os.path.join(os.environ["DAC_HOME"], "audit.jsonl"), encoding="utf-8") as f:
            return [json.loads(x) for x in f]


class Deny(Base):
    def test_unknown_op_and_csrf(self):
        i = self.fake.add("web")
        for op in ("exec", "commit", "export", "start/../kill", "wait"):
            self.assertIn(self.send("POST", f"/api/containers/{i}/{op}").status_code, (404, 405))
        self.assertEqual(self.send("POST", f"/api/containers/{i}/stop", csrf=False).status_code, 400)
        self.assertEqual([r for r in self.fake.requests if r[0] != "GET"], [])

    def test_restricted_reason_reaches_screen_and_audit(self):
        i = self.fake.add("bad", "exited", host={"Privileged": True})
        r = self.send("POST", f"/api/containers/{i}/start")
        self.assertEqual((r.status_code, r.get_json()["detail"][0]["code"]), (403, "privileged"))
        self.assertTrue(r.get_json()["detail"][0]["text"])
        self.assertEqual((self.log()[-1]["result"], self.log()[-1]["message"]), ("denied", "policy_denied: privileged"))

    def test_body_cannot_replace_the_target(self):
        a, b = self.fake.add("a"), self.fake.add("b")
        self.send("POST", f"/api/containers/{a}/stop", {"container": b})
        self.assertEqual((self.fake.find("a")["State"]["Status"], self.fake.find("b")["State"]["Status"]), ("exited", "running"))

    def test_trouble_only_for_broken_ones(self):
        i = self.fake.add("web")
        self.assertEqual((self.get(f"/api/containers/{i}/trouble").status_code, self.get(f"/api/containers/{i}/trouble").get_json()["code"]), (409, "not_broken"))
        c = self.fake.containers[self.fake.add("job", "exited")]
        c["State"]["ExitCode"], c["_log"] = 1, [f"Error: login failed password={SECRET}"]
        r = self.get("/api/containers/job/trouble")
        self.assertEqual((r.status_code, r.get_json()["data"]["line"]), (200, "Error: login failed password=***"))

    def test_updates_and_history(self):
        for c, code in ((self.app.test_client(), 401),):
            for p in ("/api/updates", "/api/stacks/shop/history"):
                self.assertEqual(self.get(p, c).status_code, code)
        for path, body in (("/api/stacks/upgrade", {"name": "shop"}), ("/api/updates", {"enabled": False})):
            self.assertEqual(self.send("POST", path, body, csrf=False).status_code, 400)
        self.assertEqual(self.get("/api/updates").get_json()["data"], {"enabled": True, "checked": None, "images": 0, "failed": 0})
        for bad in ({}, {"enabled": "no"}, {"enabled": False, "x": 1}):
            self.assertEqual(self.send("POST", "/api/updates", bad).status_code, 400)
        self.assertEqual(self.send("POST", "/api/updates", {"enabled": False}).status_code, 200)
        self.assertEqual((self.log()[-1]["action"], self.log()[-1]["params"], self.log()[-1]["user"]), ("docker_image.update_check", {"enabled": False}, "admin"))
        self.assertFalse(self.get("/api/updates").get_json()["data"]["enabled"])
        self.assertEqual((self.get("/api/stacks/nope/history").status_code, self.get("/api/stacks/..%2Fx/history").status_code), (404, 404))
        self.assertEqual(self.send("POST", "/api/stacks/upgrade", {"name": "../x"}).status_code, 400)
        r = self.send("POST", "/api/stacks/upgrade", {"name": "shop"})
        self.assertEqual((r.status_code, r.get_json()["data"]["kind"]), (200, "docker_stack.upgrade"))
        self.assertEqual((self.log()[-1]["action"], self.log()[-1]["target"]), ("docker_stack.upgrade", "shop"))

    def test_import_api(self):
        self.assertEqual(self.get("/api/import?project=old&name=a&exposure=local", self.app.test_client()).status_code, 401)
        self.assertEqual(self.send("POST", "/api/import", csrf=False).status_code, 400)
        self.assertEqual(self.get("/api/import?project=old&name=../x&exposure=local").get_json()["code"], "invalid_param")
        self.assertEqual(self.get("/api/import?project=nope&name=a&exposure=local").status_code, 404)
        r = self.send("POST", "/api/import", {"project": "old", "name": "a", "exposure": "local", "ids": ["x"]})
        self.assertEqual((r.status_code, self.log()[-1]["action"], self.log()[-1]["params"]), (400, "docker_import.run", {"project": "old", "container": "", "exposure": "local"}))

    def test_registry_token_is_not_logged(self):
        self.assertEqual(self.get("/api/registries", self.app.test_client()).status_code, 401)
        self.assertEqual(self.send("POST", "/api/registries/login", csrf=False).status_code, 400)
        r = self.send("POST", "/api/registries/login", {"server": "ghcr.io", "user": "me", "token": "s3cret token"})
        self.assertEqual((r.status_code, self.log()[-1]["params"]), (400, {"server": "ghcr.io", "user": "me"}))
        self.assertNotIn("s3cret", r.get_data(as_text=True) + json.dumps(self.log()))

    def test_file_api(self):
        T = "0" * 32
        anon = self.app.test_client()
        for p in ("/api/stacks/site/folders", "/api/stacks/site/files?volume=a", f"/api/transfer/{T}"):
            self.assertEqual(self.get(p, anon).status_code, 401)
        for p in ("/api/stacks/site/files/get", "/api/stacks/site/files/begin", "/api/stacks/site/files/put", f"/api/transfer/{T}/0?offset=0"):
            self.assertEqual(self.send("POST", p, csrf=False).status_code, 400)
        h = {"X-CSRF-Token": test_web.token(self.get("/").get_data(as_text=True))}
        raw = lambda q, data: self.c.post(f"/api/transfer/{T}/0{q}", base_url=test_web.LOCAL, data=data, headers=h)   # noqa: E731
        self.assertEqual([raw(q, b"x").status_code for q in ("", "?offset=-1", "?offset=a")], [400] * 3)
        self.assertEqual((raw("?offset=0", b"x" * (2 ** 20 + 1)).status_code, raw("?offset=0", b"x").get_json()["code"]), (413, "transfer_not_found"))
        r = self.get(f"/api/transfer/{T}")
        self.assertEqual((r.status_code, r.get_json()["code"], bool(r.get_json()["error"])), (404, "transfer_not_found", True))
        r = self.send("POST", "/api/stacks/site/files/begin", {"volume": "html", "path": "../..", "unpack": False, "files": [{"path": "secret-name", "size": 1}]})
        self.assertEqual((r.status_code, r.get_json()["code"]), (400, "file_bad_path"))
        e = self.log()[-1]
        self.assertEqual((e["action"], e["target"], e["params"]), ("docker_volume.begin", "site", {"volume": "html", "path": "../..", "files": 1, "first": "secret-name"}))

    def test_download_is_never_shown_as_a_page(self):
        """볼륨의 HTML 이 DAC 의 주소에서 실행되지 않게, 늘 저장하게 한다. 자리도 돌려준다."""
        body = b"<script>alert(1)</script>" + os.urandom(transfer.CHUNK + 5)
        for _ in range(download.MAX + 1):
            tid = transfer.create(self.srv.host, {"kind": "download", "file": '한글".html', "size": len(body)})
            with open(transfer.path(self.srv.host, tid, "0"), "wb") as f:
                f.write(body)
            r = self.get(f"/api/transfer/{tid}")
            self.assertEqual((r.mimetype, r.data == body, r.headers["Content-Disposition"], r.headers["Cache-Control"], r.headers["X-Content-Type-Options"]),
                             ("application/octet-stream", True, "attachment; filename*=UTF-8''%ED%95%9C%EA%B8%80%22.html", "no-store", "nosniff"))
            r.close()
        self.assertEqual(self.get(f"/api/transfer/{tid}").status_code, 404)   # 한 번만 받을 수 있다

    def test_env_values_not_in_audit(self):
        r = self.send("POST", "/api/compose", {"name": "app", "text": f"services: {{a: {{image: x, environment: {{PW: {SECRET}}}}}}}", "exposure": "local", "create": True, "secrets": {"a": {"PW": SECRET}}, "version": None, "backup": False})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        e = self.log()[-1]
        self.assertEqual((e["target"], e["params"]), ("app", {"name": "app", "exposure": "local"}))
        self.assertNotIn(SECRET, json.dumps(self.log()) + r.get_data(as_text=True))

    def test_policy_codes_have_text(self):
        from dac.core import i18n
        self.assertEqual([c for c in policy.VIOLATIONS if f"policy.{c}" not in i18n.CATALOGS["ko"]], [])


class Allow(Base):
    def test_audit_has_name_not_id(self):
        i = self.fake.add("web")
        self.assertEqual(self.send("POST", f"/api/containers/{i}/stop").status_code, 200)
        e = self.log()[-1]
        self.assertEqual((e["action"], e["target"], e["result"], e["command"]), ("docker_container.stop", "web", "success", ["docker stop web"]))
        self.assertEqual(audit.module_of("docker_image.pull"), "images")

    def test_images_and_overview(self):
        self.fake.add("web", ports=[{"IP": x, "PublicPort": 80, "PrivatePort": 80, "Type": "tcp"} for x in ("0.0.0.0", "::")])
        self.fake.add("in", ports=[{"IP": "127.0.0.1", "PublicPort": 81, "PrivatePort": 80, "Type": "tcp"}])
        self.assertEqual(self.get("/api/images/inspect?image=nginx:1.27").status_code, 200)
        d = self.get("/api/overview").get_json()["data"]
        self.assertEqual({c["name"]: [(p["public"], p["scope"]) for p in c["ports"]] for c in d["containers"]}, {"in": [(81, "local")], "web": [(80, "internet")]})
        cid = d["containers"][0]["id"]
        self.assertIn("password_env", [f["code"] for f in self.get(f"/api/containers/{cid}").get_json()["data"]["findings"]])
        old = self.fake.handle
        self.fake.handle = lambda m, p, q, b: (200, {"SecurityOptions": []}) if p == "/info" else old(m, p, q, b)
        self.assertIn("no_seccomp", [f["code"] for f in self.get("/api/engine/security").get_json()["data"]["findings"]])

    def test_network_volume_cleanup(self):
        self.fake.add_volume("v")
        self.assertEqual(self.get("/api/volumes/sizes").get_json()["data"], {"v": 42})
        self.assertEqual(self.get("/api/cleanup").get_json()["data"]["volumes"], [{"name": "v", "size": 42}])
        self.assertEqual(self.send("POST", "/api/volumes/remove", {"volume": "v", "confirm": "v"}).status_code, 200)
        self.assertEqual((self.log()[-1]["target"], audit.module_of(self.log()[-1]["action"])), ("v", "volumes"))
        self.assertEqual(self.send("POST", "/api/networks/remove", {"network": "host", "confirm": "host"}).status_code, 409)
        self.assertEqual(self.send("POST", "/api/cleanup/cache").get_json()["data"], {"reclaimed": 500})


class Logs(Base):
    """실제 waitress 에서 로그 전달, 끊김 정리, 12개 제한."""

    def setUp(self):
        super().setUp()
        from waitress.server import create_server
        self.web = create_server(self.app, host="127.0.0.1", port=0, threads=32)
        threading.Thread(target=self.web.run, daemon=True).start()
        self.addCleanup(self.web.close)
        self.addCleanup(lambda: wait_until(lambda: self.srv.streams_open == 0))
        self.cookie = test_web.cookies(self.c)
        self.id = self.fake.add("web")

    def test_short_id(self):   # 화면은 12자리 ID 를 쓴다
        with self.open(self.id[:12]) as s:
            self.assertIn(b"tick", self.read(s, b"tick"))

    def open(self, cid=None, cookie=True):
        s = socket.create_connection(("127.0.0.1", self.web.socket.getsockname()[1]), timeout=5)
        s.sendall(f"GET /api/containers/{cid or self.id}/logs HTTP/1.1\r\nHost: 127.0.0.1:5100\r\n{f'Cookie: {self.cookie}' if cookie else 'X: y'}\r\n\r\n".encode())
        return s

    def read(self, s, needle):
        buf = b""
        while needle not in buf:
            part = s.recv(65536)
            if not part:
                break
            buf += part
        return buf

    def test_login_needed(self):
        with self.open(cookie=False) as s:
            self.assertIn(b"401", self.read(s, b"\r\n").split(b"\r\n")[0])

    def test_lines_then_cleanup(self):
        s = self.open()
        got = self.read(s, b"tick 2")
        self.assertIn(b"text/event-stream", got)
        self.assertIn(b'"stream": "stderr"', got)
        s.close()
        self.assertTrue(wait_until(lambda: self.fake.log_streams_open == 0 and self.srv.streams_open == 0, 5))

    def test_missing_container_says_why(self):
        with self.open("nope") as s:
            self.assertIn("찾을 수 없습니다", self.read(s, b"closed").decode())

    def test_limit_and_other_requests_still_work(self):
        socks = [self.open() for _ in range(sse.MAX_STREAMS)]
        for s in socks:
            self.assertIn(b"tick", self.read(s, b"tick"))
        with self.open() as extra:
            self.assertIn(b"too_many_streams", self.read(extra, b"too_many_streams"))
        self.assertEqual(self.get("/api/containers").status_code, 200)
        for s in socks:
            s.close()
        self.assertTrue(wait_until(lambda: self.srv.streams_open == 0, 5))
        with self.open() as s:
            self.assertIn(b"tick", self.read(s, b"tick"))


if __name__ == "__main__":
    unittest.main()
