"""3단계: 컨테이너·이미지 작업. 거부되어야 하는 경우부터."""
import json
import os
import tempfile
import threading
import unittest

import _path  # noqa: F401
from broker import job, server
from dac.core import broker_client as client
from dac.engine import jobkinds, schedule
from dac.engine.dockerapi import Docker
from dac.engine.jobs import JobError, Store
from fakecontainers import SECRET, StatefulDocker
from fakehost import FakeHost

GB = 2 ** 30


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = t.name
        self.fake = StatefulDocker(os.path.join(self.dir, "d.sock")).start()
        self.addCleanup(self.fake.stop)
        self.journal = server.Journal(stream=None)
        self.docker = Docker(self.fake.path, timeout=5)
        self.srv = server.BrokerServer(os.path.join(self.dir, "b.sock"), allowed_uids=[os.getuid()], docker=self.docker,
                                       settings={"stacks_dir": self.dir}, journal=self.journal, jobs=Store(os.path.join(self.dir, "jobs")))
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def call(self, action, **params):
        return client.call(action, params, path=self.srv.server_address, timeout=5)

    def assertCode(self, code, action, **params):
        r = self.call(action, **params)
        self.assertEqual(r.get("code"), code, r)
        return r

    def writes(self):
        return [r for r in self.fake.requests if r[0] != "GET"]


class DenyValues(Base):
    def test_bad_values_never_reach_docker(self):
        i = self.fake.add("web")
        bad = [(f"docker_container.{op}", {"container": c}) for op in ("start", "stop", "restart", "unpause", "inspect", "yaml")
               for c in ("../../info", "", None, "a/b", "a?x=1", "web\n", ["web"], "-f")]
        bad += [("docker_container.stop", {"container": i, "signal": "9"}), ("docker_container.remove", {"container": i}),
                ("docker_container.remove", {"container": i, "confirm": "other"}), ("docker_container.remove", {"container": i, "confirm": "web", "force": True})]
        ref_bad = ("", None, "../x", "nginx:1.27\n", "UPPER/x", "a b", "nginx:", "http://x/y", "a//b", "-x", "nginx@sha256:12")
        bad += [("docker_image.inspect", {"image": r}) for r in ref_bad] + [(f"docker_image.{op}", {"image": r}) for r in ref_bad for op in ("check_update", "hints")]
        bad += [("docker_image.pull", {"image": r}) for r in ref_bad] + [("docker_image.pull", {"image": "nginx:1", "auth": "x"})]
        bad += [("docker_image.remove", {"image": "nginx:1.27"}), ("docker_image.remove", {"image": "nginx:1.27", "confirm": "x"}),
                ("docker_image.tag", {"image": "nginx:1.27", "tag": "bad tag"})]
        for action, p in bad:
            with self.subTest(action=action, p=p):
                self.assertCode("invalid_param", action, **p)
                self.assertEqual(self.journal.entries[-1]["result"], "denied")
        self.assertEqual(self.writes(), [])
        self.assertEqual(self.srv.jobs.ids(), [])



class Gone(Base):
    def test_actions_replaced_by_the_editor(self):
        """14단계에서 지운 작업. 만들기와 고치기는 정책을 거치는 묶음으로만 한다."""
        i = self.fake.add("web")
        for op in ("create", "rename", "update", "kill", "pause"):
            self.assertCode("unknown_action", f"docker_container.{op}", container=i)
        self.assertEqual(self.writes(), [])


