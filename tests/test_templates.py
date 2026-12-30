"""배포 템플릿: 실제 `docker compose config` 로 펼쳐 정책과 기본 요건을 확인한다. 도커 데몬에는 접속하지 않는다."""
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import _path  # noqa: F401
from dac.core import i18n
from dac.engine import catalog, policy
from dac.engine.stack_jobs import COMPOSE, RENDER_ENV, hides_files

NAME = "dacverify-t"
IPS = {"local": "127.0.0.1", "lan": "192.168.0.10", "internet": "0.0.0.0"}


def render(d, path=None, **env):
    r = subprocess.run([*COMPOSE, "--project-directory", d, "-p", NAME, "-f", path or os.path.join(d, "compose.yaml"), "config", "--no-env-resolution", "--format", "json"],
                       env={**RENDER_ENV, **env}, capture_output=True, text=True, cwd=d, timeout=30)
    if r.returncode:
        raise AssertionError(r.stderr)
    return json.loads(r.stdout), r.stderr


@unittest.skipUnless(os.path.exists(COMPOSE[0]), "docker CLI 없음")
class Rendered(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = os.path.join(cls.tmp.name, NAME)
        cls.cfg = {}
        for tid, t in catalog.load_all().items():
            shutil.rmtree(cls.dir, ignore_errors=True)
            shutil.copytree(catalog.path(tid), cls.dir)
            os.makedirs(os.path.join(cls.dir, "secrets"), mode=0)   # dac 계정은 비밀값 폴더를 읽을 수 없다
            for ex in t["exposures"]:
                cfg, err = render(cls.dir, BIND_IP=IPS[ex], PORT="18080", DOMAIN="www.example.com", APP_PORT="8000")
                cls.cfg[tid, ex] = cfg, err, policy.check_compose(cfg, NAME, stacks_dir=cls.tmp.name, exposure=ex)
            os.chmod(os.path.join(cls.dir, "secrets"), 0o700)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def each(self):
        for (tid, ex), (cfg, err, res) in self.cfg.items():
            with self.subTest(template=tid, exposure=ex):
                yield tid, ex, cfg, err, res

    def test_policy_passes_without_missing_values(self):
        for _t, _e, _c, err, res in self.each():
            self.assertEqual(res["violations"], [])
            self.assertEqual(err, "")   # 정하지 않은 값이 있으면 경고가 나온다
            self.assertLessEqual({w["code"] for w in res["warnings"]}, {"run_as_root"})

    def test_every_service_has_the_basics(self):
        for tid, _e, cfg, _err, _r in self.each():
            total = 0
            for name, s in cfg["services"].items():
                if "build" not in s:
                    self.assertRegex(s["image"], r":[\w.-]+@sha256:[0-9a-f]{64}$")
                self.assertEqual(s["cap_drop"], ["ALL"])
                self.assertIn("no-new-privileges:true", s["security_opt"])
                self.assertTrue(s["healthcheck"]["test"] and s["cpus"] and s["pids_limit"], name)
                self.assertEqual(s["logging"]["options"], {"max-file": "3", "max-size": "10m"})
                self.assertEqual(s["restart"], "unless-stopped")
                total += int(s["mem_limit"]) // 2 ** 20 * s.get("scale", 1)
                self.assertIn(s["labels"]["dac.tier"], ("web", "app", "db"))
            self.assertEqual(total, catalog.load(tid)["memory_mb"])
            self.assertEqual(sorted(cfg.get("volumes") or {}), sorted(catalog.load(tid)["volumes"]))
            self.assertEqual(sorted(cfg.get("secrets") or {}), sorted(catalog.load(tid)["secrets"]))

    def test_passwords_only_as_files(self):
        for _t, _e, cfg, _err, _r in self.each():
            for s in cfg["services"].values():
                for k in s.get("environment") or {}:
                    self.assertTrue("PASSWORD" not in k or k.endswith("_FILE"), k)

    def test_web_cannot_reach_db(self):
        """완료 기준: 3티어에서 웹이 DB 와 같은 네트워크에 있지 않고, DB 는 밖으로 열리지 않는다."""
        for tid in ("app", "app-python", "app-node", "app-scale", "app-java"):
            with self.subTest(tid):
                self.three_tier(self.cfg[tid, "lan"][0])
        blog = self.cfg["blog", "lan"][0]
        self.assertTrue(blog["networks"]["back"]["internal"] and not blog["services"]["db"].get("ports"))

    def three_tier(self, cfg):
        nets = {n: set(s["networks"]) for n, s in cfg["services"].items()}
        self.assertFalse(nets["web"] & nets["db"])
        self.assertEqual([n for n, s in cfg["services"].items() if s.get("ports")], ["web"])
        self.assertTrue(all(cfg["networks"][n]["internal"] for n in nets["db"]))

    def test_saved_copy_means_the_same(self):
        """저장한 결과로 실행하므로, 다시 읽어도 같은 설정이어야 한다 ($ 처리 등)."""
        path = os.path.join(self.tmp.name, "saved.json")
        for _t, _e, cfg, _err, _r in self.each():
            with open(path, "w") as f:
                json.dump(cfg, f)
            self.assertEqual(render("/", path)[0], cfg)


@unittest.skipUnless(os.path.exists(COMPOSE[0]), "docker CLI 없음")
class CustomCompose(unittest.TestCase):
    """직접 쓴 Compose 로 서비스 폴더 밖의 파일(관리자 계정 파일 등)을 끌어올 수 없다. 실제 compose 의 동작으로 확인한다."""

    def denied(self, body):
        if hides_files(body):
            return True
        with tempfile.TemporaryDirectory() as t:
            d = os.path.join(t, NAME)
            os.mkdir(d)
            out = os.path.join(t, "secret.env")
            with open(out, "w") as f:
                f.write("TOKEN=s3cr3t\n")
            with open(os.path.join(d, "compose.yaml"), "w") as f:
                f.write(body.replace("OUT", out))
            r = subprocess.run([*COMPOSE, "--project-directory", d, "-p", NAME, "-f", os.path.join(d, "compose.yaml"), "config", "--no-env-resolution", "--format", "json"],
                               env=RENDER_ENV, capture_output=True, text=True, cwd=d, timeout=30)
            self.assertNotIn("s3cr3t", r.stdout + r.stderr)
            if r.returncode:
                return True
            return not policy.check_compose(json.loads(r.stdout), NAME, stacks_dir=t, exposure="local")["ok"]

    def test_outside_files(self):
        svc = "services:\n  a:\n    image: x:1\n    "
        for name, body in {
            "env_file": svc + "env_file: OUT\n", "env_file 상대": svc + "env_file: ../secret.env\n", "label_file": svc + "label_file: OUT\n", "label_file 바꿔 쓰기": svc + "\"label\\x5ffile\": OUT\n", "label_file 줄 나눔": svc + "\"label_\\\n      file\": OUT\n",
            "secret": svc + "secrets: [s]\nsecrets: {s: {file: OUT}}\n", "config": svc + "configs: [s]\nconfigs: {s: {file: OUT}}\n",
            "bind": svc + "volumes: ['OUT:/x:ro']\n", "extends": svc + "extends: {file: OUT, service: a}\n", "include": "include: [OUT]\n" + svc + "tty: true\n",
            "include env": "include: [{path: OUT, env_file: OUT}]\n",
        }.items():
            with self.subTest(name):
                self.assertTrue(self.denied(body))


class Catalog(unittest.TestCase):
    def test_bad_ids(self):
        for tid in ("../site", "", None, "nope", "site/", ["site"]):
            with self.assertRaises(KeyError):
                catalog.load(tid)

    def test_plan_templates_and_texts(self):
        self.assertEqual(set(catalog.load_all()), {"site", "site-https", "blog", "app", "app-python", "app-node", "app-scale", "app-java", "db-postgres", "db-mysql", "db-redis"})
        for lang in i18n.LANGS:
            keys = [f"template.{t}.name" for t in catalog.load_all()]
            keys += [f"create.box.{b}" for t in catalog.load_all().values() for b in t["diagram"]]
            self.assertEqual([k for k in keys if k not in i18n.CATALOGS[lang]], [])

    def test_no_symlinks_or_secrets_in_catalog(self):
        for root, dirs, files in os.walk(catalog.ROOT):
            for f in files + dirs:
                self.assertFalse(os.path.islink(os.path.join(root, f)))
            for f in files:
                with open(os.path.join(root, f), encoding="utf-8") as fh:
                    self.assertIsNone(re.search(r"PASSWORD\s*[:=]\s*[\"']?\w{4,}", fh.read()), f)


class InstalledCatalog(unittest.TestCase):
    def test_compiled_files_are_ignored(self):
        """설치 스크립트가 템플릿의 app.py 옆에 만든 .pyc 때문에 '내 서비스' 가 열리지 않은 적이 있다."""
        with tempfile.TemporaryDirectory() as d:
            root = os.path.join(d, "t")
            shutil.copytree(catalog.ROOT, root, ignore=shutil.ignore_patterns("__pycache__"))
            with mock.patch.object(catalog, "ROOT", root):
                before = {t: catalog.release(t) for t in catalog.ids()}
                for t in ("app", "app-scale"):
                    os.makedirs(os.path.join(root, t, "app", "__pycache__"))
                    with open(os.path.join(root, t, "app", "__pycache__", "app.cpython-310.pyc"), "wb") as f:
                        f.write(b"\x6f\x0d\xff\xfe")
                self.assertEqual({t: catalog.release(t) for t in catalog.ids()}, before)


if __name__ == "__main__":
    unittest.main()
