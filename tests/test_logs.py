"""19-6단계: 로그의 시각과 기간, 묶음 로그 합치기, 내려받기."""
import os
import socket
import threading
import time
import unittest
from unittest import mock

from waitress.server import create_server

import test_web
from broker import server
from dac.core import broker_client, download, sse
from dac.engine import logs
from fakedocker import wait_until
from test_containers import Base as ContainerBase

SEC = 10 ** 9
P, S = "com.docker.compose.project", "com.docker.compose.service"


class Base(ContainerBase):
    def setUp(self):
        super().setUp()
        self.now = time.time_ns()
        for k in ("GATHER", "SCAN"):
            p = mock.patch.object(logs, k, {"GATHER": .05, "SCAN": .2}[k])
            p.start()
            self.addCleanup(p.stop)

    def add(self, name, rows=(), project="shop", status="running"):
        """rows: [(몇 초 전, 줄)]"""
        i = self.fake.add(name, status=status, labels={P: project, S: name} if project else {})
        self.fake.containers[i]["_tlog"] = [(self.now - int(ago * SEC), 1, text) for ago, text in rows]
        return self.fake.containers[i]

    def read(self, want=None, **p):
        """want 줄을 받을 때까지 읽고 끊는다. 없으면 끝까지."""
        st = broker_client.StreamCall("docker_log.read", p, path=self.srv.server_address, idle=5)
        out = []
        try:
            for ev in st.events():
                if ev is None:
                    self.fail(f"기다렸지만 오지 않음: {out}")
                out.append(ev)
                if want is not None and sum(e.get("event") == "line" for e in out) >= want:
                    break
        finally:
            st.close()
        return out

    def lines(self, *a, **p):
        return [(e["name"], e["line"]) for e in self.read(*a, **p) if e.get("event") == "line"]

    def clean(self):
        self.assertTrue(wait_until(lambda: self.fake.log_streams_open == 0 and self.srv.streams_open == 0, 5))


class Deny(Base):
    def test_bad_values_never_reach_docker(self):
        self.add("web")
        self.fake.requests.clear()
        for p in ({}, {"container": "web", "name": "shop"}, {"container": "../x"}, {"container": 1}, {"name": "../x"}, {"name": "Shop"}, {"name": "a\n"}, {"container": "web", "x": 1}, {"container": "web", "follow": "no"}, {"container": "web", "follow": 0},
                  *({"container": "web", "tail": t} for t in (-1, "10", True, logs.SHOW + 1)), {"container": "web", "follow": False, "tail": logs.FULL + 1}, *({"container": "web", "minutes": m} for m in (0, -1, "5", True, 10 ** 9))):
            self.assertEqual(self.read(**p)[0]["code"], "invalid_param", p)
        self.assertEqual(self.fake.requests, [])

    def test_missing(self):
        for follow in (True, False):
            self.assertEqual(self.read(container="nope", follow=follow)[0]["code"], "container_not_found")
            self.assertEqual(self.read(name="nope", follow=follow)[0]["code"], "stack_not_found")

    def test_other_stacks_do_not_mix_in(self):
        self.add("web", [(1, "mine")])
        self.add("spy", [(1, "other")], project="shop2")
        self.add("alone", [(1, "none")], project=None)
        self.assertEqual(self.lines(name="shop", follow=False), [("web", "mine")])

    def test_view_only_node_can_read(self):
        self.add("web", [(1, "a")])
        self.srv.allowed_uids, self.srv.node_uid = {os.getuid()}, os.getuid()
        ask = mock.patch.object(server, "node_readonly", lambda _host: True)
        ask.start()
        self.addCleanup(ask.stop)
        self.assertEqual(self.lines(name="shop", follow=False), [("web", "a")])


