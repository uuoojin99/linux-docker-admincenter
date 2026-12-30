"""여러 서버: 등록한 뒤의 동작. 준비는 test_nodes.py 와 같다."""
import json
import os
import socket
import threading
import time
import unittest

import _path  # noqa: F401
import test_nodes
from dac import VERSION
from dac.core import audit, nodes
from dac.core.config import dac_home


class Works(test_nodes.Base):
    def test_two_nodes_are_separate(self):
        a, b = self.join("a"), self.join("b")
        ia, ib = a.fake.add("web"), b.fake.add("web")
        self.assertEqual([s["id"] for s in self.api("GET", "/api/servers")[1]["data"]["servers"]], ["local", "a", "b"])
        self.assertEqual(self.api("POST", f"/api/containers/{ib}/stop?server=b")[0], 200)
        self.assertEqual((a.fake.find("web")["State"]["Status"], b.fake.find("web")["State"]["Status"]), ("running", "exited"))
        self.assertIsNotNone(ia)
        e = audit.read(1)[0]
        self.assertEqual((e["host"], e["action"], e["result"]), ("b", "docker_container.stop", "success"))
        j = b.srv.journal.entries[-1]
        self.assertEqual((j["action"], j["user"], a.srv.journal.entries), ("docker_container.stop", "admin", []))
        job = self.api("POST", "/api/images/pull?server=b", {"image": "nginx:1"})[1]["data"]["job"]
        self.assertEqual(self.api("GET", f"/api/jobs/{job}?server=b")[1]["data"]["state"], "queued")
        self.assertEqual(self.code("GET", f"/api/jobs/{job}?server=a"), "job_not_found")

    def test_dead_node_does_not_slow_the_others(self):
        a, b = self.join("a"), self.join("b")
        a.fake.add("web")
        nodes.get("b").disconnect()
        b.stop()
        self.assertEqual(self.code("GET", "/api/overview?server=b"), "node_unreachable")
        # 아무 말도 하지 않는 주소로 바꿔 가장 느린 경우를 만든다
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            s.listen(50)
            rows = nodes.load()
            rows[1]["port"] = s.getsockname()[1]
            (dac_home() / "nodes.json").write_text(json.dumps(rows))
            nodes.get("b").connect_timeout = 2
            self.assertEqual(self.code("GET", "/api/overview?server=b"), "node_unreachable")
            took, ths = [], []
            for _ in range(12):
                def one():
                    c = self.app.test_client()
                    self.login(c)
                    t0 = time.monotonic()
                    self.get("/api/overview?server=b", c)
                    took.append(time.monotonic() - t0)
                ths.append(threading.Thread(target=one))
            [t.start() for t in ths]
            t0 = time.monotonic()
            self.assertEqual(self.api("GET", "/api/overview?server=a")[0], 200)
            self.assertLess(time.monotonic() - t0, 1)
            [t.join(30) for t in ths]
            self.assertLessEqual(sum(x > 1 for x in took), 1, took)      # 다시 연결해 보는 요청은 하나뿐

    def test_back_after_restart(self):
        a = self.join("a")
        nodes.get("a").disconnect()
        a.stop()
        self.assertEqual(self.code("GET", "/api/overview?server=a"), "node_unreachable")
        a.start()
        self.assertEqual(self.api("GET", "/api/overview?server=a")[0], 200)

    def test_twice_and_remove(self):
        a = self.join("a")
        fp = nodes.load()[0]["fingerprint"]
        for name in ("a", "a2"):
            self.assertEqual(self.api("POST", "/api/nodes", {"name": name, "host": "127.0.0.1", "port": a.port, "fingerprint": fp})[0], 409)
        self.assertEqual(self.api("POST", "/api/nodes/remove", {"name": "a", "confirm": "b"})[0], 400)
        self.assertEqual(self.api("POST", "/api/nodes/remove", {"name": "a", "confirm": "a"})[0], 200)
        self.assertEqual((nodes.load(), os.listdir(dac_home() / "ssh/known"), self.code("GET", "/api/overview?server=a")), ([], [], "server_not_found"))
        self.join("a")

    def test_status_and_command(self):
        self.join("a")
        d = self.api("GET", "/api/nodes")[1]["data"]
        self.assertIn(nodes.public_key(), d["install"])
        self.assertEqual(self.api("GET", "/api/nodes/a")[1]["data"]["version"], VERSION)


if __name__ == "__main__":
    unittest.main()
