"""Compose 검사 경로 1·2단계: 실제 `docker compose config` (도커 접근 권한 없이) + 정책 검사.

도커 데몬에 접속하지 않고, 아무것도 만들지 않는다. docker CLI 가 없으면 건너뛴다.
"""
import os
import tempfile
import unittest

import _path  # noqa: F401
from experiments.engine import policy
from experiments.web import stackflow

HAVE_COMPOSE = os.path.exists(stackflow.DOCKER_BIN)
NAME = "dacverify-sf"


@unittest.skipUnless(HAVE_COMPOSE, "docker CLI 없음")
class StackflowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.stacks = self.tmp.name
        self.dir = os.path.join(self.stacks, NAME)
        os.makedirs(os.path.join(self.dir, "site"))

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, text, name="compose.yaml"):
        with open(os.path.join(self.dir, name), "w") as f:
            f.write(text)

    def check(self, exposure="local"):
        cfg = stackflow.render(self.dir, NAME)
        return cfg, policy.check_compose(cfg, NAME, stacks_dir=self.stacks, exposure=exposure)

    def test_env_file_outside_cannot_be_read(self):
        self.write("services:\n  a:\n    image: alpine:3.20\n    env_file: /etc/shadow\n")
        with self.assertRaises(stackflow.RenderError) as cm:
            stackflow.render(self.dir, NAME)
        self.assertIn("permission denied", cm.exception.detail)

    def test_relative_escape_is_resolved_then_denied(self):
        self.write("services:\n  a:\n    image: alpine:3.20\n    volumes: ['../../:/host:ro']\n")
        cfg, res = self.check()
        self.assertIn("bind_outside", [v["code"] for v in res["violations"]])

    def test_socket_mount_short_syntax_denied(self):
        self.write("services:\n  a:\n    image: alpine:3.20\n    volumes: ['/var/run/docker.sock:/var/run/docker.sock']\n")
        _, res = self.check()
        codes = [v["code"] for v in res["violations"]]
        self.assertIn("bind_outside", codes)
        self.assertIn("bind_writable", codes)

    def test_port_without_ip_is_denied(self):
        self.write("services:\n  a:\n    image: nginx:1.27\n    ports: ['8080:80']\n")
        _, res = self.check()
        self.assertIn("port_scope", [v["code"] for v in res["violations"]])

    def test_privileged_and_caps_after_render(self):
        self.write("services:\n  a:\n    image: alpine:3.20\n    privileged: true\n    cap_add: [SYS_ADMIN]\n"
                   "    network_mode: host\n    pid: host\n")
        _, res = self.check()
        codes = {v["code"] for v in res["violations"]}
        self.assertTrue({"privileged", "capability", "host_network", "host_pid"} <= codes, codes)

    def test_volume_bind_disguise_after_render(self):
        self.write("services:\n  a:\n    image: alpine:3.20\n    volumes: ['data:/data']\n"
                   "volumes:\n  data:\n    driver_opts: {type: none, o: bind, device: /etc}\n")
        _, res = self.check()
        self.assertIn("volume_driver_opts", [v["code"] for v in res["violations"]])

    def test_safe_stack_passes_and_env_file_is_inlined(self):
        with open(os.path.join(self.dir, "app.env"), "w") as f:
            f.write("SECRET=abc\n")
        self.write("services:\n  web:\n    image: nginx:1.27-alpine\n    env_file: app.env\n"
                   "    ports: ['127.0.0.1:18080:80']\n    volumes: ['./site:/usr/share/nginx/html:ro', 'data:/data']\n"
                   "volumes:\n  data: {}\n")
        cfg, res = self.check()
        self.assertTrue(res["ok"], res)
        self.assertEqual(cfg["services"]["web"]["environment"]["SECRET"], "abc")
        self.assertNotIn("env_file", cfg["services"]["web"])   # 저장한 결과는 원본 파일에 기대지 않는다


if __name__ == "__main__":
    unittest.main()
