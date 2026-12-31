"""19-4단계: 비공개 레지스트리 로그인. 토큰이 새지 않는 것부터. 밖으로는 접속하지 않는다."""
import base64
import json
import os
import stat
import unittest

import _path  # noqa: F401
from broker import server
from dac.engine import registry_auth as ra, stack_jobs as sj, updates
from test_update import UpdateBase

TOKEN = "ghp_t0ken-Very-s3cret"


class Base(UpdateBase):
    def setUp(self):
        super().setUp()
        self.seen = []   # (길, X-Registry-Auth 를 푼 것)
        handle, test, self.answer = self.fake.handle, self, (200, {"Status": "Login Succeeded"})

        def auth(method, path, query, body):
            if path == "/auth":
                test.asked = body
                return test.answer
            return handle(method, path, query, body)
        self.fake.handle = auth
        real = self.host.docker._headers
        for d in (self.host.docker, self.srv.docker):
            d._headers = lambda a=None: test.seen.append(json.loads(base64.urlsafe_b64decode(a)) if a else None) or real(a)

    def login(self, server_="ghcr.io", user="me", token=TOKEN):
        return self.call("docker_registry.login", server=server_, user=user, token=token)

    def file(self):
        return self.host.path(ra.CONFIG)

    def sent(self):
        out, self.seen[:] = [x for x in self.seen if x], []
        return out


class Deny(Base):
    def test_bad_values(self):
        for k, vals in {"server_": ("", "ghcr", "http://ghcr.io", "ghcr.io/a", "a b.io", "ghcr.io\n", "../x.io", None, 1), "user": ("", "a:b", "a\nb", None), "token": ("", "a b", "a\n", "é", "x" * 5000, None, 1)}.items():
            for v in vals:
                r = self.login(**{k: v})
                self.assertEqual(r["code"], "invalid_param", (k, v))
        self.assertNotIn("xxxx", json.dumps(self.login(token="x" * 5000)))
        self.assertEqual(self.call("docker_registry.login", server="a.io", user="a", token="b", x=1)["code"], "invalid_param")
        self.assertFalse(os.path.exists(self.file()))
        self.assertEqual(self.call("docker_registry.logout", server="ghcr.io")["code"], "registry_not_found")

    def test_wrong_token_is_not_saved(self):
        for self.answer, code in (((401, {"message": "unauthorized: incorrect username or password"}), "registry_denied"), ((500, {"message": "Get https://ghcr.io/v2/: denied: denied"}), "registry_denied"),
                                  ((500, {"message": f"dial tcp: lookup ghcr.io: no such host {TOKEN}"}), "registry_error")):
            r = self.login()
            self.assertEqual(r["code"], code)
            self.assertNotIn(TOKEN, json.dumps(r))
        self.assertFalse(os.path.exists(self.file()))

    def test_token_never_comes_out(self):
        self.login()
        self.assertEqual((stat.S_IMODE(os.stat(self.file()).st_mode), stat.S_IMODE(os.stat(os.path.dirname(self.file())).st_mode)), (0o600, 0o700))
        self.shop("services: {web: {image: 'ghcr.io/me/app:1'}}", name="priv")
        jobs = [json.dumps(self.store.get(j)) + str(self.store.log(j, 0)) for j in self.store.ids()]
        coded = base64.b64encode(f"me:{TOKEN}".encode()).decode()
        everything = json.dumps([self.call("docker_registry.list"), self.journal.entries, self.host.calls, self.host.rendered]) + "".join(jobs)
        for secret in (TOKEN, coded):
            self.assertNotIn(secret, everything)
        self.assertEqual(self.call("docker_registry.list")["data"], [{"server": "ghcr.io", "user": "me"}])

    def test_only_for_the_registered_address(self):
        self.login()
        for ref in ("nginx", "me/app", "docker.io/me/app", "ghcr.io.evil.com/me/app", "evil.com/ghcr.io/app", "ghcr.io:5000/me/app", "localhost/me/app"):
            self.assertIsNone(ra.header(self.host, ref), ref)
        self.job("docker_image.pull", image="evil.com/ghcr.io/app:1")
        self.assertEqual(self.sent(), [])
        self.job("docker_image.pull", image="ghcr.io/me/app:1")
        self.assertEqual(self.sent(), [{"username": "me", "password": TOKEN, "serveraddress": "ghcr.io"}])

    def test_view_only_node(self):
        self.login()
        self.srv.allowed_uids, self.srv.node_uid = {os.getuid()}, os.getuid()
        os.makedirs(self.host.path("/etc/dac"))
        open(self.host.path(server.NODE_READONLY), "w").close()
        self.assertEqual((self.login()["code"], self.call("docker_registry.logout", server="ghcr.io")["code"], len(self.call("docker_registry.list")["data"])), ("node_readonly", "node_readonly", 1))

    def test_rendering_as_dac_cannot_read_it(self):
        """글을 펼치는 것은 dac 권한이고 로그인 파일을 가리키지 않는다. 받는 것만 root 가 읽는다."""
        self.assertEqual(sj.RENDER_ENV["DOCKER_CONFIG"], "/nonexistent")
        self.assertEqual(sj.RUN_ENV, {"DOCKER_CONFIG": os.path.dirname(ra.CONFIG)})


