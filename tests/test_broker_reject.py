"""중개 서비스: 거부되어야 하는 경우부터 시험한다 (CLAUDE.md 보안 규칙 1~3, 7, 9).

가짜 도커 소켓을 쓰고, compose 실행은 가로챈다. 실제 시스템을 바꾸지 않는다.
"""
import base64
import json
import os
import socket
import tempfile
import threading
import unittest
from unittest import mock

import _path  # noqa: F401
from experiments.broker import broker, client
from experiments.engine import actions
from experiments.engine.dockerapi import Docker, DockerError
from fakedocker import FakeDocker, wait_until

REAL_RUN_COMPOSE = actions._run_compose


class BrokerTestBase(unittest.TestCase):
    allowed = None   # None = 지금 시험 계정

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.fake = FakeDocker(os.path.join(d, "docker.sock")).start()
        self.stacks = os.path.join(d, "stacks")
        self.state = os.path.join(d, "state")
        os.makedirs(self.stacks)
        self.sock = os.path.join(d, "broker.sock")
        self.audit = broker.Audit(path=os.path.join(d, "audit.jsonl"), stream=None)
        uid = os.getuid() if self.allowed is None else self.allowed
        self.srv = broker.BrokerServer(self.sock, allowed_uids=[uid], docker=Docker(self.fake.path, timeout=5),
                                       settings={"stacks_dir": self.stacks, "state_dir": self.state,
                                                 "max_terminals": 2},
                                       audit=self.audit)
        self.t = threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.t.start()
        self.compose_calls = []
        p = mock.patch.object(actions, "_run_compose", side_effect=self._fake_compose)
        p.start()
        self.addCleanup(p.stop)

    def _fake_compose(self, name, saved, args, timeout=600):
        self.compose_calls.append((name, saved, list(args)))
        return 0, "ok"

    def tearDown(self):
        wait_until(lambda: self.srv.streams_open == 0)
        self.srv.shutdown()
        self.srv.server_close()
        self.fake.stop()
        self.tmp.cleanup()

    def call(self, action, params=None):
        return client.call(action, params, path=self.sock, timeout=5)

    def raw(self, data: bytes):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(5)
        s.connect(self.sock)
        s.sendall(data)
        try:
            s.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        out = s.makefile("rb").readline()
        s.close()
        return json.loads(out)

    def audit_text(self):
        with open(self.audit.path, encoding="utf-8") as f:
            return f.read()

    def last_audit(self):
        return wait_until(lambda: self.audit.entries) and self.audit.entries[-1]

    def safe_config(self, name="dacverify-b", **svc_extra):
        os.makedirs(os.path.join(self.stacks, name), exist_ok=True)
        svc = {"image": "nginx:1.27", "user": "101", "mem_limit": "64m",
               "healthcheck": {"test": ["CMD", "true"]},
               "environment": {"DB_PASSWORD": "s3cr3t-value-123"},
               "ports": [{"target": 80, "published": "8080", "host_ip": "127.0.0.1"}]}
        svc.update(svc_extra)
        return {"name": name, "services": {"web": svc}}


class DenyPeer(BrokerTestBase):
    allowed = 987654   # 지금 계정이 아닌 uid 만 허용

    def test_other_uid_is_rejected_and_recorded(self):
        r = self.call("docker_broker.ping")
        self.assertEqual(r, {"ok": False, "code": "forbidden_peer", "detail": None})
        e = self.last_audit()
        self.assertEqual((e["result"], e["message"]), ("denied", "forbidden_peer"))

    def test_other_uid_cannot_even_reach_actions(self):
        r = self.call("docker_stack.deploy", {"name": "x", "config": {}})
        self.assertEqual(r["code"], "forbidden_peer")
        self.assertEqual(self.compose_calls, [])


