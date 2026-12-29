"""정식 중개 서비스(broker/, dac/engine): 거부되어야 하는 경우부터 (CLAUDE.md 보안 규칙 1~3, 5, 9)."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest

import _path
from broker import server
from dac.core import broker_client as client
from dac.engine import actions
from dac.engine.dockerapi import Docker, DockerError
from dac.engine.jobs import Store
from fakehost import FakeHost
from fakedocker import FakeDocker, wait_until

NAME = "dacverify-b"
SECRET = "s3cr3t-value-123"


class Base(unittest.TestCase):
    allowed = None      # None = 지금 시험 계정
    docker_up = True

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.fake = FakeDocker(os.path.join(d, "docker.sock"))
        if self.docker_up:
            self.fake.start()
        self.sock = os.path.join(d, "broker.sock")
        self.stacks = os.path.join(d, "stacks")
        os.makedirs(self.stacks)
        self.journal = server.Journal(stream=None)
        path = self.fake.path if self.docker_up else os.path.join(d, "no-docker.sock")
        self.srv = server.BrokerServer(self.sock, allowed_uids=[os.getuid() if self.allowed is None else self.allowed],
                                       docker=Docker(path, timeout=5), settings={"stacks_dir": self.stacks},
                                       journal=self.journal)
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def tearDown(self):
        wait_until(lambda: self.srv.streams_open == 0)
        self.srv.shutdown()
        self.srv.server_close()
        if self.docker_up:
            self.fake.stop()
        else:
            self.fake.server.server_close()
        self.tmp.cleanup()

    def call(self, action, params=None, actor=None):
        return client.call(action, params, actor=actor, path=self.sock, timeout=5)

    def raw(self, data):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(5)
        s.connect(self.sock)
        s.sendall(data)
        s.shutdown(socket.SHUT_WR)
        out = s.makefile("rb").readline()
        s.close()
        return json.loads(out)

    def config(self, **extra):
        svc = {"image": "nginx:1.27", "user": "101", "mem_limit": "64m", "healthcheck": {"test": ["CMD", "true"]},
               "environment": {"DB_PASSWORD": SECRET},
               "ports": [{"target": 80, "published": "8080", "host_ip": "127.0.0.1"}], **extra}
        return {"name": NAME, "services": {"web": svc}}


class DenyPeer(Base):
    allowed = 987654

    def test_other_uid_rejected_and_recorded(self):
        for action in ("docker_broker.ping", "docker_stack.check", "nope"):
            self.assertEqual(self.call(action)["code"], "forbidden_peer")
        self.assertEqual(len(self.journal.entries), 3)
        self.assertEqual({(e["result"], e["message"]) for e in self.journal.entries}, {("denied", "forbidden_peer")})
        self.assertEqual(self.fake.requests, [])


class DenyRequests(Base):
    def test_unknown_action_recorded(self):
        for name in ("docker_container.exec_raw", "shell.run", "docker_api.passthrough", "", "../x",
                     "docker_stack.deploy", "docker_exec.attach"):   # 뒤의 둘은 아직 등록하지 않은 작업
            with self.subTest(name=name):
                self.assertEqual(self.call(name)["code"], "unknown_action")
                e = self.journal.entries[-1]
                self.assertEqual((e["action"], e["result"], e["message"]), (name, "denied", "unknown_action"))

    def test_malformed_recorded(self):
        ok = '{"action": "docker_broker.ping"}'
        for data in (b"not json\n", b"[1]\n", b'{"action": 1}\n', b'{"action": "docker_broker.ping", "params": []}\n',
                     b'{"action": "docker_broker.ping", "extra": 1}\n', f"{ok}\n{ok}\n".encode(), b"", b"\xff\xfe\n",
                     b'{"action": "docker_broker.ping", "actor": "root"}\n', b"[" * 100000 + b"\n"):
            with self.subTest(data=data[:60]):
                before = len(self.journal.entries)
                r = self.raw(data)
                self.assertIn(r["code"], ("bad_request", "empty_request"))
                self.assertEqual(self.journal.entries[before]["result"], "denied")

    def test_too_large(self):
        r = self.raw(b'{"action": "docker_broker.ping", "params": {"x": "' + b"a" * (server.MAX_REQUEST + 10) + b'"}}\n')
        self.assertEqual(r["code"], "request_too_large")

    def test_forged_actor_denied(self):
        for actor in ({"user": "a\nb"}, {"user": "x" * 99}, {"user": 5}, {"uid": 0}, {"source": "1.1.1.1 evil"}):
            with self.subTest(actor=actor):
                self.assertEqual(self.call("docker_broker.ping", actor=actor)["code"], "bad_request")

    def test_invalid_container_names_never_reach_docker(self):
        for ref in ("../etc", "/web1", "a/b", "web1?all=1", "web1\n", "-rf", "", "x" * 200, 5, None):
            with self.subTest(ref=ref):
                self.assertEqual(self.call("docker_container.logs", {"container": ref})["code"], "invalid_param")
        self.assertEqual(self.fake.requests, [])

    def test_invalid_tail_and_extra_params(self):
        for p in ({"tail": -1}, {"tail": 10 ** 9}, {"tail": True}, {"tail": "10"}, {"follow": False}):
            with self.subTest(p=p):
                self.assertEqual(self.call("docker_container.logs", {"container": "web1", **p})["code"], "invalid_param")
        self.assertEqual(self.call("docker_broker.ping", {"x": 1})["code"], "invalid_param")


class DenyStackConfig(Base):
    """금지 설정은 모두 거부되고 기록된다 (1단계 완료 기준)."""

    def forbidden(self):
        bind = {"type": "bind", "source": "/var/run/docker.sock", "target": "/s", "read_only": True}
        inside = os.path.join(self.stacks, NAME, "site")
        yield "privileged", self.config(privileged=True)
        yield "bind_outside", self.config(volumes=[bind])
        yield "bind_outside", self.config(volumes=[{**bind, "source": "/"}])
        yield "bind_writable", self.config(volumes=[{**bind, "source": inside, "read_only": False}])
        yield "host_pid", self.config(pid="host")
        yield "host_ipc", self.config(ipc="host")
        yield "host_network", self.config(network_mode="host")
        yield "devices", self.config(devices=["/dev/sda:/dev/sda"])
        yield "capability", self.config(cap_add=["SYS_ADMIN"])
        yield "security_opt", self.config(security_opt=["seccomp:unconfined"])
        yield "security_opt", self.config(security_opt=["apparmor=unconfined"])
        yield "port_scope", self.config(ports=[{"target": 80, "published": "80"}])
        cfg = self.config()
        cfg["volumes"] = {"d": {"driver": "local", "driver_opts": {"type": "none", "o": "bind", "device": "/etc"}}}
        yield "volume_driver_opts", cfg
        cfg = self.config()
        cfg["networks"] = {"default": {"name": "host"}}
        yield "network_name", cfg

    def test_all_forbidden_settings_denied_and_recorded(self):
        for code, cfg in self.forbidden():
            with self.subTest(code=code):
                r = self.call("docker_stack.check", {"name": NAME, "config": cfg})
                self.assertEqual(r["code"], "policy_denied")
                self.assertIn(code, [v["code"] for v in r["detail"]])
                e = self.journal.entries[-1]
                self.assertEqual((e["action"], e["target"], e["result"]), ("docker_stack.check", NAME, "denied"))
                self.assertIn(code, e["message"])
        self.assertEqual(self.fake.requests, [])

    def test_invalid_names_and_exposure(self):
        for name in ("../x", "UPPER", "a b", "", "-x", "x" * 70, "ok\n", None):
            with self.subTest(name=name):
                r = self.call("docker_stack.check", {"name": name, "config": self.config()})
                self.assertEqual(r["code"], "invalid_param")
        for exposure in ("world", ["lan"], None):
            r = self.call("docker_stack.check", {"name": NAME, "config": self.config(), "exposure": exposure})
            self.assertEqual(r["code"], "invalid_param")

    def test_secrets_never_recorded(self):
        self.call("docker_stack.check", {"name": NAME, "config": self.config(privileged=True)})
        self.call("docker_stack.check", {"name": NAME, "config": self.config()})
        self.call("docker_stack.check", {"name": {"x": SECRET}, "config": SECRET})
        self.assertNotIn(SECRET, json.dumps(self.journal.entries))


class DenyJobs(Base):
    """오래 걸리는 작업: 중개 서비스는 값을 검사하고 요청만 남긴다."""

    def setUp(self):
        super().setUp()
        self.srv.jobs = Store(os.path.join(self.tmp.name, "jobs"))

    def test_bad_values_leave_no_request(self):
        for action, p in (("docker_engine.upgrade", {"version": "x; id"}), ("docker_engine.remove", {}),
                          ("docker_engine.install", {"version": None, "remove_conflicts": ["bash"]}),
                          ("docker_engine.configure", {"hosts": "tcp://0.0.0.0"}), ("docker_job.get", {"id": "../../../etc"})):
            with self.subTest(action=action):
                self.assertEqual(self.call(action, p)["code"], "invalid_param")
                self.assertEqual(self.journal.entries[-1]["result"], "denied")
        self.assertEqual(self.srv.jobs.ids(), [])

    def test_submit_then_busy(self):
        r = self.call("docker_engine.start", {}, actor={"user": "admin"})
        jid = r["data"]["job"]
        self.assertEqual(os.listdir(self.srv.jobs.queue), [jid + ".json"])
        self.assertEqual(self.call("docker_engine.start", {})["code"], "job_busy")
        j = self.call("docker_job.get", {"id": jid})["data"]
        self.assertEqual((j["state"], j["user"], j["log"]), ("queued", "admin", ""))
        self.assertEqual(self.fake.requests, [])   # 도커를 직접 건드리지 않는다


class DenyStart(unittest.TestCase):
    def run_main(self, *args):
        return subprocess.run([sys.executable, "-m", "broker", *args], cwd=_path.ROOT, capture_output=True, text=True, timeout=20)

    @unittest.skipIf(os.getuid() == 0, "root")
    def test_needs_root(self):
        r = self.run_main("--allow-user", "nobody")
        self.assertEqual(r.returncode, 2)

    def test_root_and_unknown_users_not_allowed(self):
        for name in ("root", "no-such-user-dac"):
            with self.assertRaises(SystemExit):
                server.resolve_user(name)

    def test_old_or_too_new_api(self):
        for api, low in (("1.43", "1.24"), ("1.60", "1.50")):
            with tempfile.TemporaryDirectory() as d:
                fake = FakeDocker(os.path.join(d, "s"), api=api, min_api=low).start()
                try:
                    with self.assertRaises(DockerError):
                        Docker(fake.path).negotiate()
                finally:
                    fake.stop()


# ---------------- 허용되어야 하는 경우 ----------------
class WithoutDocker(Base):
    """도커가 없어도 중개 서비스는 떠 있고, 이유를 알려 준다 (2단계에서 설치)."""
    docker_up = False

    def test_status_says_docker_missing(self):
        for pkgs, reason in (({}, "not_found"), ({"docker-ce": "1"}, "stopped")):   # 실제 서버의 도커를 보지 않는다
            self.srv.host = FakeHost(os.path.join(self.tmp.name, reason), installed=pkgs)
            r = self.call("docker_engine.status")
            self.assertTrue(r["ok"], r)
            self.assertEqual(r["data"], {"running": False, "reason": reason})
        self.assertEqual(self.call("docker_container.list")["code"], "docker_unavailable")


class Allow(Base):
    def test_status_and_list(self):
        r = self.call("docker_engine.status")
        self.assertEqual((r["data"]["running"], r["data"]["api_used"]), (True, "1.44"))
        r = self.call("docker_container.list")
        self.assertEqual({c["name"] for c in r["data"]}, {"web1", "tty1", "priv1"})
        self.assertEqual(self.journal.entries, [])   # 화면이 자주 부르는 조회의 성공은 남기지 않는다

    def test_safe_config_passes_with_actor(self):
        r = self.call("docker_stack.check", {"name": NAME, "config": self.config()},
                      actor={"user": "admin", "source": "127.0.0.1"})
        self.assertTrue(r["ok"], r)
        self.assertTrue(wait_until(lambda: self.journal.entries))
        e = self.journal.entries[-1]
        self.assertEqual((e["user"], e["source"], e["result"], e["interface"]), ("admin", "127.0.0.1", "success", "broker"))

    def test_logs_stream_and_cleanup(self):
        st = client.StreamCall("docker_container.logs", {"container": "web1", "tail": 10}, path=self.sock)
        got = []
        for ev in st.events():
            if ev and ev.get("event") == "line":
                got.append(ev["line"])
            if len(got) >= 4:
                break
        self.assertEqual(got[:3], ["out line 1", "err line 1", "out split"])
        st.close()
        self.assertTrue(wait_until(lambda: self.fake.log_streams_open == 0 and self.srv.streams_open == 0))

    def test_burst_of_connections_is_queued(self):
        """accept 하기 전에 한꺼번에 접속해도 거부되지 않는다 (SSE 12개 + 다른 요청)."""
        path = os.path.join(self.tmp.name, "idle.sock")
        idle = server.BrokerServer(path, allowed_uids=[os.getuid()], docker=None, settings={}, journal=self.journal)
        socks = [socket.socket(socket.AF_UNIX) for _ in range(30)]
        try:
            for s in socks:
                s.settimeout(1)
                s.connect(path)
        finally:
            for s in socks:
                s.close()
            idle.server_close()

    def test_registry_shape(self):
        for name, a in actions.REGISTRY.items():
            self.assertRegex(name, r"^docker_[a-z_]+\.[a-z_]+$")
            self.assertIn(a.kind, ("call", "stream"))

    def test_engine_imports_only_stdlib(self):
        code = "import sys; import broker.server, dac.engine.actions; " \
               "print([m for m in sys.modules if m.split('.')[0] in ('flask','werkzeug','waitress') or m.startswith('dac.core')])"
        r = subprocess.run([sys.executable, "-c", code], cwd=_path.ROOT, capture_output=True, text=True)
        self.assertEqual(r.stdout.strip(), "[]", r.stderr)


if __name__ == "__main__":
    unittest.main()
