"""묶음 시작·중지·삭제와, 예전에 템플릿으로 만든 묶음이 그대로 쓰이는지. compose 는 실행하지 않고 부른 명령만 기록한다."""
import json
import os
import stat
import tempfile
import threading
import time
import unittest

import _path  # noqa: F401
from broker import job, server
from dac.core import broker_client as client
from dac.engine import jobkinds, stack_jobs as sj
from dac.engine.dockerapi import Docker
from dac.engine.jobs import JobError, Store
from fakecontainers import StatefulDocker
from fakehost import FakeHost

sj.SETTLE = 0
ROUTE = ("Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
         "ens33\t00000000\t0100A8C0\t0003\t0\t0\t100\t00000000\t0\t0\t0\ndocker0\t000011AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0\n"
         "ens33\t0000A8C0\t00000000\t0001\t0\t0\t100\t00FFFFFF\t0\t0\t0\n")
FIB = "Local:\n     |-- 100.64.0.5\n        /32 host LOCAL\n     |-- 172.17.0.1\n        /32 host LOCAL\n     |-- 192.168.0.10\n        /32 host LOCAL\n"
TCP = "  sl  local_address rem_address   st\n   0: 0100007F:1F91 00000000:0000 0A 0\n   1: 0100007F:1F92 00000000:0000 01 0\n"


class ComposeHost(FakeHost):
    """compose config 는 정해 둔 설정을 돌려주고, 나머지 compose 명령은 기록만 한다."""

    def __init__(self, root, docker):
        super().__init__(root, installed={"docker-ce": "1"})
        self.docker = docker
        self.rendered = []
        self.out = {}      # 명령에 든 단어 → 출력
        self.extra = {}    # 펼친 결과의 서비스에 더할 것
        for p, t in (("/proc/net/route", ROUTE), ("/proc/net/fib_trie", FIB), ("/proc/net/tcp", TCP), ("/proc/meminfo", "MemAvailable: 1000 kB\n")):
            os.makedirs(os.path.dirname(self.path(p)), exist_ok=True)
            with open(self.path(p), "w") as f:
                f.write(t)

    def output(self, cmd, *, env, user=None, cwd="/", timeout=60):
        self.rendered.append((cmd, env, user))
        name = cmd[cmd.index("-p") + 1]
        return 0, json.dumps({"name": name, "services": {"web": {"image": "x:1", "ports": [{"target": 80, "published": env.get("PORT", "15432"), **({"host_ip": env["BIND_IP"]} if "BIND_IP" in env else {})}],
                                                                 **self.extra}}, "volumes": {"data": {"name": name + "_data"}}}), ""

    def run(self, cmd, log=None, timeout=60, env=None):
        if "compose" not in cmd:
            return super().run(cmd, log, timeout)
        self.calls.append(cmd)
        if log:
            log("ran " + cmd[-1])
        for w, rc in self.fail.items():
            if w in cmd:
                return rc, self.out.get(w, "")
        return 0, ""


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = t.name
        self.fake = StatefulDocker(os.path.join(self.dir, "d.sock")).start()
        self.addCleanup(self.fake.stop)
        self.host = ComposeHost(os.path.join(self.dir, "root"), Docker(self.fake.path, timeout=5))
        self.journal = server.Journal(stream=None)
        self.store = Store(os.path.join(self.dir, "jobs"))
        self.srv = server.BrokerServer(os.path.join(self.dir, "b.sock"), allowed_uids=[os.getuid()], docker=self.host.docker, host=self.host,
                                       settings={"stacks_dir": self.host.path(sj.STACKS)}, journal=self.journal, jobs=self.store)
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def call(self, action, **p):
        return client.call(action, p, path=self.srv.server_address, timeout=5)

    def job(self, kind, **p):
        r = self.call(kind, **p)
        self.assertTrue(r["ok"], r)
        job.Runner(self.store, self.host, self.journal).drain()
        return self.store.get(r["data"]["job"])

    def old(self, name="my-db", template="db-postgres", exposure="local", port=15432, domain=None):
        """0.9 까지의 DAC 가 템플릿으로 만들어 둔 묶음과 같은 파일들을 놓는다."""
        d = os.path.join(self.host.path(sj.STACKS), name)
        os.makedirs(d + "/secrets", mode=0o700)
        with open(d + "/secrets/db_password", "w") as f:
            f.write("Pw" * 12)
        with open(d + "/compose.yaml", "w") as f:
            f.write("services:\n  web:\n    image: x:1\n    ports: ['${BIND_IP}:${PORT}:80']\n")
        ip = {"local": "127.0.0.1", "lan": "192.168.0.10", "internet": "0.0.0.0"}[exposure]
        meta = {"name": name, "template": template, "exposure": exposure, "port": port, "domain": domain, "ip": ip, "created": time.time(), "release": "0123456789abcdef"}
        sj._save_meta(self.host, meta, status="ready")
        cfg = {"name": name, "services": {"web": {"image": "x:1", "ports": [{"target": 80, "published": str(port), "host_ip": ip}]}}, "volumes": {"data": {"name": name + "_data"}}}
        sj.save(self.host, name, cfg, exposure)

    def create(self, **kw):
        """예전 묶음을 놓고 켠다. 다른 시험도 이것을 써서 예전 묶음이 계속 다뤄지는지 함께 본다."""
        self.old(**kw)
        return self.job("docker_stack.start", name=kw.get("name", "my-db"))

    def make(self, **kw):
        return self.job("docker_stack.compose", **{"name": "mine", "text": "services: {web: {image: 'x:1'}}", "exposure": "local", "create": True, "secrets": {}, "version": None, "backup": False, **kw})

    def composed(self):
        """compose 에 넘긴 하위 명령들"""
        return [c[c.index("-f") + 2:] for c in self.host.calls if "compose" in c]

    def password(self, name="my-db"):
        with open(os.path.join(self.host.path(sj.STACKS), name, "secrets", "db_password")) as f:
            return f.read()