class DenyRequests(BrokerTestBase):
    def test_unknown_action(self):
        for name in ("docker_container.exec_raw", "shell.run", "docker_api.passthrough", "", "../x"):
            with self.subTest(name=name):
                r = self.call(name)
                self.assertEqual(r["code"], "unknown_action")
                e = self.audit.entries[-1]
                self.assertEqual(e["result"], "denied")

    def test_malformed(self):
        cases = [b"not json\n", b"[1,2]\n", b'{"action": 1}\n', b'{"action": "docker_broker.ping", "params": []}\n',
                 b'{"action": "docker_broker.ping", "extra": 1}\n',
                 b'{"action": "docker_broker.ping"}\n{"action": "docker_broker.ping"}\n', b""]
        for data in cases:
            with self.subTest(data=data):
                r = self.raw(data)
                self.assertFalse(r["ok"])
                self.assertIn(r["code"], ("bad_request", "empty_request"))

    def test_too_large(self):
        r = self.raw(b'{"action": "docker_broker.ping", "params": {"x": "' + b"a" * (broker.MAX_REQUEST + 10) + b'"}}\n')
        self.assertEqual(r["code"], "request_too_large")

    def test_invalid_container_names(self):
        for ref in ("../etc", "/web1", "a/b", "web1?all=1", "web1#", "-rf", "", "x" * 200, 5, None):
            with self.subTest(ref=ref):
                r = self.call("docker_container.logs", {"container": ref})
                self.assertEqual(r["code"], "invalid_param")

    def test_invalid_tail_and_extra_params(self):
        for p in ({"container": "web1", "tail": -1}, {"container": "web1", "tail": 10 ** 9},
                  {"container": "web1", "tail": True}, {"container": "web1", "tail": "10"},
                  {"container": "web1", "follow": False}):
            with self.subTest(p=p):
                self.assertEqual(self.call("docker_container.logs", p)["code"], "invalid_param")

    def test_no_request_reaches_docker_on_invalid(self):
        before = list(self.fake.requests)
        self.call("docker_container.logs", {"container": "../../version"})
        self.assertEqual(self.fake.requests, before)


class DenyStack(BrokerTestBase):
    def test_invalid_stack_names(self):
        for name in ("../x", "UPPER", "a b", "", "-x", "x" * 70, None):
            with self.subTest(name=name):
                r = self.call("docker_stack.deploy", {"name": name, "config": self.safe_config()})
                self.assertEqual(r["code"], "invalid_param")
        self.assertEqual(self.compose_calls, [])

    def test_policy_violation_is_not_saved_or_run(self):
        cfg = self.safe_config(privileged=True)
        r = self.call("docker_stack.deploy", {"name": "dacverify-b", "config": cfg})
        self.assertEqual(r["code"], "policy_denied")
        self.assertIn("privileged", [v["code"] for v in r["detail"]])
        self.assertEqual(self.compose_calls, [])
        self.assertFalse(os.path.exists(os.path.join(self.state, "dacverify-b", "compose.json")))
        self.assertEqual(self.audit.entries[-1]["result"], "denied")

    def test_socket_mount_denied_even_if_web_said_ok(self):
        cfg = self.safe_config(volumes=[{"type": "bind", "source": "/var/run/docker.sock",
                                         "target": "/var/run/docker.sock", "read_only": True}])
        r = self.call("docker_stack.deploy", {"name": "dacverify-b", "config": cfg, "exposure": "local"})
        self.assertEqual(r["code"], "policy_denied")

    def test_public_port_without_exposure(self):
        cfg = self.safe_config()
        cfg["services"]["web"]["ports"][0]["host_ip"] = "0.0.0.0"
        self.assertEqual(self.call("docker_stack.deploy", {"name": "dacverify-b", "config": cfg})["code"],
                         "policy_denied")

    def test_bad_exposure(self):
        r = self.call("docker_stack.deploy", {"name": "dacverify-b", "config": self.safe_config(),
                                              "exposure": "world"})
        self.assertEqual(r["code"], "invalid_param")

    def test_secrets_never_in_audit(self):
        self.call("docker_stack.deploy", {"name": "dacverify-b", "config": self.safe_config(privileged=True)})
        self.call("docker_stack.deploy", {"name": "dacverify-b", "config": self.safe_config()})
        self.assertNotIn("s3cr3t-value-123", self.audit_text())

    def test_remove_unknown_stack(self):
        self.assertEqual(self.call("docker_stack.remove", {"name": "dacverify-none"})["code"], "not_found")