class Read(Base):
    def test_times(self):
        for text, ns, rest in (("2026-01-02T03:04:05.000000007Z hi", 1767323045 * SEC + 7, "hi"), ("2026-01-02T03:04:05.5Z  two", 1767323045 * SEC + SEC // 2, " two"), ("2026-01-02T12:04:05.000000007+09:00 kst", 1767323045 * SEC + 7, "kst"),
                               ("2026-01-02T03:04:05Z", 1767323045 * SEC, ""), ("no time", 5, "no time")):
            self.assertEqual(logs.split(text, 5), (ns, rest), text)

    def test_one_container(self):
        self.add("web", [(7200, "old"), (300, "a"), (1, "b")], project=None)
        ev = self.read(container="web", follow=False)
        self.assertEqual([(e["line"], e["at"]) for e in ev if e["event"] == "line"], [("old", (self.now - 7200 * SEC) // 10 ** 6), ("a", (self.now - 300 * SEC) // 10 ** 6), ("b", (self.now - SEC) // 10 ** 6)])
        self.assertEqual((ev[0]["event"], ev[-1]["event"]), ("start", "end"))
        self.assertEqual([x for _n, x in self.lines(container="web", follow=False, minutes=60)], ["a", "b"])
        self.assertEqual([x for _n, x in self.lines(container="web", follow=False, tail=1)], ["b"])
        self.clean()

    def test_merged_in_time_order(self):
        self.add("shop-web-1", [(5, "w1"), (3, "w2"), (1, "w3")])
        self.add("shop-db-1", [(4, "d1"), (2, "d2")], status="exited")   # 꺼진 것의 로그도 보인다
        self.add("shop-quiet-1")
        ev = self.read(name="shop", follow=False)
        self.assertEqual([(e["name"], e["line"]) for e in ev if e["event"] == "line"], [("shop-web-1", "w1"), ("shop-db-1", "d1"), ("shop-web-1", "w2"), ("shop-db-1", "d2"), ("shop-web-1", "w3")])
        self.assertEqual(sorted(ev[0]["names"]), ["shop-db-1", "shop-quiet-1", "shop-web-1"])

    def test_follow_without_gap_or_repeat(self):
        web, db = self.add("web", [(3, "w1"), (1, "w2")]), self.add("db", [(2, "d1")])
        stop, sent = threading.Event(), []

        def write():
            for n in range(60):
                c = (web, db)[n % 2]
                c["_tlog"].append((time.time_ns(), 1, f"n{n}"))
                sent.append(f"n{n}")
                if stop.wait(.01):
                    return
        th = threading.Thread(target=write)
        th.start()
        try:
            got = [x for _n, x in self.lines(63, name="shop")]
        finally:
            stop.set()
            th.join()
        self.assertEqual(got[:3], ["w1", "d1", "w2"])
        self.assertEqual(sorted(got[3:], key=lambda s: int(s[1:])), [f"n{n}" for n in range(60)])   # 빠지거나 겹치지 않는다
        self.clean()

    def test_restart_and_new_container_are_followed(self):
        web = self.add("web", [(1, "before")])

        def later():
            time.sleep(.3)
            web["State"]["Status"] = "exited"
            time.sleep(.4)
            web["State"]["Status"] = "running"
            web["_tlog"].append((time.time_ns(), 1, "after"))
            self.add("job")["_tlog"].append((time.time_ns(), 2, "new one"))
        th = threading.Thread(target=later)
        th.start()
        self.assertEqual(sorted(self.lines(3, name="shop")), [("job", "new one"), ("web", "after"), ("web", "before")])
        th.join()
        self.clean()

    def test_one_that_keeps_no_logs(self):
        self.add("web", [(1, "a")])
        bad = self.add("mute")["Id"]
        real = self.srv.docker.logs_stream

        def refuse(ref, **kw):
            if ref == bad:
                raise logs.DockerError(500, "configured logging driver does not support reading")
            return real(ref, **kw)
        with mock.patch.object(self.srv.docker, "logs_stream", refuse):
            ev = self.read(name="shop", follow=False)
        self.assertEqual((ev[0]["skipped"], [e["line"] for e in ev if e["event"] == "line"]), (["mute"], ["a"]))

    def test_too_many(self):
        for n in range(logs.MAX + 2):
            self.add(f"c{n:02d}", [(1, "x")])
        ev = self.read(name="shop", follow=False)
        self.assertEqual((len(ev[0]["names"]), ev[0]["skipped"]), (logs.MAX, [f"c{logs.MAX}", f"c{logs.MAX + 1}"]))

    def test_leaving_closes_every_connection(self):
        for n in range(5):
            self.add(f"c{n}", [(1, "x")])
        self.lines(5, name="shop")
        self.clean()
        self.assertTrue(wait_until(lambda: not [t for t in threading.enumerate() if "_follow" in str(getattr(t, "_target", ""))], 5))


class Web(Base):
    def setUp(self):
        super().setUp()
        test_web.auth.set_password("admin", test_web.PW)
        env = mock.patch.dict(os.environ, {"DAC_BROKER_SOCK": self.srv.server_address})
        env.start()
        self.addCleanup(env.stop)
        self.app = test_web.create_app({"TESTING": True})
        self.c = self.app.test_client()
        self.c.post("/login", base_url=test_web.LOCAL, data={"username": "admin", "password": test_web.PW, "csrf_token": test_web.token(self.c.get("/login", base_url=test_web.LOCAL).get_data(as_text=True))})
        self.add("shop-web-1", [(7200, "old"), (2, "hello")])
        self.add("shop-db-1", [(1, "비밀 없음")])

    def get(self, url, **kw):
        r = self.c.get(url, base_url=test_web.LOCAL, **kw)
        if not kw:   # 실제 서버는 다 보내면 닫는다. 시험용 클라이언트는 직접 닫아야 한다
            r.get_data()
            r.close()
        return r

    def test_login_needed(self):
        for u in ("/api/logs/name/shop", "/api/logs/name/shop/file", "/api/logs/container/x/file"):
            self.assertEqual(self.app.test_client().get(u, base_url=test_web.LOCAL).status_code, 401, u)

    def test_file(self):
        r = self.get("/api/logs/name/shop/file")
        rows = r.get_data(as_text=True).splitlines()
        self.assertEqual([x.split(" ", 1)[1] for x in rows], ["shop-web-1 | old", "shop-web-1 | hello", "shop-db-1 | 비밀 없음"])
        self.assertRegex(rows[0], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z ")
        self.assertRegex(r.headers["Content-Disposition"], r"^attachment; filename\*=UTF-8''shop-\d{8}-\d{6}\.log$")
        self.assertEqual(len(self.get("/api/logs/name/shop/file?minutes=60").get_data(as_text=True).splitlines()), 2)
        self.assertEqual([x.split(" ", 1)[1] for x in self.get("/api/logs/container/shop-web-1/file").get_data(as_text=True).splitlines()], ["old", "hello"])
        self.clean()

    def test_file_errors_are_not_files(self):
        for u, code in (("name/nope/file", 404), ("container/nope/file", 404), ("name/..%5Cx/file", 400), ("name/shop/file?minutes=x", 400)):
            r = self.get(f"/api/logs/{u}")
            self.assertEqual((r.status_code, r.is_json), (code, True), (u, r.get_data(as_text=True)))
        for _ in range(download.MAX + 2):   # 실패하거나 그만두어도 자리를 돌려준다
            self.assertEqual(self.get("/api/logs/name/nope/file").status_code, 404)
            r = self.get("/api/logs/name/shop/file", buffered=False)
            r.close()
        self.assertEqual(self.get("/api/logs/name/shop/file").status_code, 200)

    def test_cut_file_says_so(self):
        real = broker_client.StreamCall.events

        def half(call):
            for ev in real(call):
                if ev and ev.get("event") == "end":
                    return
                yield ev
        with mock.patch.object(broker_client.StreamCall, "events", half):
            self.assertIn("---", self.get("/api/logs/name/shop/file").get_data(as_text=True).splitlines()[-1])

    def test_one_stack_is_one_connection(self):
        web = create_server(self.app, host="127.0.0.1", port=0, threads=8)
        threading.Thread(target=web.run, daemon=True).start()
        self.addCleanup(web.close)
        s = socket.create_connection(("127.0.0.1", web.socket.getsockname()[1]), timeout=5)
        s.sendall(f"GET /api/logs/name/shop HTTP/1.1\r\nHost: 127.0.0.1:5100\r\nCookie: {test_web.cookies(self.c)}\r\n\r\n".encode())
        buf = b""
        while b"shop-db-1\", \"stream" not in buf:
            buf += s.recv(65536) or self.fail(buf)
        self.assertTrue(wait_until(lambda: self.fake.log_streams_open == 2))
        self.assertEqual((self.srv.streams_open, sse._slots._value), (1, sse.MAX_STREAMS - 1))
        s.close()
        one = next(iter(self.fake.containers.values()))["_tlog"]

        def gone():   # 끊긴 것은 다음 줄(없으면 15초마다의 확인 줄)을 보낼 때 안다
            one.append((time.time_ns(), 1, "more"))
            return self.fake.log_streams_open == 0 and self.srv.streams_open == 0
        self.assertTrue(wait_until(gone, 5))


del ContainerBase
if __name__ == "__main__":
    unittest.main()