class Deny(Base):
    def test_bad_values(self):
        good = {"name": "a", "text": "x", "exposure": "local", "create": True, "secrets": {}, "version": None, "backup": False}
        bad = [{**good, k: v} for k, vs in {"name": ("", "A", "../x", "a/b", "a\n", None, "x" * 41, "-p"), "text": ("", None, 5, "a\0", "x" * (sj.MAX_COMPOSE + 1)),
                                            "exposure": ("all", None, ["lan"]), "create": (None, 1, "yes"), "secrets": (None, [], {"a": "b"}, {"a": {"K": 1}}, {"a": {"K": "x\0"}}, {"a": {"K": "x" * 70000}}), "version": ("", "../x", 1), "backup": (None, 1)}.items() for v in vs]
        for p in [*bad, {**good, "config": {}}, {k: v for k, v in good.items() if k != "exposure"}]:
            with self.subTest(p=str(p)[:80]):
                self.assertEqual(self.call("docker_stack.compose", **p)["code"], "invalid_param")
        for p in ({"name": "a", "confirm": "a"}, {"name": "a", "confirm": "a", "with_data": "yes"}, {"name": "../a", "confirm": "../a", "with_data": True}):
            self.assertEqual(self.call("docker_stack.remove", **p)["code"], "invalid_param")
        self.assertEqual(self.store.ids(), [])

    def test_removed_and_unknown_actions(self):
        """11단계에서 지운 작업과 임의 설정을 넘기는 작업은 요청도 실행도 되지 않는다."""
        for a in ("docker_stack.create", "docker_stack.update", "docker_security.scan_images", "docker_security.images", "docker_security.result", "docker_security.clear", "docker_stack.deploy"):
            self.assertEqual(self.call(a, name="a")["code"], "unknown_action", a)
            with self.assertRaises(JobError):
                jobkinds.validate(a, {"name": "a"})
            self.assertNotIn(a, jobkinds.JOBS)

    def assertRefused(self, code, **kw):
        j = self.make(**kw)
        self.assertEqual((j["state"], j["code"]), ("failed", code), j)
        self.assertEqual(self.composed(), [])

    def test_port_in_use(self):
        self.host.extra = {"ports": [{"target": 80, "published": "8081"}]}   # 다른 프로그램이 듣고 있음 (0x1F91)
        self.assertRefused("port_in_use")
        self.fake.add("other", ports=[{"IP": "0.0.0.0", "PublicPort": 9999, "PrivatePort": 1, "Type": "tcp"}])
        self.host.extra = {"ports": [{"target": 80, "published": "9999"}]}
        self.assertRefused("port_in_use")
        self.assertEqual(sj.load_meta(self.host, "mine"), None)

    def test_other_peoples_names_and_data(self):
        self.fake.add("x-web-1", "exited", labels={sj.PROJECT: "x"})
        self.assertRefused("stack_exists", name="x")
        self.fake.add_volume("y_data")
        self.assertRefused("data_left", name="y")
        os.makedirs(os.path.join(self.host.path(sj.STACKS), "z"))
        self.assertRefused("stack_exists", name="z")

    def test_build_without_internet(self):
        """아는 문구일 때만 인터넷 문제라고 말하고, 원문도 함께 보여 준다."""
        self.host.fail["build"] = 1
        self.host.extra = {"build": {"context": self.host.path(sj.STACKS) + "/mine/app"}}
        for out, code in (("x\nFailed to resolve 'pypi.org' ([Errno -3] Temporary failure in name resolution)", "build_no_network"), ("npm error code EAI_AGAIN", "build_no_network"), ("SyntaxError", "build_failed")):
            self.host.out["build"] = out
            j = self.make()
            self.assertEqual((j["state"], j["code"]), ("failed", code))
            self.assertIn(out.splitlines()[-1], j["detail"])

    def test_no_lan_address(self):
        with open(self.host.path("/proc/net/fib_trie"), "w") as f:
            f.write("")
        self.old(exposure="lan")
        self.assertEqual(self.job("docker_stack.start", name="my-db")["code"], "no_lan")
        self.assertEqual(self.composed(), [])

    def test_unknown_stack(self):
        for kind, p in (("start", {}), ("stop", {}), ("restart", {}), ("remove", {"confirm": "nope", "with_data": True})):
            self.assertEqual(self.job(f"docker_stack.{kind}", name="nope", **p)["code"], "stack_not_found")
        self.assertEqual(self.call("docker_stack.secret", name="nope")["code"], "stack_not_found")

    def test_remove_needs_the_name(self):
        self.create()
        n = len(self.composed())
        self.assertEqual(self.job("docker_stack.remove", name="my-db", confirm="other", with_data=True)["code"], "invalid_param")
        self.assertEqual(len(self.composed()), n)