class DenyTerminal(BrokerTestBase):
    def test_privileged_container_terminal_denied(self):
        st = client.StreamCall("docker_exec.attach", {"container": "priv1"}, path=self.sock)
        evs = [e for e in st.events() if e]
        st.close()
        self.assertEqual(evs[-1]["code"], "policy_denied")
        self.assertFalse(any(p for m, p in self.fake.requests if "/exec" in p))

    def test_input_to_unknown_session(self):
        r = self.call("docker_exec.input", {"session": "A" * 32, "data": base64.b64encode(b"ls\n").decode()})
        self.assertEqual(r["code"], "no_session")

    def test_input_to_other_users_session(self):
        sid = self.srv.sessions.add(os.getuid() + 1, socket.socket(), "e" * 64)
        r = self.call("docker_exec.input", {"session": sid, "data": base64.b64encode(b"id\n").decode()})
        self.assertEqual(r["code"], "no_session")

    def test_input_not_base64_or_too_big(self):
        for data in ("***", 5, base64.b64encode(b"x" * (actions.MAX_INPUT + 1)).decode()):
            with self.subTest(data=str(data)[:10]):
                r = self.call("docker_exec.input", {"session": "A" * 32, "data": data})
                self.assertEqual(r["code"], "invalid_param")

    def test_terminal_limit(self):
        streams = []
        try:
            for _ in range(2):
                st = client.StreamCall("docker_exec.attach", {"container": "web1"}, path=self.sock)
                next(e for e in st.events() if e)
                streams.append(st)
            st = client.StreamCall("docker_exec.attach", {"container": "web1"}, path=self.sock)
            evs = [e for e in st.events() if e]
            st.close()
            self.assertEqual(evs[-1]["code"], "too_many_sessions")
        finally:
            for s in streams:
                s.close()


class DenyOldApi(unittest.TestCase):
    def test_server_below_1_44(self):
        with tempfile.TemporaryDirectory() as d:
            fake = FakeDocker(os.path.join(d, "docker.sock"), api="1.43", min_api="1.24").start()
            try:
                with self.assertRaises(DockerError):
                    Docker(fake.path).negotiate()
            finally:
                fake.stop()

    def test_server_min_above_1_44(self):
        with tempfile.TemporaryDirectory() as d:
            fake = FakeDocker(os.path.join(d, "docker.sock"), api="1.60", min_api="1.50").start()
            try:
                with self.assertRaises(DockerError):
                    Docker(fake.path).negotiate()
            finally:
                fake.stop()


# ---------------- 거부 시험 뒤: 허용되어야 하는 경우 ----------------

