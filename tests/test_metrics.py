"""6단계: 지표·이벤트·알림. 거부와 비밀값부터. 실제 도커에는 접속하지 않는다."""
import gc
import json
import os
import sqlite3
import stat
import tempfile
import threading
import time
import tracemalloc
import unittest
import unittest.mock

import _path  # noqa: F401
from broker import server
from dac.core import broker_client as client, i18n
from dac.engine import metrics as mt
from dac.engine.dockerapi import Docker, DockerUnavailable
from fakecontainers import SECRET, StatefulDocker

T0 = 1_800_000_000 // 3600 * 3600


class FakeHost:
    def __init__(self, root):
        self.root = root
        self.busy = self.idle = 0
        self.used = 50
        self.installed = True
        os.makedirs(root + "/proc")
        self.cpu(0)

    def path(self, p):
        return self.root + p

    def has_dockerd(self):
        return self.installed

    def cpu(self, percent):
        self.busy += percent
        self.idle += 100 - percent
        with open(self.root + "/proc/stat", "w") as f:
            f.write(f"cpu  {self.busy} 0 0 {self.idle} 0 0 0 0 0 0\n")
        with open(self.root + "/proc/meminfo", "w") as f:
            f.write("MemTotal: 1000 kB\nMemFree: 1 kB\nMemAvailable: 400 kB\n")


class StubDocker:
    """값을 바로 정할 수 있는 도커"""

    def __init__(self):
        self.rows, self.values, self.down, self.config = {}, {}, False, {}

    def set(self, name, cid="1", state="running", status="Up", **v):
        self.rows[name] = {"Id": cid + name, "Names": ["/" + name], "State": state, "Status": status}
        self.values[cid + name] = {"cpu": 0, "sys": 0, "mem": 0, "rx": 0, "tx": 0, **v}

    def inspect(self, cid):
        r = next(r for r in self.rows.values() if r["Id"] == cid)
        return {"State": {"Status": r["State"]}, "HostConfig": self.config.get(cid, {})}

    def containers(self):
        if self.down:
            raise DockerUnavailable(ConnectionRefusedError())
        return list(self.rows.values())

    def stats(self, cid):
        v = self.values[cid]
        return {"cpu_stats": {"cpu_usage": {"total_usage": v["cpu"]}, "system_cpu_usage": v["sys"]}, "networks": {"eth0": {"rx_bytes": v["rx"], "tx_bytes": v["tx"]}},
                "memory_stats": {"usage": v["mem"] + 30, "stats": {"inactive_file": 30}}}


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = t.name
        self.host, self.docker = FakeHost(self.dir + "/root"), StubDocker()
        self.path = self.dir + "/metrics.db"
        self.store = mt.Store(self.path)
        self.addCleanup(lambda: self.store.close())
        self.c = mt.Collector(self.host, self.docker, self.store)
        self.c.disk = lambda: (self.host.used, 100)

    def rows(self, table, name):
        return self.store.db.execute(f"SELECT ts, cpu, mem, rx, tx, disk FROM {table} WHERE name=? ORDER BY ts", (name,)).fetchall()

    def alerts(self):
        return self.store.db.execute("SELECT code, name, ended IS NULL FROM alerts ORDER BY id").fetchall()

    def ev(self, action, name="web", at=T0, **attrs):
        self.c.on_event({"Type": "container", "Action": action, "timeNano": int(at * 1e9), "Actor": {"Attributes": {"name": name, **attrs}}})