class DenyRisky(Base):
    RISKY = {"privileged": {"host": {"Privileged": True}}, "host_network": {"host": {"NetworkMode": "host"}},
             "host_pid": {"host": {"PidMode": "host"}}, "capability": {"host": {"CapAdd": ["SYS_ADMIN"]}},
             "devices": {"host": {"Devices": [{"PathOnHost": "/dev/sda"}]}}, "security_opt": {"host": {"SecurityOpt": ["seccomp=unconfined"]}},
             "docker_socket": {"mounts": [{"Type": "bind", "Source": "/var/run/docker.sock"}]}}

    def test_risky_containers_cannot_be_started_but_can_be_stopped(self):
        for n, (code, kw) in enumerate(self.RISKY.items()):
            i = self.fake.add(f"r{n}", "exited", **kw)
            for op in ("start", "restart"):
                r = self.assertCode("policy_denied", f"docker_container.{op}", container=i)
                self.assertEqual([v["code"] for v in r["detail"]], [code])
                self.assertIn(code, self.journal.entries[-1]["message"])
            self.assertEqual(self.fake.find(i)["State"]["Status"], "exited")
        self.assertEqual(self.writes(), [])
        i = self.fake.add("run", host={"Privileged": True})
        self.assertTrue(self.call("docker_container.stop", container=i)["ok"])
        self.assertEqual(self.call("docker_container.inspect", container=i)["data"]["restricted"], ["privileged"])

    def test_running_container_is_not_removed(self):
        for state in ("running", "paused"):
            i = self.fake.add("c-" + state, state)
            self.assertCode("container_running", "docker_container.remove", container=i, confirm="c-" + state)
        self.assertEqual(self.writes(), [])

    def test_images(self):
        self.fake.add("web")
        self.assertCode("image_in_use", "docker_image.remove", image="nginx:1.27", confirm="nginx:1.27")
        self.fake.image("redis:7")
        self.assertCode("image_tag_exists", "docker_image.tag", image="nginx:1.27", tag="redis:7")


class NoSecrets(Base):
    def test_nowhere(self):
        i = self.fake.add("web")
        out = [self.call("docker_container.list"), self.call("docker_container.inspect", container=i),
               self.call("docker_image.inspect", image="nginx:1.27"), self.call("docker_container.yaml", container=i)]
        for r in out:
            self.assertTrue(r["ok"], r)
        self.assertNotIn(SECRET, json.dumps([out, self.journal.entries]))
        self.assertEqual(out[1]["data"]["env"], ["DB_PASSWORD", "TZ"])


# ---------------- 정상 동작 ----------------
class Allow(Base):
    def test_lifecycle(self):
        i = self.fake.add("web")
        for op, want in (("stop", "exited"), ("stop", "exited"), ("start", "running"),
                         ("restart", "running"), ("stop", "exited")):
            r = self.call(f"docker_container.{op}", container=i[:12])
            self.assertTrue(r["ok"], r)
            self.assertEqual((r["data"]["name"], self.fake.find(i)["State"]["Status"]), ("web", want))
            self.assertEqual(r["commands"], [f"docker {op} web"])
        self.assertTrue(self.call("docker_container.remove", container=i, confirm="web")["ok"])
        self.assertIsNone(self.fake.find(i))
        self.assertIn("v=0", self.writes()[-1][1])   # 저장 데이터는 남긴다
        self.assertCode("container_not_found", "docker_container.start", container=i)

    def test_bulk_twenty_with_some_failures(self):
        """완료 기준: 20개 가운데 일부가 실패해도 항목마다 결과가 맞다."""
        ids = {f"b{n}": self.fake.add(f"b{n}", "exited", host={"Privileged": True} if n % 7 == 3 else None) for n in range(20)}
        for n in (2, 11):
            self.fake.fail[f"b{n}"] = (500, "boom")
        del self.fake.containers[ids["b5"]]
        got = {}

        def run(name):
            r = self.call("docker_container.start", container=ids[name])
            got[name] = "ok" if r["ok"] else r["code"]
        ts = [threading.Thread(target=run, args=(n,)) for n in ids]
        [t.start() for t in ts]
        [t.join() for t in ts]
        want = {n: "ok" for n in ids}
        want.update(b2="docker_error", b11="docker_error", b5="container_not_found", b3="policy_denied", b10="policy_denied", b17="policy_denied")
        self.assertEqual(got, want)
        for n, r in want.items():
            if n != "b5":
                self.assertEqual(self.fake.find(n)["State"]["Status"] == "running", r == "ok", n)

    def test_list_health_and_ports(self):
        i = self.fake.add("web", ports=[{"IP": "0.0.0.0", "PublicPort": 80, "PrivatePort": 80, "Type": "tcp"}, {"PrivatePort": 443, "Type": "tcp"}])
        self.fake.containers[i]["_status"] = "Up 2 minutes (unhealthy)"
        c = self.call("docker_container.list")["data"][0]
        self.assertEqual((c["health"], c["ports"]), ("unhealthy", [{"ip": "0.0.0.0", "public": 80, "private": 80, "proto": "tcp"}]))

    def test_images(self):
        self.fake.add("web")
        row = self.call("docker_image.list")["data"][0]
        self.assertEqual((row["tags"], row["used_by"]), (["nginx:1.27"], ["web"]))
        self.assertEqual(self.call("docker_image.check_update", image="nginx:1.27")["data"]["update"], False)
        self.fake.registry["nginx:1.27"] = "sha256:" + "2" * 64
        self.assertEqual(self.call("docker_image.check_update", image="nginx:1.27")["data"]["update"], True)
        self.assertTrue(self.call("docker_image.tag", image="nginx:1.27", tag="my/web:v1")["ok"])
        self.fake.containers.clear()
        self.assertTrue(self.call("docker_image.remove", image="nginx:1.27", confirm="nginx:1.27")["ok"])


