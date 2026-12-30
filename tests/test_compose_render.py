"""직접 쓴 Compose 를 실제 `docker compose config` 로 펼쳐 정책이 막는지 확인한다. 도커 데몬에는 접속하지 않는다."""
import json
import os
import subprocess
import tempfile
import unittest

import _path  # noqa: F401
from dac.engine import policy
from dac.engine.stack_jobs import COMPOSE, RENDER_ENV, hides_files

NAME = "dacverify-t"
SVC = "services:\n  a:\n    image: x:1\n    "


def render(d, path=None, **env):
    return subprocess.run([*COMPOSE, "--project-directory", d, "-p", NAME, "-f", path or os.path.join(d, "compose.yaml"), "config", "--no-env-resolution", "--format", "json"],
                          env={**RENDER_ENV, **env}, capture_output=True, text=True, cwd=d, timeout=30)


@unittest.skipUnless(os.path.exists(COMPOSE[0]), "docker CLI 없음")
class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.top, self.dir = t.name, os.path.join(t.name, NAME)
        os.mkdir(self.dir)

    def write(self, body):
        with open(os.path.join(self.dir, "compose.yaml"), "w") as f:
            f.write(body)

    def codes(self, body, exposure="local"):
        self.write(body)
        r = render(self.dir)
        self.assertEqual(r.returncode, 0, r.stderr)
        return {v["code"] for v in policy.check_compose(json.loads(r.stdout), NAME, stacks_dir=self.top, exposure=exposure)["violations"]}


class Deny(Base):
    def test_outside_files(self):
        """서비스 폴더 밖의 파일(관리자 계정 파일 등)을 끌어올 수 없다."""
        for name, body in {
            "env_file": SVC + "env_file: OUT\n", "env_file 상대": SVC + "env_file: ../secret.env\n", "label_file": SVC + "label_file: OUT\n", "label_file 바꿔 쓰기": SVC + "\"label\\x5ffile\": OUT\n", "label_file 줄 나눔": SVC + "\"label_\\\n      file\": OUT\n",
            "secret": SVC + "secrets: [s]\nsecrets: {s: {file: OUT}}\n", "config": SVC + "configs: [s]\nconfigs: {s: {file: OUT}}\n",
            "bind": SVC + "volumes: ['OUT:/x:ro']\n", "extends": SVC + "extends: {file: OUT, service: a}\n", "include": "include: [OUT]\n" + SVC + "tty: true\n",
            "include env": "include: [{path: OUT, env_file: OUT}]\n",
        }.items():
            with self.subTest(name):
                if hides_files(body):
                    continue
                out = os.path.join(self.top, "secret.env")
                with open(out, "w") as f:
                    f.write("TOKEN=s3cr3t\n")
                self.write(body.replace("OUT", out))
                r = render(self.dir)
                self.assertNotIn("s3cr3t", r.stdout + r.stderr)
                self.assertTrue(r.returncode or not policy.check_compose(json.loads(r.stdout), NAME, stacks_dir=self.top, exposure="local")["ok"])

    def test_dangerous_settings_after_render(self):
        for body, want in ((SVC + "volumes: ['../../:/host:ro']\n", {"bind_outside"}),
                           (SVC + "volumes: ['/var/run/docker.sock:/var/run/docker.sock']\n", {"bind_outside", "bind_writable"}),
                           (SVC + "ports: ['8080:80']\n", {"port_scope"}),
                           (SVC + "privileged: true\n    cap_add: [SYS_ADMIN]\n    network_mode: host\n    pid: host\n", {"privileged", "capability", "host_network", "host_pid"}),
                           (SVC + "volumes: ['data:/data']\nvolumes:\n  data:\n    driver_opts: {type: none, o: bind, device: /etc}\n", {"volume_driver_opts"})):
            with self.subTest(body):
                self.assertLessEqual(want, self.codes(body))


class Allow(Base):
    def test_safe_and_old_template_files(self):
        body = SVC + "ports: ['${BIND_IP}:${PORT}:80']\n    volumes: ['./site:/x:ro', 'data:/data']\n    environment: {A: 'a$$b'}\n    secrets: [db_password]\nvolumes: {data: {}}\nsecrets: {db_password: {file: ./secrets/db_password}}\n"
        self.write(body)
        os.makedirs(self.dir + "/secrets", mode=0)
        r = render(self.dir, BIND_IP="127.0.0.1", PORT="18080")
        cfg = json.loads(r.stdout)
        res = policy.check_compose(cfg, NAME, stacks_dir=self.top, exposure="local")
        self.assertEqual((r.stderr, res["violations"]), ("", []))
        path = os.path.join(self.top, "saved.json")
        with open(path, "w") as f:
            json.dump(cfg, f)
        self.assertEqual(json.loads(render("/", path).stdout), cfg)   # 저장한 결과로 실행해도 같은 설정이다


del Base

if __name__ == "__main__":
    unittest.main()