class Api(Base):
    def setUp(self):
        super().setUp()
        self.fake = StatefulDocker(self.dir + "/d.sock").start()
        self.addCleanup(self.fake.stop)
        self.journal = server.Journal(stream=None)
        self.srv = server.BrokerServer(self.dir + "/b.sock", allowed_uids=[os.getuid()], docker=Docker(self.fake.path), settings={"metrics_db": self.path}, journal=self.journal)
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def call(self, action, **p):
        return client.call(action, p, path=self.srv.server_address, timeout=5)

    def test_bad_values(self):
        for p in ({}, {"name": "a"}, {"name": None, "period": "day"}, {"name": "a' OR 1=1", "period": "day"}, {"name": "@other", "period": "day"},
                  {"name": "", "period": "raw"}, {"name": "", "period": "m1; DROP TABLE raw"}, {"name": "", "period": ["day"]}, {"name": "", "period": "day", "x": 1}):
            self.assertEqual(self.call("docker_metric.query", **p)["code"], "invalid_param", p)
        for i in (None, "1", 0, -1, True, 1.5):
            self.assertEqual(self.call("docker_alert.ack", id=i)["code"], "invalid_param", i)
        self.assertEqual(self.call("docker_alert.ack")["code"], "invalid_param")
        self.assertEqual(self.call("docker_alert.ack", id=99)["code"], "alert_not_found")

    def test_missing_or_broken_db(self):
        self.srv.settings["metrics_db"] = self.dir + "/none.db"
        self.assertEqual(self.call("docker_metric.now")["code"], "metrics_unavailable")
        with open(self.dir + "/bad.db", "w") as f:
            f.write("not a database" * 100)
        self.srv.settings["metrics_db"] = self.dir + "/bad.db"
        self.assertEqual(self.call("docker_metric.now")["code"], "metrics_unavailable")
        self.assertFalse(os.path.exists(self.dir + "/none.db"))

    def test_query_and_ack(self):
        now = time.time()
        self.docker.set("web", status="Up (unhealthy)", mem=100)
        self.c.tick(now - 10)
        self.docker.set("web", status="Up (unhealthy)", mem=100, cpu=50, sys=1000, rx=1000, tx=20)
        self.host.cpu(25)
        self.c.tick(now)
        d = self.call("docker_metric.now")["data"]
        by = {r["name"]: r for r in d["now"]}
        self.assertEqual((by["web"]["cpu"], by["web"]["mem"], by["web"]["rx"], by[""]["mem"], by[""]["cpu"], d["late"]), (5, 100, 100, 600 * 1024, 25, False))
        self.assertGreater(by["@dac"]["mem"], 0)
        q = self.call("docker_metric.query", name="web", period="hour")["data"]
        self.assertEqual((len(q["points"]), q["points"][-1][1:5]), (2, [5, 100, 100, 2]))
        self.assertEqual(self.call("docker_metric.query", name="없음", period="hour")["code"], "invalid_param")
        self.assertEqual(self.call("docker_alert.count")["data"], {"alerts": 1})
        self.assertEqual(self.call("docker_alert.ack", id=d["alerts"][0]["id"])["data"]["name"], "web")
        self.assertEqual((self.call("docker_alert.count")["data"]["alerts"], self.journal.entries[-1]["action"]), (0, "docker_alert.ack"))
        self.c.tick(now + 10)   # 계속되는 동안에는 다시 알리지 않는다
        self.assertEqual(self.call("docker_alert.count")["data"]["alerts"], 0)

    def test_points_are_limited(self):
        now = int(time.time())
        with self.store.db as db:
            for table, step, n in (("raw", 10, 8640), ("m1", 60, 10080), ("h1", 3600, 2160)):
                db.executemany(f"INSERT INTO {table} VALUES ('', ?, 1, 1, 1, 1, 1)", [(now - i * step,) for i in range(n)])
        for period in mt.PERIODS:
            self.assertLessEqual(len(self.call("docker_metric.query", name="", period=period)["data"]["points"]), 361, period)

    def test_real_client(self):
        """도커 API 로 실제 요청하는 경로"""
        self.fake.add("db")
        c = mt.Collector(self.host, Docker(self.fake.path), self.store)
        c.tick(T0)
        c.tick(T0 + 10)
        self.assertEqual(self.rows("raw", "db")[-1][1:3], (10.0, 70.0))
        t = threading.Thread(target=c._events, daemon=True)
        t.start()
        for _ in range(100):
            if self.store.last_event():
                break
            time.sleep(0.02)
        c.stop.set()
        self.assertEqual(self.store.db.execute("SELECT name, action, code FROM events").fetchall(), [("db", "die", 1)])


