"""여러 서버: 등록·해제, 보기만, 버전 차이, 꺼진 노드. 거부되어야 하는 경우부터.

노드마다 가짜 도커, 중개 서비스, 진짜 sshd(지금 계정, 127.0.0.1 의 빈 포트)를 띄운다. 서버의 ssh 설정은 건드리지 않는다.
"""
import getpass
import json
import os
import shutil
import threading
import time
import unittest
from unittest import mock

import _path  # noqa: F401
import test_web
from broker import server
from dac import VERSION
from dac.core import audit, nodes, ssh_target
from dac.core.config import dac_home
from dac.engine import actions
from dac.engine.dockerapi import Docker
from dac.engine.jobs import Store
from fakecontainers import StatefulDocker
from fakehost import fake_host
from sshnode import SSHD, Node, keygen


class Reads(unittest.TestCase):
    def test_what_a_view_only_node_accepts(self):
        """새 작업을 더하면 여기서 걸린다. 바꾸는 작업이나 비밀값을 보여 주는 작업은 넣지 않는다."""
        got = {k for k, a in actions.REGISTRY.items() if a.quiet is True or k in server.READS}
        want = """docker_alert.count docker_backup.list docker_backup.schedules docker_broker.ping docker_container.inspect docker_container.list docker_container.logs
            docker_container.overview docker_container.trouble docker_container.yaml docker_engine.check docker_engine.status docker_image.check_update docker_image.hints docker_image.inspect docker_image.list docker_image.update_status docker_import.preview
            docker_job.get docker_job.list docker_log.read docker_metric.now docker_metric.query docker_network.list docker_node.info docker_registry.list docker_security.container docker_security.engine docker_stack.history docker_stack.list
            docker_stack.options docker_stack.source docker_stack.version docker_system.cleanup_preview docker_volume.files docker_volume.folders docker_volume.list docker_volume.sizes"""
        self.assertEqual(got, set(want.split()))


@unittest.skipUnless(os.path.exists(SSHD), "openssh-server 가 없음")
class Base(test_web.Base):
    def setUp(self):
        super().setUp()
        for x in ("nodes.json", "ssh"):
            p = dac_home() / x
            shutil.rmtree(p) if p.is_dir() else p.unlink(missing_ok=True)
        nodes._targets.clear()
        u = mock.patch.object(nodes, "USER", getpass.getuser())
        u.start()
        self.addCleanup(u.stop)
        self.addCleanup(lambda: [nodes.get(n).disconnect() for n in nodes.names()])
        self.login()
        self.machines = {}

    def machine(self, name):
        d = self.enterTemp()
        fake = StatefulDocker(d + "/d.sock").start()
        host = fake_host(d, fake.path)
        srv = server.BrokerServer(d + "/b.sock", allowed_uids=[4242], node_uid=os.getuid(), docker=Docker(fake.path), settings={"stacks_dir": d}, host=host,
                                  journal=server.Journal(stream=None), jobs=Store(d + "/jobs"))
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        os.mkdir(d + "/n")
        node = Node(d + "/n", srv.server_address, pub=nodes.public_key())
        for f in (node.stop, fake.stop, srv.server_close, srv.shutdown):
            self.addCleanup(f)
        node.fake, node.srv, node.host = fake, srv, host
        self.machines[name] = node
        return node

    def enterTemp(self):
        import tempfile
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        return t.name

    def api(self, method, path, body=None):
        r = self.send(method, path, body) if method != "GET" else self.get(path)
        return r.status_code, r.get_json()

    def join(self, name):
        n = self.machines.get(name) or self.machine(name)
        fp = self.api("POST", "/api/nodes/scan", {"host": "127.0.0.1", "port": n.port})[1]["data"]["fingerprint"]
        st, r = self.api("POST", "/api/nodes", {"name": name, "host": "127.0.0.1", "port": n.port, "fingerprint": fp})
        self.assertEqual(st, 200, r)
        return n

    def code(self, *a):
        return self.api(*a)[1]["code"]


class NoSSH(unittest.TestCase):
    """SSH 프로그램이 없는 서버: 원인 모를 오류가 아니라 설치할 것을 알려 준다."""

    def test_keygen(self):
        with self.assertRaises(nodes.NodeError) as c:
            nodes._run(["/nonexistent/ssh-keygen"])
        self.assertEqual(c.exception.code, "ssh_missing")

    def test_ssh(self):
        with self.assertRaises(ssh_target.NodeError) as c:
            ssh_target.Channel(["/nonexistent/ssh"], 60)
        self.assertEqual(c.exception.code, "ssh_missing")


