"""7단계: 구성도. 비밀값, 위험 표시, 연결이 실제 네트워크와 같은지."""
import json
import os
import unittest

import _path  # noqa: F401
from dac.core import i18n
from dac.engine import stack_jobs as sj, topology as tp
from fakecontainers import SECRET
from test_stacks import Base as StackBase


class Topology(StackBase):
    def add(self, name, nets=("bridge",), labels=None, **kw):
        i = self.fake.add(name, labels={"token": SECRET, **(labels or {})}, **kw)
        self.fake.containers[i]["NetworkSettings"]["Networks"] = {n: {} for n in nets}
        return i

    def get(self):
        return self.call("docker_topology.get")["data"]

    def names(self, d):
        by = {c["id"]: c["name"] for c in d["containers"]}
        return {(by[x["from"]], by[x["to"]], *x["networks"]) for x in d["links"]}

    def test_params_and_secrets(self):
        self.assertEqual(self.call("docker_topology.get", x=1)["code"], "invalid_param")
        self.add("a")
        self.assertNotIn(SECRET, json.dumps(self.call("docker_topology.get")))

    def test_three_tier_is_drawn_like_the_networks(self):
        """완료 기준: 웹→앱→DB 만 연결되고 웹→DB 선은 없다."""
        p = {sj.PROJECT: "shop"}
        self.add("shop-db-1", ["shop_db"], {**p, "dac.tier": "db"}, mounts=[{"Type": "volume", "Name": "shop_data", "Destination": "/d"}, {"Type": "bind", "Source": "/x"}])
        self.add("shop-web-1", ["shop_front", "shop_app"], {**p, "dac.tier": "web"}, ports=[{"IP": "127.0.0.1", "PublicPort": 8080, "PrivatePort": 80, "Type": "tcp"}])
        self.add("shop-app-1", ["shop_app", "shop_db"], {**p, "dac.tier": "app"}, status="exited")
        self.add("other", ["none"])
        d = self.get()
        self.assertEqual(self.names(d), {("shop-web-1", "shop-app-1", "shop_app"), ("shop-app-1", "shop-db-1", "shop_db")})
        by = {c["name"]: c for c in d["containers"]}
        self.assertEqual((by["shop-db-1"]["volumes"], by["shop-web-1"]["ports"][0]["scope"], by["shop-app-1"]["state"]), (["shop_data"], "local", "exited"))
        self.assertFalse(any(c["guessed"] for c in d["containers"] if c["stack"]))

    def test_guess_is_marked(self):
        self.add("pg", ports=[{"PrivatePort": 5432, "Type": "tcp"}])
        self.add("front", ports=[{"IP": "::", "PublicPort": 80, "PrivatePort": 80, "Type": "tcp"}])
        self.add("worker", labels={"dac.tier": "<script>"})
        self.assertEqual([(c["name"], c["tier"], c["guessed"]) for c in self.get()["containers"]], [("front", "web", True), ("pg", "db", True), ("worker", "app", True)])

    def test_risks(self):
        self.add("pg", ports=[{"IP": "0.0.0.0", "PublicPort": 5432, "PrivatePort": 5432, "Type": "tcp"}])
        self.add("pg2", ports=[{"IP": "192.168.0.10", "PublicPort": 5433, "PrivatePort": 5432, "Type": "tcp"}])
        self.add("agent", mounts=[{"Type": "bind", "Source": "/var/run/docker.sock", "Destination": "/s"}])
        self.add("net", ["host"], host={"NetworkMode": "host"})
        self.assertEqual({c["name"]: c["risks"] for c in self.get()["containers"]}, {"pg": ["db_open"], "pg2": [], "agent": ["docker_socket"], "net": ["host_network"]})

    def test_scope(self):
        for ip, want in (("127.0.0.1", "local"), ("::1", "local"), ("192.168.0.1", "lan"), ("0.0.0.0", "internet"), ("::", "internet"), ("8.8.8.8", "internet"), ("", "internet"), (None, "internet"), ("x", "internet")):
            self.assertEqual(tp._scope(ip), want, ip)

    def test_scaled_service_missing_one(self):
        """앱 2개 중 하나가 꺼지면 일부만 실행 중으로 본다."""
        os.makedirs(sj._state(self.host, "s"))
        with open(sj._state(self.host, "s", "compose.json"), "w") as f:
            json.dump({"services": {"web": {}, "app": {"scale": 2}, "x": {"deploy": {"replicas": 3}}}}, f)
        self.assertEqual(sj._count(self.host, "s"), 6)

    def test_texts(self):
        for lang in i18n.LANGS:
            keys = [f"topology.risk.{r}" for r in tp.RISKS] + [f"topology.col.{c}" for c in (*tp.TIERS, "user", "volume")]
            self.assertEqual([k for k in keys if k not in i18n.CATALOGS[lang]], [])


del StackBase

if __name__ == "__main__":
    unittest.main()