class Failure(Base):
    def test_failed_start_removes_containers_but_keeps_data(self):
        self.host.fail = {"up": 1}
        self.host.out = {"up": "container mine-web-1 is unhealthy"}
        j = self.make()
        self.assertEqual((j["code"], j["detail"]), ("up_failed", "container mine-web-1 is unhealthy"))
        self.assertEqual(self.composed()[-1], ["down", "--remove-orphans"])
        self.assertEqual(self.call("docker_stack.list")["data"][0]["state"], "failed")
        self.fake.add_volume("mine_data", labels={"dac.managed": "true"})
        self.host.fail = {}
        self.assertEqual(self.make()["state"], "success")   # 같은 이름으로 다시 하면 데이터를 이어서 쓴다

    def test_port_taken_meanwhile(self):
        self.host.fail = {"up": 1}
        self.host.out = {"up": "Error: Bind for 127.0.0.1:15432 failed: port is already allocated"}
        self.assertEqual(self.make()["code"], "port_in_use")

    def test_new_stack_cannot_take_old_template_data(self):
        self.create()
        self.job("docker_stack.remove", name="my-db", confirm="my-db", with_data=False)
        self.assertEqual(self.make(name="my-db")["code"], "data_left")


class Old(Base):
    """예전에 템플릿으로 만든 묶음. 템플릿이 없어도 그대로 다뤄야 한다."""

    def test_all_old_templates_are_listed(self):
        want = {"site": "http://127.0.0.1:18080", "site-https": "https://www.example.com", "blog": "http://127.0.0.1:18080", "app": "http://127.0.0.1:18080", "app-python": "http://127.0.0.1:18080",
                "app-node": "http://127.0.0.1:18080", "app-java": "http://127.0.0.1:18080", "app-scale": "http://127.0.0.1:18080", "db-postgres": "127.0.0.1:18080", "db-mysql": "127.0.0.1:18080", "db-redis": "127.0.0.1:18080"}
        for t in want:
            self.old(name="old-" + t, template=t, port=18080, domain="www.example.com" if t == "site-https" else None)
        rows = self.call("docker_stack.list")["data"]
        self.assertEqual({r["template"]: r["address"] for r in rows}, want)
        self.assertEqual({r["template"] for r in rows if r["login"]}, {"db-postgres", "db-mysql", "db-redis"})
        self.assertFalse(any(r["custom"] for r in rows))

    def test_address_change_renders_the_old_file(self):
        self.old(exposure="lan")
        sj._save_meta(self.host, sj.load_meta(self.host, "my-db"), ip="192.168.0.99")
        self.assertEqual(self.job("docker_stack.start", name="my-db")["state"], "success")
        cmd, env, user = self.host.rendered[0]
        self.assertEqual((user, env["BIND_IP"], env["PORT"], env["HOME"]), ("dac", "192.168.0.10", "15432", "/nonexistent"))
        self.assertEqual(sj.load_cfg(self.host, "my-db")["services"]["web"]["ports"][0]["host_ip"], "192.168.0.10")

    def test_password_is_nowhere_but_the_file(self):
        j, pw = self.create(), "Pw" * 12
        logged = json.dumps([j, self.store.log(j["id"], 0), self.journal.entries, self.host.calls, self.call("docker_stack.list"), self.call("docker_stack.options"), sj.load_cfg(self.host, "my-db")])
        self.assertNotIn(pw, logged)
        self.assertEqual(self.call("docker_stack.secret", name="my-db")["data"], {"user": "app", "database": "app", "password": pw})
        self.assertEqual((self.journal.entries[-1]["action"], self.journal.entries[-1]["target"]), ("docker_stack.secret", "my-db"))
        self.assertNotIn(pw, json.dumps(self.journal.entries))