class Use(Base):
    def test_docker_hub_names(self):
        self.login("index.docker.io")
        self.assertEqual((self.asked["serveraddress"], self.call("docker_registry.list")["data"]), (ra.HUB_KEY, [{"server": "docker.io", "user": "me"}]))
        with open(self.file()) as f:
            self.assertEqual(json.load(f), {"auths": {ra.HUB_KEY: {"auth": base64.b64encode(f"me:{TOKEN}".encode()).decode()}}})   # docker login 과 같은 모양
        for ref in ("nginx", "me/app", "docker.io/me/app"):
            self.assertTrue(ra.header(self.host, ref), ref)
        self.assertTrue(self.call("docker_registry.logout", server="docker.io")["ok"])
        self.assertIsNone(ra.header(self.host, "nginx"))

    def test_change_the_token_and_keep_others(self):
        self.login()
        self.login("registry.example.com:5000", "a", "b")
        self.login(token="new:with:colon")
        self.assertEqual(ra._user(ra._load(self.host)["auths"]["ghcr.io"]), ("me", "new:with:colon"))
        self.assertEqual([r["server"] for r in self.call("docker_registry.list")["data"]], ["ghcr.io", "registry.example.com:5000"])

    def test_new_version_check_uses_it(self):
        self.fake.image("ghcr.io/me/app:1")
        self.fake.add("x", image="ghcr.io/me/app:1")
        self.login()
        self.sent()
        self.assertEqual(self.call("docker_image.check_update", image="ghcr.io/me/app:1")["data"], {"update": False})
        updates.Checker(self.host, self.host.docker).tick(1e9)
        self.assertEqual([x["serveraddress"] for x in self.sent()], ["ghcr.io"] * 2)
        self.fake.registry.clear()
        self.assertEqual(self.call("docker_image.check_update", image="ghcr.io/me/app:1")["code"], "pull_login")

    def test_reasons(self):
        for text, code in (("Error response from daemon: manifest for nginx:nope not found: manifest unknown: manifest unknown", "pull_not_found"),
                           ('failed to resolve reference "docker.io/library/nginx:x": docker.io/library/nginx:x: not found', "pull_not_found"),
                           ("pull access denied for me/app, repository does not exist or may require 'docker login': denied: requested access to the resource is denied", "pull_login"),
                           ("Head https://ghcr.io/v2/me/app/manifests/1: unauthorized", "pull_login"), ("toomanyrequests: You have reached your unauthenticated pull rate limit", "pull_limit"),
                           ("dial tcp: lookup registry-1.docker.io: i/o timeout", "pull_failed")):
            self.assertEqual(ra.why(text, "pull_failed"), code, text)
        run = self.host.run
        self.host.run = lambda cmd, *a, **k: (1, "web Error\nunauthorized: authentication required") if "pull" in cmd else run(cmd, *a, **k)
        j = self.job("docker_stack.compose", name="a", text="services: {web: {image: 'ghcr.io/me/app:1'}}", exposure="local", create=True, secrets={}, version=None, backup=False)
        self.assertEqual(j["code"], "pull_login")


del UpdateBase
if __name__ == "__main__":
    unittest.main()