class Hints(Base):
    def test_defaults_from_the_image(self):
        iid = self.fake.image("app:1")
        self.fake.images[iid]["Config"] = {"ExposedPorts": {"8080/tcp": {}, "53/udp": {}, "80/tcp": {}}, "Volumes": {"/data": {}}, "Env": ["A_TOKEN=" + SECRET]}
        self.assertEqual(self.call("docker_image.hints", image="app:1")["data"], {"found": True, "ports": [80, 8080], "volumes": ["/data"]})
        self.assertEqual(self.call("docker_image.hints", image="nope:1")["data"]["found"], False)


class QuietLog(unittest.TestCase):
    """실제 도커에서 찾은 결함: 새 줄이 없는 로그를 보다가 닫으면 internal_error 로 기록됐다."""

    def test_close_while_waiting(self):
        import socket
        from dac.engine.dockerapi import Stream, UnixHTTPConnection
        with tempfile.TemporaryDirectory() as d, socket.socket(socket.AF_UNIX) as s:
            s.bind(d + "/s")
            s.listen()

            def serve():
                c, _ = s.accept()
                c.recv(9999)
                c.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nb\r\n\x01\0\0\0\0\0\0\x03hi\n\r\n")
                c.recv(1)   # 상대가 끊을 때까지 조용히 있는다
                c.close()
            threading.Thread(target=serve, daemon=True).start()
            conn = UnixHTTPConnection(d + "/s", timeout=5)
            conn.request("GET", "/")
            st = Stream(conn, conn.getresponse())
            threading.Timer(0.2, st.close).start()
            self.assertEqual(list(Docker.iter_log_lines(st, False)), [("stdout", "hi")])


class Pull(Base):
    def pull(self, ref="redis:7"):
        h = FakeHost(os.path.join(self.dir, "root"), installed={"docker-ce": "1"})
        h.docker = self.docker
        jid = self.call("docker_image.pull", image=ref)["data"]["job"]
        job.Runner(self.srv.jobs, h, self.journal).drain()
        return self.srv.jobs.get(jid)

    def test_pull(self):
        j = self.pull()
        self.assertEqual((j["state"], j["percent"], j["result"]), ("success", 100, {"image": "redis:7"}), j)
        self.assertIn(("POST", "/v1.44/images/create?fromImage=redis&tag=7"), self.fake.requests)

    def test_no_tag_means_latest_not_all(self):
        self.pull("localhost:5000/a/b")
        self.assertIn("fromImage=localhost%3A5000%2Fa%2Fb&tag=latest", self.writes()[-1][1])

    def test_error_in_stream_is_failure(self):
        self.fake.pull_lines = [{"status": "x"}, {"error": "manifest unknown"}]
        j = self.pull("nope:1")
        self.assertEqual((j["state"], j["code"], j["detail"]), ("failed", "pull_not_found", "manifest unknown"))

    def test_kinds(self):
        with self.assertRaises(JobError):
            jobkinds.validate("docker_image.build", {})
        self.assertEqual(set(jobkinds.SPEC) | set(jobkinds.INTERNAL), set(jobkinds.JOBS))


if __name__ == "__main__":
    unittest.main()
