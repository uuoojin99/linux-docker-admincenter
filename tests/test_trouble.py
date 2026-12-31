"""17단계: 고장 판정이 두 화면에서 같은지, 고장 난 컨테이너의 마지막 로그. 거부와 비밀값부터. 도커는 가짜다."""
import json
import time
import unittest

import _path  # noqa: F401
from dac.engine import metrics, trouble as tr
from fakecontainers import SECRET
from fakedocker import wait_until
from test_overview import Overview

DEAD = {"status": "exited", "text": "Exited (1) 1 hour ago", "state": {"ExitCode": 1}}



class Trouble(Overview):
    def ask(self, name):
        return self.call("docker_container.trouble", container=name)

    def broken(self, name="job", log=(), **kw):
        i = self.add(name, **{**DEAD, **kw})
        self.fake.containers[i]["_log"] = list(log)
        return self.fake.containers[i]

    def line(self, *log, **kw):
        self.host.troubles = {}
        self.fake.containers.clear()
        self.broken(log=log, **kw)
        r = self.ask("job")
        self.assertTrue(r["ok"], r)
        return r["data"]["line"]

    # ---------- 거부
    def test_bad_values(self):
        for p in ({}, {"container": "../x"}, {"container": None}, {"container": ["a"]}, {"container": "a", "tail": 9999}):
            self.assertEqual(self.call("docker_container.trouble", **p)["code"], "invalid_param", p)
        self.assertEqual(self.ask("nope")["code"], "container_not_found")

    def test_only_broken_ones(self):
        self.add("fine")
        self.add("off", status="exited", state={"ExitCode": 143})
        self.add("agent", mounts=[{"Type": "bind", "Source": "/var/run/docker.sock", "Destination": "/s"}])
        for n in ("fine", "off", "agent"):
            self.assertEqual(self.ask(n)["code"], "not_broken", n)
        self.assertFalse([p for _m, p in self.fake.requests if "/logs" in p])   # 로그를 읽지도 않는다

    # ---------- 비밀값
    def test_secrets_never_leave(self):
        for text in (f"connect failed for {SECRET}", f"DB_PASSWORD={SECRET}", "password: hunter2secret", 'error {"api_key": "hunter2secret"}', "error 'token' => 'hunter2secret'",
                     "failed postgres://app:hunter2secret@db:5432/x", "Authorization: Bearer hunter2secret.abc.def", "error Basic aHVudGVyMnNlY3JldA==", "fail --db-password hunter2secret",
                     "error eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0.hunter2secret", "token ghp_hunter2secret failed", "error \x1b[31mpassword\x1b[0m=hunter2secret",
                     "error password=" + "\x07" + "hunter2secret"):
            got = self.line(text)
            for bad in (SECRET, "hunter2secret", "aHVudGVyMnNlY3JldA"):
                self.assertNotIn(bad, got, text)
            self.assertIn("***", got, text)

    def test_secrets_in_config_and_cut_lines(self):
        c = self.broken(log=["error " + "x" * (tr.LINE - 10) + SECRET, ])   # 잘리는 자리에 걸친 비밀값
        c["State"]["Health"] = {"Status": "unhealthy", "Log": [{"Output": "curl: " + SECRET}]}
        c["State"].update(Status="running", ExitCode=0)
        c["_status"] = "Up (unhealthy)"
        d = self.ask("job")["data"]
        self.assertEqual(d["health"], "curl: ***")
        self.assertNotIn(SECRET[:6], json.dumps(d))
        self.assertEqual(tr.secrets_of({"Config": {"Env": ["A=1", "URL=pg://u:pw123@h/x", "KEY="], "Cmd": ["run", "--token", "abc123", "--api-key=zzz999"]}}), ["pg://u:pw123@h/x", "abc123", "zzz999", "pw123"])

    def test_plain_errors_stay_readable(self):
        for text in ("Error: connect ECONNREFUSED shop-db-1:5432", "ModuleNotFoundError: No module named 'requests'", "KeyError: 'name'", "FATAL: password authentication failed for user \"app\""):
            self.assertEqual(self.line(text), text)

    # ---------- 고르기, 크기, 저장
    def test_picks_the_last_error_line(self):
        self.assertEqual(self.line("Error: boom", "    at main (x.js:1)", "", "Node.js v24"), "Error: boom")
        self.assertEqual(self.line("one", "two"), "two")
        self.assertIsNone(self.line())
        self.assertLessEqual(len(self.line("error " + "가" * 100_000)), tr.LINE + 1)

    def test_kept_for_a_while_and_bounded(self):
        self.broken(log=["error 1"])
        n = lambda: sum("/logs" in p for _m, p in self.fake.requests)   # noqa: E731
        self.ask("job"), self.ask("job")
        self.assertEqual(n(), 1)
        self.fake.find("job")["State"]["FinishedAt"] = "2026-02-02T00:00:00Z"   # 다시 꺼졌다
        self.ask("job")
        self.assertEqual(n(), 2)
        self.host.troubles = {str(i): ((), time.monotonic() + 99, {}) for i in range(tr.MAX)}
        self.ask("job")
        self.assertLessEqual(len(self.host.troubles), tr.MAX)
        self.assertTrue(wait_until(lambda: self.fake.log_streams_open == 0))

    # ---------- 두 화면이 같은 것을 말한다
    def test_five_broken_ones_match_on_both_screens(self):
        MB = 2 ** 20
        self.old(name="site", template="site")   # 컨테이너가 없어진 묶음
        self.add("crash", **DEAD)
        self.add("oom", status="exited", text="Exited (137) 1 hour ago", state={"ExitCode": 137, "OOMKilled": True})
        self.add("sick", text="Up 1 hour (unhealthy)")
        self.add("loop", status="restarting", text="Restarting (1) 3 seconds ago")
        self.add("full", host={"Memory": 100 * MB})
        self.add("roomy", host={"Memory": 100 * MB})
        self.add("agent", mounts=[{"Type": "bind", "Source": "/var/run/docker.sock", "Destination": "/s"}])
        self.add("fine")
        with open(self.host.path("/proc/stat"), "w") as f:
            f.write("cpu  1 0 0 1 0 0 0 0 0 0\n")
        st = metrics.Store(self.db)
        self.addCleanup(st.close)
        self.srv.docker.stats, use = None, {"full": 95 * MB, "roomy": 50 * MB}
        names = {c["Id"]: c["Name"][1:] for c in self.fake.containers.values()}
        self.srv.docker.stats = lambda i: {"cpu_stats": {"cpu_usage": {"total_usage": 1}, "system_cpu_usage": 1}, "memory_stats": {"usage": use.get(names[i], MB)}}
        col = metrics.Collector(self.host, self.srv.docker, st)
        col.disk = lambda: (1, 100)
        now = time.time()
        for i in range(8):
            col.tick(now - 70 + i * 10)
        d = self.get()
        home = {(c["problem"]["code"], c["name"], c["problem"]["level"]) for c in d["containers"] if c["problem"]}
        home |= {(k, s["name"], "bad" if k == "failed" else "warn") for s in d["stacks"] for k in (s["problem"], s["backup"]) if k}
        other = {(a["code"], a["name"], a["level"]) for a in self.call("docker_metric.now")["data"]["alerts"] if not a["ended"]}
        self.assertEqual(home, other)
        self.assertEqual({x for x in home if x[2] == "bad"}, {("crashed", "crash", "bad"), ("oom", "oom", "bad"), ("unhealthy", "sick", "bad"), ("restarting", "loop", "bad")})
        self.assertEqual({x[:2] for x in home if x[2] == "warn"}, {("memory_near", "full"), ("docker_socket", "agent"), ("missing", "site")})
        self.assertTrue(self.by()["sick"]["problem"]["since"])
        self.assertEqual(self.call("docker_alert.count")["data"]["alerts"], 6)   # 늘 있는 위험한 설정은 메뉴의 숫자에 넣지 않는다


for _n in [n for n in dir(Overview) if n.startswith("test_")]:   # 물려받은 시험은 test_overview 가 한다
    if _n not in Trouble.__dict__:
        setattr(Trouble, _n, None)
del Overview

if __name__ == "__main__":
    unittest.main()