# ---------------- 정상 동작 ----------------
class Allow(Base):
    def test_runs_the_saved_copy(self):
        j = self.make(exposure="lan")
        self.assertEqual(j["state"], "success", j)
        _cmd, env, user = self.host.rendered[0]
        self.assertEqual((user, env["HOME"], "PORT" in env), ("dac", "/nonexistent", False))
        self.assertEqual([c[0] for c in self.composed()], ["pull", "up"])
        saved = sj._state(self.host, "mine", "compose.json")
        for c in self.host.calls:
            if "compose" in c:
                self.assertEqual((c[0], c[c.index("-f") + 1]), ("/usr/bin/docker", saved))   # 원본이 아니라 저장한 결과로
        cfg = sj.load_cfg(self.host, "mine")
        self.assertEqual((cfg["services"]["web"]["labels"], cfg["volumes"]["data"]["labels"]), ({"dac.managed": "true"},) * 2)
        self.assertEqual(cfg["services"]["web"]["ports"][0]["host_ip"], "127.0.0.1")
        mode = lambda p: stat.S_IMODE(os.stat(p).st_mode)   # noqa: E731
        self.assertEqual((mode(sj._state(self.host, "mine")), mode(saved), mode(os.path.join(self.host.path(sj.STACKS), "mine", "compose.yaml"))), (0o700, 0o600, 0o600))
        self.assertEqual(self.make()["code"], "stack_exists")

    def test_list_states(self):
        self.create()
        state = lambda: self.call("docker_stack.list")["data"][0]["state"]   # noqa: E731
        self.assertEqual(state(), "stopped")
        i = self.fake.add("my-db-db-1", labels={sj.PROJECT: "my-db"})
        for status, want in (("Up 1 second (health: starting)", "starting"), ("Up (healthy)", "running"), ("Up (unhealthy)", "unhealthy")):
            self.fake.containers[i]["_status"] = status
            self.assertEqual(state(), want)

    def test_stop_start_remove(self):
        self.create()
        self.assertEqual(self.job("docker_stack.stop", name="my-db")["state"], "success")
        self.assertEqual(self.job("docker_stack.start", name="my-db")["state"], "success")
        self.assertEqual([c[0] for c in self.composed()][-2:], ["stop", "up"])
        self.job("docker_stack.remove", name="my-db", confirm="my-db", with_data=False)
        self.assertNotIn("--volumes", self.composed()[-1])
        self.assertEqual(self.call("docker_stack.list")["data"], [])
        self.assertEqual(self.password(), "Pw" * 12)   # 데이터를 남기면 비밀번호도 남긴다
        self.make()
        self.job("docker_stack.remove", name="mine", confirm="mine", with_data=True)
        self.assertIn("--volumes", self.composed()[-1])
        self.assertFalse(os.path.exists(os.path.join(self.host.path(sj.STACKS), "mine")) or os.path.exists(sj._state(self.host, "mine")))

    def test_options(self):
        self.fake.add("x", labels={sj.PROJECT: "shop"})
        self.fake.add_volume("old_data")
        d = self.call("docker_stack.options")["data"]
        self.assertEqual((d["names"], d["ports"], d["lan_ip"], d["kept"]), (["old", "shop", "x"], [8081], "192.168.0.10", []))


if __name__ == "__main__":
    unittest.main()