class Collect(Base):
    def test_events_keep_no_secrets(self):
        self.ev("start", image="x", PASSWORD=SECRET)
        self.ev("die", at=T0 + 1, exitCode="1", label=SECRET)
        self.ev("health_status: unhealthy", at=T0 + 2)
        for bad in ("exec_create: sh -c " + SECRET, "exec_die", "attach", "health_status: " + SECRET, ""):
            self.ev(bad, at=T0 + 3)
        self.ev("start", name="../x", at=T0 + 4)
        self.c.on_event({"Type": "image", "Action": "start", "Actor": {"Attributes": {"name": "x"}}})
        self.c.on_event({})
        self.ev("start")   # 다시 접속하면 같은 것이 또 올 수 있다
        self.assertEqual(self.store.db.execute("SELECT name, action, code FROM events ORDER BY ns").fetchall(), [("web", "start", None), ("web", "die", 1), ("web", "unhealthy", None)])
        self.store.db.commit()
        for f in os.listdir(self.dir):
            if f.startswith("metrics"):
                with open(os.path.join(self.dir, f), "rb") as fh:
                    self.assertNotIn(SECRET.encode(), fh.read())
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)

    def test_restart_and_recreate_do_not_spike(self):
        self.docker.set("web", cpu=1000, sys=10000, rx=5000, tx=5000)
        self.c.tick(T0)
        self.docker.set("web", cpu=10, sys=11000, rx=5, tx=5)      # 재시작: 값이 줄어듦
        self.c.tick(T0 + 10)
        self.docker.set("web", cid="2", cpu=9000, sys=12000, rx=9000, tx=9000)   # 새로 만듦: ID 가 다름
        self.c.tick(T0 + 20)
        self.assertEqual([r[1:2] + r[3:5] for r in self.rows("raw", "web")], [(None, None, None)] * 3)

    def test_container_vanishes_while_collecting(self):
        self.docker.set("web")
        self.docker.set("gone")
        del self.docker.values["1gone"]
        self.c.tick(T0)
        self.assertEqual((len(self.rows("raw", "web")), self.rows("raw", "gone")), (1, []))

    def test_averages_and_retention(self):
        for i in range(0, 7300, 10):
            self.host.used = 10 if i % 60 < 30 else 20
            self.c.tick(T0 + i)
        m = self.rows("m1", "")
        self.assertEqual((len(m), {r[5] for r in m}, m[0][0], self.rows("h1", "")[0][5], len(self.rows("h1", ""))), (121, {15.0}, T0, 15.0, 2))
        self.c.tick(T0 + 86400 + 1000)
        self.assertGreaterEqual(self.rows("raw", "")[0][0], T0 + 1000)
        self.assertEqual(self.rows("m1", "")[0][0], T0)
        self.c.tick(T0 + 9 * 86400)
        self.assertEqual((len(self.rows("m1", "")), self.rows("h1", "")[0][0]), (0, T0))
        self.c.tick(T0 + 101 * 86400)
        self.assertEqual(self.rows("h1", ""), [])

    def test_alerts_open_and_close(self):
        self.docker.set("web", status="Up (unhealthy)")
        self.c.tick(T0)
        self.docker.set("web", status="Up (healthy)")
        self.c.tick(T0 + 10)
        self.docker.set("web", status="Up (unhealthy)")
        self.c.tick(T0 + 20)
        self.assertEqual(self.alerts(), [("unhealthy", "web", 0), ("unhealthy", "web", 1)])
        self.docker.rows.clear()   # 지우면 닫힌다
        self.c.tick(T0 + 30)
        self.assertEqual([a[2] for a in self.alerts()], [0, 0])

    def test_crash_loop_and_oom(self):
        self.docker.set("web")
        for i, code in enumerate((0, 137, 143, 1, 1)):
            self.ev("die", at=T0 + i, exitCode=str(code))
        self.c.tick(T0 + 10)
        self.assertEqual(self.alerts(), [])   # 정상 종료는 세지 않는다
        self.ev("die", at=T0 + 11, exitCode="1")
        self.ev("oom", at=T0 + 12)
        self.c.tick(T0 + 20)
        self.assertEqual({a[0] for a in self.alerts()}, {"restarting"})   # 가장 급한 것 하나만
        self.c.tick(T0 + 700)
        self.assertEqual({(a[0], a[2]) for a in self.alerts()}, {("restarting", 0), ("oom_recent", 1)})   # 다시 켜져 있으면 고장은 아니다
        self.c.tick(T0 + 3700)
        self.assertEqual(self.store.open_alerts(), set())

    def test_memory_near_needs_a_minute(self):
        self.docker.set("web", mem=95)
        self.docker.config["1web"] = {"Memory": 100}
        seen = []
        for i in range(9):
            self.docker.values["1web"]["mem"] = 95 if i != 8 else 89
            self.c.tick(T0 + i * 10)
            seen.append(("memory_near", "web") in self.store.open_alerts())
        self.assertEqual(seen, [False] * 6 + [True, True, False])
        self.docker.set("free", mem=10 ** 9)   # 제한이 없으면 표시하지 않는다
        for i in range(9, 18):
            self.c.tick(T0 + i * 10)
        self.assertNotIn(("memory_near", "free"), self.store.open_alerts())

    def test_unreadable_details_keep_the_last_judgement(self):
        self.docker.set("web", status="Up (unhealthy)")
        self.c.tick(T0)
        self.host.seen = {}
        with unittest.mock.patch.object(self.docker, "inspect", side_effect=DockerUnavailable(TimeoutError())):
            self.c.tick(T0 + 10)
        self.assertEqual(self.store.open_alerts(), {("unhealthy", "web")})
        self.assertEqual(len(self.rows("raw", "web")), 2)   # 지표는 계속 모은다

    def test_disk_does_not_flap(self):
        seen = []
        for i, used in enumerate((79, 80, 79, 78, 77, 79)):
            self.host.used = used
            self.c.tick(T0 + i * 10)
            seen.append(len(self.store.open_alerts()))
        self.assertEqual(seen, [0, 1, 1, 1, 0, 0])

    def test_docker_down_and_back(self):
        self.docker.set("web", status="Up (unhealthy)")
        self.c.tick(T0)
        self.docker.down = True
        self.c.tick(T0 + 10)
        self.assertEqual(self.store.open_alerts(), {("unhealthy", "web"), ("docker_down", "")})
        self.assertEqual(len(self.rows("raw", "")), 2)   # 서버 값은 계속 모은다
        self.docker.down = False
        self.c.tick(T0 + 20)
        self.assertEqual(self.store.open_alerts(), {("unhealthy", "web")})
        self.docker.down, self.host.installed = True, False   # 도커를 설치하지 않은 것은 문제가 아니다
        self.c.tick(T0 + 30)
        self.assertNotIn(("docker_down", ""), self.store.open_alerts())

    def test_broken_file_starts_over(self):
        self.store.close()
        for f in os.listdir(self.dir):
            if f.startswith("metrics.db-"):
                os.unlink(os.path.join(self.dir, f))
        with open(self.path, "w") as f:
            f.write("garbage" * 1000)
        self.store = self.c.store = mt.Store(self.path)
        self.c.tick(T0)
        self.assertTrue(os.path.exists(self.path + ".broken") and self.rows("raw", ""))

    def test_collector_survives_errors(self):
        def boom(*_a):
            n.append(1)
            if len(n) > 2:
                self.c.stop.set()
            raise sqlite3.OperationalError("disk full")
        n, self.store.add, said = [], boom, []
        self.c._say = lambda m: said.append(m)
        with unittest.mock.patch.object(mt, "STEP", 0.01):
            self.c._loop()
        self.assertEqual(len(n), 3)
        self.assertIn("disk full", said[0])

    def test_a_day_does_not_grow_memory(self):
        """24시간 분량(8640번)을 빨리 돌린다. 첫 한 시간 뒤와 끝을 비교한다."""
        for i in range(10):
            self.docker.set(f"c{i}")
        self.store.db.execute("PRAGMA synchronous=OFF")
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        for i in range(8640):
            for v in self.docker.values.values():
                v.update(cpu=v["cpu"] + 5, sys=v["sys"] + 100, rx=v["rx"] + 7)
            if i % 50 == 0:
                self.ev("start", name=f"c{i % 10}", at=T0 + i * 10)
            self.c.tick(T0 + i * 10)
            if i == 360:
                gc.collect()
                first = tracemalloc.get_traced_memory()[0]
        gc.collect()
        self.assertLess(tracemalloc.get_traced_memory()[0] - first, 200_000)
        self.assertEqual(len(self.rows("raw", "c0")), 8640)
        self.assertLess(os.path.getsize(self.path), 20 * 2 ** 20)

    def test_texts(self):
        for lang in i18n.LANGS:
            keys = [f"alert.{a}.{k}" for a in mt.ALERTS for k in ("title", "body")] + [f"monitor.period.{p}" for p in mt.PERIODS]
            keys += [f"event.{e}" for e in (*mt.EVENTS, "healthy", "unhealthy") if e != "health_status"]
            self.assertEqual([k for k in keys if k not in i18n.CATALOGS[lang]], [])


if __name__ == "__main__":
    unittest.main()
