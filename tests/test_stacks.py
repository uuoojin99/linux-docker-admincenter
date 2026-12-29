"""5-1단계: 서비스 만들기·중지·삭제. 거부와 뒷정리부터. compose 는 실행하지 않고 부른 명령만 기록한다."""
import json
import os
import stat
import tempfile
import threading
import unittest

import _path  # noqa: F401
from broker import job, server
from dac.core import broker_client as client
from dac.engine import jobkinds, stack_jobs as sj
from dac.engine.dockerapi import Docker
from dac.engine.jobs import JobError, Store
from fakecontainers import StatefulDocker
from fakehost import FakeHost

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
        return 0, json.dumps({"name": name, "services": {"web": {"image": "x:1", "ports": [{"target": 80, "published": env["PORT"], "host_ip": env["BIND_IP"]}],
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

    def create(self, **kw):
        return self.job("docker_stack.create", **{"name": "my-db", "template": "db-postgres", "exposure": "local", "port": 15432, "domain": None, "source": None, **kw})

    def composed(self):
        """compose 에 넘긴 하위 명령들"""
        return [c[c.index("-f") + 2:] for c in self.host.calls if "compose" in c]

    def password(self, name="my-db"):
        with open(os.path.join(self.host.path(sj.STACKS), name, "secrets", "db_password")) as f:
            return f.read()


class Deny(Base):
    def test_bad_values(self):
        good = {"name": "a", "template": "site", "exposure": "local", "port": 8080, "domain": None, "source": None}
        bad = [{**good, k: v} for k, vs in {
            "name": ("", "A", "../x", "a/b", "a\n", None, "x" * 41, "-p"), "template": ("../site", "nope", None, ["site"]),
            "exposure": ("all", None, ["lan"]), "port": (0, 80, 70000, "8080", True), "domain": ("a", "http://x.com", "x.com/", "x.com\n", "-a.com", "$(id).com", "x.com {", 5),
            "source": ("x", {}, {"upload": "../x", "entry": None, "port": None}, {"upload": "a" * 32, "entry": "a.py; id", "port": 1}, {"upload": "a" * 32, "entry": "a.py", "port": 0}),
        }.items() for v in vs] + [{**good, "config": {}}, {k: v for k, v in good.items() if k != "port"}]
        for p in bad:
            with self.subTest(p=p):
                self.assertEqual(self.call("docker_stack.create", **p)["code"], "invalid_param")
        for p in ({"name": "a", "confirm": "a"}, {"name": "a", "confirm": "a", "with_data": "yes"}, {"name": "../a", "confirm": "../a", "with_data": True}):
            self.assertEqual(self.call("docker_stack.remove", **p)["code"], "invalid_param")
        self.assertEqual(self.store.ids(), [])
        with self.assertRaises(JobError):
            jobkinds.validate("docker_stack.deploy", {"name": "a", "config": {}})   # 임의 설정을 넘기는 작업은 없다

    def assertRefused(self, code, **kw):
        j = self.create(**kw)
        self.assertEqual((j["state"], j["code"]), ("failed", code), j)
        self.assertEqual(self.composed(), [])
        self.assertEqual(self.host.rendered, [])

    def test_template_rules(self):
        self.assertRefused("invalid_param", exposure="internet")
        self.assertRefused("invalid_param", domain="x.com")
        self.assertRefused("invalid_param", source={"upload": "a" * 32, "entry": None, "port": None})
        self.assertRefused("invalid_param", template="app-python")
        self.assertRefused("invalid_param", template="site-https", exposure="internet", port=None)
        self.assertRefused("invalid_param", template="site-https", exposure="internet", port=9000, domain="x.com")

    def test_port_in_use(self):
        self.assertRefused("port_in_use", port=8081)   # 다른 프로그램이 듣고 있음 (0x1F91)
        self.fake.add("other", ports=[{"IP": "0.0.0.0", "PublicPort": 9999, "PrivatePort": 1, "Type": "tcp"}])
        self.assertRefused("port_in_use", port=9999)
        self.assertEqual(sj.load_meta(self.host, "my-db"), None)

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
        self.host.extra = {"build": {"context": self.host.path(sj.STACKS) + "/my-db/app"}}
        for out, code in (("x\nFailed to resolve 'pypi.org' ([Errno -3] Temporary failure in name resolution)", "build_no_network"), ("npm error code EAI_AGAIN", "build_no_network"), ("SyntaxError", "build_failed")):
            self.host.out["build"] = out
            j = self.create(template="app", port=18000)
            self.assertEqual((j["state"], j["code"]), ("failed", code))
            self.assertIn(out.splitlines()[-1], j["detail"])

    def test_no_lan_address(self):
        with open(self.host.path("/proc/net/fib_trie"), "w") as f:
            f.write("")
        self.assertRefused("no_lan", exposure="lan")

    def test_policy_denial_stops_before_running(self):
        self.host.extra = {"privileged": True, "environment": {"X": "s3cr3t"}}
        j = self.create()
        self.assertEqual((j["code"], j["detail"]), ("policy_denied", "web: privileged"))
        self.assertEqual(self.composed(), [])
        self.assertFalse(os.path.exists(sj._state(self.host, "my-db", "compose.json")))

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
        self.host.out = {"up": "container my-db-db-1 is unhealthy"}
        j = self.create()
        self.assertEqual((j["code"], j["detail"]), ("up_failed", "container my-db-db-1 is unhealthy"))
        self.assertEqual(self.composed()[-1], ["down", "--remove-orphans"])
        self.assertEqual(self.call("docker_stack.list")["data"][0]["state"], "failed")
        first = self.password()
        self.fake.add_volume("my-db_data", labels={"dac.managed": "true"})
        self.host.fail = {}
        self.assertEqual(self.create()["state"], "success")   # 같은 이름으로 다시 하면 비밀번호를 이어서 쓴다
        self.assertEqual(self.password(), first)

    def test_port_taken_meanwhile(self):
        self.host.fail = {"up": 1}
        self.host.out = {"up": "Error: Bind for 127.0.0.1:15432 failed: port is already allocated"}
        self.assertEqual(self.create()["code"], "port_in_use")

    def test_other_template_cannot_take_old_data(self):
        self.create()
        self.job("docker_stack.remove", name="my-db", confirm="my-db", with_data=False)
        self.assertEqual(self.create(template="db-mysql")["code"], "data_left")


class Secrets(Base):
    def test_password_is_nowhere_but_the_file(self):
        j = self.create()
        pw = self.password()
        self.assertEqual(len(pw), 24)
        logged = json.dumps([j, self.store.log(j["id"], 0), self.journal.entries, self.host.calls, [r[:2] for r in self.host.rendered],
                             self.call("docker_stack.list"), self.call("docker_stack.options")])
        with open(sj._state(self.host, "my-db", "compose.json")) as f:
            logged += f.read()
        self.assertNotIn(pw, logged)
        r = self.call("docker_stack.secret", name="my-db")
        self.assertEqual(r["data"], {"user": "app", "database": "app", "password": pw})
        self.assertEqual((self.journal.entries[-1]["action"], self.journal.entries[-1]["target"]), ("docker_stack.secret", "my-db"))
        self.assertNotIn(pw, json.dumps(self.journal.entries))

    def test_file_modes(self):
        self.create()
        mode = lambda p: stat.S_IMODE(os.stat(p).st_mode)   # noqa: E731
        d = os.path.join(self.host.path(sj.STACKS), "my-db")
        self.assertEqual((mode(d), mode(d + "/compose.yaml"), mode(d + "/secrets"), mode(d + "/secrets/db_password")), (0o755, 0o644, 0o700, 0o444))
        self.assertEqual((mode(sj._state(self.host, "my-db")), mode(sj._state(self.host, "my-db", "compose.json"))), (0o700, 0o600))


# ---------------- 정상 동작 ----------------
class Allow(Base):
    def test_create(self):
        j = self.create(exposure="lan")
        self.assertEqual(j["state"], "success", j)
        cmd, env, user = self.host.rendered[0]
        self.assertEqual((user, env["BIND_IP"], env["PORT"], env["HOME"]), ("dac", "192.168.0.10", "15432", "/nonexistent"))
        self.assertEqual([c[0] for c in self.composed()], ["pull", "up"])
        saved = sj._state(self.host, "my-db", "compose.json")
        for c in self.host.calls:
            if "compose" in c:
                self.assertEqual((c[0], c[c.index("-f") + 1]), ("/usr/bin/docker", saved))   # 원본이 아니라 저장한 결과로
        with open(saved) as f:
            cfg = json.load(f)
        self.assertEqual((cfg["services"]["web"]["labels"], cfg["volumes"]["data"]["labels"]), ({"dac.managed": "true"},) * 2)
        self.assertEqual(self.create()["code"], "stack_exists")

    def test_list_states(self):
        self.create()
        state = lambda: self.call("docker_stack.list")["data"][0]["state"]   # noqa: E731
        self.assertEqual(state(), "stopped")
        i = self.fake.add("my-db-db-1", labels={sj.PROJECT: "my-db"})
        for status, want in (("Up 1 second (health: starting)", "starting"), ("Up (healthy)", "running"), ("Up (unhealthy)", "unhealthy")):
            self.fake.containers[i]["_status"] = status
            self.assertEqual(state(), want)
        s = self.call("docker_stack.list")["data"][0]
        self.assertEqual((s["address"], s["web"], s["kind"]), ("127.0.0.1:15432", False, "db"))

    def test_https_site(self):
        j = self.create(name="home", template="site-https", exposure="internet", port=None, domain="www.example.com")
        self.assertEqual(j["state"], "success", j)
        self.assertEqual(self.host.rendered[0][1]["DOMAIN"], "www.example.com")
        self.assertEqual(self.call("docker_stack.list")["data"][0]["address"], "https://www.example.com")

    def test_stop_start_remove(self):
        self.create()
        self.assertEqual(self.job("docker_stack.stop", name="my-db")["state"], "success")
        self.assertEqual(self.job("docker_stack.start", name="my-db")["state"], "success")
        self.assertEqual([c[0] for c in self.composed()][-2:], ["stop", "up"])
        self.job("docker_stack.remove", name="my-db", confirm="my-db", with_data=False)
        self.assertNotIn("--volumes", self.composed()[-1])
        self.assertEqual(self.call("docker_stack.list")["data"], [])
        pw = self.password()
        self.assertEqual(self.create()["state"], "success")
        self.assertEqual(self.password(), pw)
        self.job("docker_stack.remove", name="my-db", confirm="my-db", with_data=True)
        self.assertIn("--volumes", self.composed()[-1])
        self.assertFalse(os.path.exists(os.path.join(self.host.path(sj.STACKS), "my-db")) or os.path.exists(sj._state(self.host, "my-db")))

    def test_options(self):
        self.fake.add("x", labels={sj.PROJECT: "shop"})
        self.fake.add_volume("old_data")
        d = self.call("docker_stack.options")["data"]
        self.assertEqual((d["names"], d["ports"], d["lan_ip"], d["mem_available"]), (["old", "shop"], [8081], "192.168.0.10", 1024000))


if __name__ == "__main__":
    unittest.main()