class Deny(Base):
    def test_login_needed(self):
        c = self.app.test_client()
        for p in ("/api/nodes", "/api/nodes/a", "/api/overview?server=a"):
            self.assertEqual(self.get(p, c).status_code, 401, p)
        self.assertEqual(self.send("POST", "/api/nodes", {}, csrf=False).status_code, 400)

    def test_bad_values_run_nothing(self):
        ok = {"name": "a", "host": "h.example", "port": 22, "fingerprint": "SHA256:" + "A" * 43}
        with mock.patch.object(nodes.subprocess, "run") as run:
            for k, vals in {"name": ("local", "A", "a/b", "../x", "", None, "-a", 1, "a" * 40), "host": ("-oProxyCommand=id", "h;id", "", "a b", "h\n", None, "[::1]"),
                            "port": (0, "22", 70000, None, True), "fingerprint": ("", None, "MD5:x", "SHA256:x")}.items():
                for v in vals:
                    st, r = self.api("POST", "/api/nodes", {**ok, k: v})
                    self.assertEqual((st, r["code"], r["detail"]), (400, "invalid_param", k), v)
                    if k in ("host", "port"):
                        self.assertEqual(self.code("POST", "/api/nodes/scan", {**{a: ok[a] for a in ("host", "port")}, k: v}), "invalid_param")
            run.assert_not_called()
        self.assertEqual(nodes.load(), [])

    def test_fingerprint_must_match(self):
        n = self.machine("a")
        st, r = self.api("POST", "/api/nodes", {"name": "a", "host": "127.0.0.1", "port": n.port, "fingerprint": "SHA256:" + "A" * 43})
        self.assertEqual((r["code"], nodes.load()), ("node_host_key", []))
        self.assertEqual(n.srv.journal.entries, [])

    def test_key_not_registered(self):
        n = self.machine("a")
        Node.write(n.d + "/auth", "")
        fp = nodes.scan("127.0.0.1", n.port)
        self.assertEqual(self.code("POST", "/api/nodes", {"name": "a", "host": "127.0.0.1", "port": n.port, "fingerprint": fp}), "node_auth")
        self.assertEqual((nodes.load(), os.listdir(dac_home() / "ssh" / "known")), ([], []))
        self.assertEqual([(e["action"], e["result"]) for e in audit.read(1)], [("docker_node.add", "denied")])

    def test_changed_host_key(self):
        n = self.join("a")
        nodes.get("a").disconnect()
        n.stop()
        for f in ("host", "host.pub"):
            os.unlink(f"{n.d}/{f}")
        keygen(n.d + "/host")
        n.start()
        before = (dac_home() / "ssh/known/a").read_text()
        for _ in range(2):
            self.assertEqual(self.code("GET", "/api/overview?server=a"), "node_host_key")
        self.assertEqual((dac_home() / "ssh/known/a").read_text(), before)
        i = n.fake.add("web")
        self.assertEqual(self.code("POST", f"/api/containers/{i}/stop?server=a"), "node_host_key")
        self.assertEqual(n.fake.find("web")["State"]["Status"], "running")

    def test_unknown_server_is_never_the_local_one(self):
        for p in ("/api/overview?server=x", "/api/images?server=x", "/api/overview?server=../a", "/api/nodes/x"):
            self.assertEqual(self.api("GET", p)[1]["code"], "server_not_found", p)
        self.assertEqual(self.get("/images?server=x").status_code, 404)

    def test_view_only_node(self):
        n = self.machine("a")
        os.makedirs(n.host.path("/etc/dac"), exist_ok=True)
        Node.write(n.host.path(server.NODE_READONLY), "")
        self.join("a")
        i = n.fake.add("web")
        d = self.api("GET", "/api/overview?server=a")[1]["data"]
        self.assertEqual((d["view"], d["state"], [c["name"] for c in d["containers"]]), ("readonly", "ready", ["web"]))
        self.assertEqual(self.code("POST", f"/api/containers/{i}/stop?server=a"), "node_readonly")
        self.assertEqual(n.srv.journal.entries, [])       # 중앙에서 막힘
        t = nodes.get("a")
        for act, p in (("docker_container.stop", {"container": i}), ("docker_stack.reveal", {}), ("docker_stack.secret", {}), ("docker_image.pull", {"image": "a:1"}), ("docker_alert.ack", {"id": 1}),
                       ("docker_volume.fetch", {}), ("docker_volume.begin", {}), ("docker_volume.upload", {}), ("docker_transfer.part", {}), ("docker_transfer.read", {}), ("docker_transfer.cancel", {}), ("docker_backup.fetch", {})):
            self.assertEqual(t.raw(act, p)["code"], "node_readonly", act)       # 중앙을 믿지 않고 노드도 막는다
        self.assertEqual({e["message"] for e in n.srv.journal.entries}, {"node_readonly"})
        self.assertEqual(n.fake.find("web")["State"]["Status"], "running")

    def test_other_version_is_view_only(self):
        n = self.join("a")
        i = n.fake.add("web")
        self.api("GET", "/api/overview?server=a")
        nodes.get("a").info_was["version"] = "0.1"
        self.assertEqual(self.api("GET", "/api/overview?server=a")[1]["data"]["view"], "version")
        self.assertEqual(self.api("POST", f"/api/containers/{i}/stop?server=a")[0], 409)
        self.assertEqual(n.fake.find("web")["State"]["Status"], "running")

    def test_private_key_stays_private(self):
        self.join("a")
        with open(dac_home() / "ssh/id_ed25519", encoding="ascii") as f:
            secret = f.read().splitlines()[2]
        self.assertEqual(os.stat(dac_home() / "ssh/id_ed25519").st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(dac_home() / "ssh").st_mode & 0o777, 0o700)
        seen = json.dumps([self.api("GET", "/api/nodes")[1], self.api("GET", "/api/nodes/a")[1], audit.read(50)]) + self.get("/nodes").get_data(as_text=True)
        self.assertNotIn(secret, seen)


if __name__ == "__main__":
    unittest.main()
