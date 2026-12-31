"""첫 화면의 조회: 상자에 필요한 것만, 비밀값 없이, 한 번에. 실제 도커는 쓰지 않는다."""
import json
import os
import time
import unittest

import _path  # noqa: F401
from dac.engine import metrics, overview as ov, problems as pb, security, stack_jobs as sj
from fakecontainers import SECRET
from test_stacks import Base as StackBase


class Overview(StackBase):
    def setUp(self):
        super().setUp()
        self.db = self.host.path("/m.db")
        self.srv.settings["metrics_db"] = self.db
        with open(self.host.path("/proc/meminfo"), "w") as f:
            f.write("MemTotal: 4000000 kB\nMemAvailable: 2000000 kB\n")

    def add(self, name, nets=("bridge",), labels=None, status="running", text="Up 3 hours", state=None, **kw):
        i = self.fake.add(name, status, labels={"token": SECRET, **(labels or {})}, **kw)
        self.fake.containers[i]["NetworkSettings"]["Networks"] = {n: {} for n in nets}
        self.fake.containers[i]["_status"] = text
        self.fake.containers[i]["State"].update(state or {})
        return i

    def get(self):
        r = self.call("docker_container.overview")
        self.assertTrue(r["ok"], r)
        return r["data"]

    def by(self):
        return {c["name"]: c for c in self.get()["containers"]}

    # ---------- 거부와 비밀값
    def test_params_and_secrets(self):
        self.assertEqual(self.call("docker_container.overview", x=1)["code"], "invalid_param")
        for p in ({}, {"container": "../x"}, {"container": "a", "x": 1}):
            self.assertEqual(self.call("docker_security.container", **p)["code"], "invalid_param")
        self.assertEqual(self.call("docker_security.container", container="nope")["code"], "container_not_found")
        self.add("a")
        self.assertNotIn(SECRET, json.dumps([self.get(), self.call("docker_security.container", container="a")]))

    def test_removed_actions(self):
        for a in ("docker_topology.get", "docker_stack.diagnose", "docker_stack.log", "docker_security.scan"):
            self.assertEqual(self.call(a)["code"], "unknown_action", a)

    # ---------- 상자
    def test_problems(self):
        db = {"IP": "0.0.0.0", "PublicPort": 5432, "PrivatePort": 5432, "Type": "tcp"}
        for name, kw, want in (
                ("fine", {}, None),
                ("sick", {"text": "Up 1 hour (unhealthy)"}, ("unhealthy", "bad")),
                ("loop", {"status": "restarting"}, ("restarting", "bad")),
                ("oom", {"status": "exited", "text": "Exited (137) 1 hour ago", "state": {"OOMKilled": True, "ExitCode": 137}}, ("oom", "bad")),
                ("crash", {"status": "exited", "text": "Exited (1) 1 hour ago", "state": {"ExitCode": 1}}, ("crashed", "bad")),
                ("stopped", {"status": "exited", "text": "Exited (143) 1 hour ago", "state": {"ExitCode": 143}}, None),
                ("agent", {"mounts": [{"Type": "bind", "Source": "/var/run/docker.sock", "Destination": "/s"}]}, ("docker_socket", "warn")),
                ("priv", {"host": {"Privileged": True}}, ("privileged", "warn")),
                ("pg", {"ports": [db]}, ("db_open", "warn")),
                ("pg-lan", {"ports": [{**db, "IP": "192.168.0.10"}]}, None)):
            self.add(name, **kw)
            p = self.by()[name]["problem"]
            self.assertEqual(p and (p["code"], p["level"]), want, name)
        c = self.by()
        self.assertEqual((c["crash"]["exit"], c["priv"]["restricted"], c["fine"]["restricted"]), (1, True, False))

    def test_who_can_connect(self):
        """화면의 '누가 접속할 수 있나요?'가 쓰는 범위. 모르는 주소는 가장 넓게 본다."""
        port = lambda ip, n: {"IP": ip, "PublicPort": n, "PrivatePort": 80, "Type": "tcp"}   # noqa: E731
        ips = {1001: ("0.0.0.0", "internet"), 1002: ("::", "internet"), 1003: ("8.8.8.8", "internet"), 1004: ("2001:4860::1", "internet"), 1005: ("weird", "internet"), 1006: (None, "internet"),
               1007: ("192.168.0.10", "lan"), 1008: ("10.1.2.3", "lan"), 1009: ("fd00::1", "lan"), 1010: ("127.0.0.1", "local"), 1011: ("::1", "local")}
        self.add("many", ports=[*(port(ip, n) for n, (ip, _s) in ips.items()), {"PrivatePort": 9000, "Type": "tcp"}])   # 여러 개를 함께 연 것
        self.add("closed", ports=[{"PrivatePort": 9000, "Type": "tcp"}])
        self.add("off", status="exited", text="Exited (0) 1 hour ago")
        self.add("host", ["host"])
        c = self.by()
        self.assertEqual({p["public"]: p["scope"] for p in c["many"]["ports"]}, {n: s for n, (_ip, s) in ips.items()})
        self.assertEqual((c["closed"]["ports"], c["off"]["ports"], c["off"]["state"], c["host"]["networks"]), ([], [], "exited", ["host"]))

    def test_box_fields(self):
        self.add("shop-db-1", ["shop_db"], {sj.PROJECT: "shop", "dac.tier": "db"}, mounts=[{"Type": "volume", "Name": "shop_data", "Destination": "/d"}, {"Type": "bind", "Source": "/x"}], host={"Memory": 512 * 2 ** 20})
        self.add("web", ports=[{"IP": "127.0.0.1", "PublicPort": 8080, "PrivatePort": 80, "Type": "tcp"}, {"IP": "::1", "PublicPort": 8080, "PrivatePort": 80, "Type": "tcp"}])
        self.add("worker", labels={"dac.tier": "<script>"})
        c = self.by()
        self.assertEqual((c["web"]["update"], self.get()["updates"]), (None, {"enabled": True, "checked": None}))   # 아직 묻지 않았다
        self.assertEqual((c["shop-db-1"]["tier"], c["shop-db-1"]["stack"], c["shop-db-1"]["volumes"], c["shop-db-1"]["limit"], c["shop-db-1"]["networks"]), ("db", "shop", ["shop_data"], 512 * 2 ** 20, ["shop_db"]))
        self.assertEqual(c["web"]["ports"], [{"public": 8080, "private": 80, "proto": "tcp", "scope": "local"}])   # IPv4 와 IPv6 는 하나로
        self.assertEqual((c["web"]["tier"], c["worker"]["tier"]), ("web", "app"))

    def test_scope(self):
        for ip, want in (("127.0.0.1", "local"), ("::1", "local"), ("192.168.0.1", "lan"), ("0.0.0.0", "internet"), ("::", "internet"), ("8.8.8.8", "internet"), ("", "internet"), (None, "internet"), ("x", "internet")):
            self.assertEqual(security.scope(ip), want, ip)

    # ---------- 숫자
    def test_numbers(self):
        self.add("a")
        d = self.get()   # 지표 파일이 없어도 상자는 나온다
        self.assertEqual((d["containers"][0]["cpu"], d["containers"][0]["history"], d["host"]["cpu"]), (None, [], None))
        self.assertGreater(d["host"]["mem_total"], 0)
        st = metrics.Store(self.db)
        self.addCleanup(st.close)
        now = int(time.time()) // 10 * 10
        for i in range(5):
            st.add(now - 40 + i * 10, {"": {"cpu": 7.0, "mem": 5, "disk": 60.0}, "a": {"cpu": float(i), "mem": 100 + i}})
        d = self.get()
        self.assertEqual((d["containers"][0]["cpu"], d["containers"][0]["mem"], d["containers"][0]["history"], d["host"]["cpu"], d["host"]["disk"]), (4.0, 104, [0, 1, 2, 3, 4], 7.0, 60.0))

    def test_old_numbers_are_not_shown_as_now(self):
        self.add("a")
        st = metrics.Store(self.db)
        self.addCleanup(st.close)
        st.add(int(time.time()) - 300, {"": {"cpu": 7.0, "mem": 5, "disk": 60.0}, "a": {"cpu": 3.0, "mem": 100}})
        d = self.get()
        self.assertEqual((d["containers"][0]["cpu"], d["host"]["cpu"]), (None, None))

    # ---------- 빠르기: 바뀌지 않은 것은 다시 읽지 않는다
    def test_inspects_once_until_the_state_changes(self):
        ids = [self.add(f"c{i}") for i in range(30)]
        n = lambda: sum(m == "GET" and p.endswith("/json") and "/containers/json" not in p for m, p in self.fake.requests)   # noqa: E731
        self.get()
        self.assertEqual(n(), 30)
        self.get()
        self.assertEqual(n(), 30)
        c = self.fake.containers[ids[3]]   # 밖에서 멈춤
        c["State"].update(Status="exited", ExitCode=1)
        c["_status"] = "Exited (1) 1 second ago"
        self.assertEqual((self.by()["c3"]["problem"]["code"], n()), ("crashed", 31))
        del self.fake.containers[ids[4]]
        self.assertNotIn("c4", self.by())

    def test_gone_between_list_and_inspect(self):
        i = self.add("a")
        old = self.fake.handle
        self.fake.handle = lambda m, path, q, b: (404, {"message": "no such container"}) if path == f"/containers/{i}/json" else old(m, path, q, b)
        self.assertEqual(self.get()["containers"], [])

    # ---------- 묶음
    def stack(self):
        return {s["name"]: s for s in self.get()["stacks"]}

    def test_stacks(self):
        self.old()
        self.assertEqual((self.stack()["my-db"]["state"], self.stack()["my-db"]["problem"]), ("stopped", "missing"))   # 컨테이너가 지워졌어도 목록에 남는다
        self.add("my-db-web-1", labels={sj.PROJECT: "my-db"})
        s = self.stack()["my-db"]
        self.assertEqual((s["state"], s["problem"], s["address"], bool(s["login"]), s["has_data"]), ("running", None, "127.0.0.1:15432", True, True))
        self.old(name="site", template="site", exposure="lan")
        self.add("site-web-1", labels={sj.PROJECT: "site"})
        self.assertIsNone(self.stack()["site"]["problem"])
        sj._save_meta(self.host, sj.load_meta(self.host, "site"), ip="192.168.0.99")
        self.assertEqual(self.stack()["site"]["problem"], "address_changed")
        sj._save_meta(self.host, sj.load_meta(self.host, "site"), status="failed")
        self.assertEqual(self.stack()["site"]["problem"], "failed")

    def test_host_warnings(self):
        self.assertEqual(self.get()["host"]["warnings"], [])
        self.host.free = 1
        with open(self.host.path("/proc/meminfo"), "w") as f:
            f.write("MemTotal: 1000000 kB\nMemAvailable: 1000 kB\n")
        self.assertEqual(self.get()["host"]["warnings"], ["disk_low", "memory_low"])

    def test_texts(self):
        from dac.core import i18n
        for lang in i18n.LANGS:
            keys = [f"problem.{c}{x}" for c in (*pb.BAD, *pb.NOTICE, *pb.RISKS, *pb.STACK) for x in ("", ".body")] + [f"problem.{c}" for c in ov.HOST_WARNINGS]
            keys += [f"security.{c}.{x}" for c in security.CHECKS for x in ("title", "fix")]
            self.assertEqual([k for k in keys if k not in i18n.CATALOGS[lang]], [])


del StackBase

if __name__ == "__main__":
    unittest.main()