class AllowBroker(BrokerTestBase):
    def test_ping_and_version(self):
        self.assertTrue(self.call("docker_broker.ping")["ok"])
        r = self.call("docker_engine.version")
        self.assertEqual(r["data"]["api_used"], "1.44")
        self.assertEqual(r["commands"], ["docker version"])

    def test_container_list(self):
        r = self.call("docker_container.list")
        self.assertEqual({c["name"] for c in r["data"]}, {"web1", "tty1", "priv1"})

    def test_logs_stream_and_cleanup(self):
        st = client.StreamCall("docker_container.logs", {"container": "web1", "tail": 10}, path=self.sock)
        got = []
        for ev in st.events():
            if ev and ev.get("event") == "line":
                got.append((ev["stream"], ev["line"]))
            if len(got) >= 5:
                break
        self.assertEqual(got[:3], [("stdout", "out line 1"), ("stderr", "err line 1"), ("stdout", "out split")])
        self.assertTrue(got[3][1].startswith("tick"))
        self.assertEqual(self.fake.log_streams_open, 1)
        st.close()   # 브라우저가 닫힌 것과 같다
        self.assertTrue(wait_until(lambda: self.fake.log_streams_open == 0), "docker log stream not closed")
        self.assertTrue(wait_until(lambda: self.srv.streams_open == 0))

    def test_logs_tty_container(self):
        st = client.StreamCall("docker_container.logs", {"container": "tty1"}, path=self.sock)
        lines = []
        for ev in st.events():
            if ev and ev.get("event") == "line":
                lines.append(ev["line"])
            if len(lines) >= 2:
                break
        st.close()
        self.assertEqual(lines, ["tty line 1", "tty line 2"])

    def test_logs_unknown_container(self):
        st = client.StreamCall("docker_container.logs", {"container": "nope"}, path=self.sock)
        evs = [e for e in st.events() if e]
        st.close()
        self.assertEqual(evs[-1]["code"], "docker_error")
        self.assertEqual(evs[-1]["detail"]["status"], 404)

    def test_terminal_roundtrip_and_cleanup(self):
        st = client.StreamCall("docker_exec.attach", {"container": "web1", "rows": 30, "cols": 100},
                               path=self.sock)
        it = st.events()
        ev = next(e for e in it if e)
        self.assertEqual(ev["event"], "session")
        sid = ev["session"]
        r = self.call("docker_exec.input", {"session": sid, "data": base64.b64encode(b"ls\n").decode()})
        self.assertTrue(r["ok"], r)
        out = b""
        for e in it:
            if e and e.get("event") == "out":
                out += base64.b64decode(e["data"])
            if b"echo:ls" in out:
                break
        self.assertIn(b"echo:ls\n", out)
        self.assertTrue(self.call("docker_exec.resize", {"session": sid, "rows": 40, "cols": 120})["ok"])
        st.close()
        self.assertTrue(wait_until(lambda: self.fake.exec_sessions_closed == 1))
        self.assertTrue(wait_until(lambda: self.srv.sessions.count() == 0))

    def test_deploy_saves_checked_result_and_runs_it(self):
        cfg = self.safe_config()
        r = self.call("docker_stack.deploy", {"name": "dacverify-b", "config": cfg, "exposure": "local"})
        self.assertTrue(r["ok"], r)
        self.assertEqual({w["code"] for w in r["data"]["warnings"]}, set())
        saved = os.path.join(self.state, "dacverify-b", "compose.json")
        self.assertEqual(oct(os.stat(saved).st_mode & 0o777), "0o600")
        self.assertEqual(oct(os.stat(os.path.dirname(saved)).st_mode & 0o777), "0o700")
        self.assertEqual(self.compose_calls, [("dacverify-b", saved, ["up", "-d", "--remove-orphans"])])
        with open(saved) as f:
            stored = json.load(f)
        self.assertEqual(stored["services"]["web"]["labels"]["dac.managed"], "true")
        # 두 번째 배포 = 업데이트: 이전 버전을 남긴다
        self.call("docker_stack.deploy", {"name": "dacverify-b", "config": cfg})
        self.assertTrue(os.path.exists(os.path.join(self.state, "dacverify-b", "compose.prev.json")))
        r = self.call("docker_stack.remove", {"name": "dacverify-b"})
        self.assertTrue(r["ok"])
        self.assertEqual(self.compose_calls[-1][2], ["down", "--remove-orphans"])   # -v 없음: 볼륨 유지

    def test_compose_runs_without_shell_and_fixed_env(self):
        with mock.patch("subprocess.run") as run:
            run.return_value = mock.Mock(returncode=0, stdout="", stderr="")
            REAL_RUN_COMPOSE("dacverify-b", "/x/compose.json", ["up", "-d"])
        args, kw = run.call_args
        self.assertEqual(args[0][:2], ["/usr/bin/docker", "compose"])
        self.assertIs(kw["shell"], False)
        self.assertEqual(kw["env"], actions.FIXED_ENV)

if __name__ == "__main__":
    unittest.main()
