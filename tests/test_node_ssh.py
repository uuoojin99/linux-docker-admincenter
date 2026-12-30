"""10단계 실험: SSH 로 노드의 중개 서비스 부르기. 거부되어야 하는 경우부터.

지금 계정으로 127.0.0.1 의 빈 포트에 진짜 sshd 를 띄운다. 도커는 가짜이고 서버의 ssh 설정은 건드리지 않는다.
"""
import contextlib
import json
import os
import signal
import socket
import subprocess
import tempfile
import threading
import time
import unittest

import _path  # noqa: F401
from broker import server
from dac.engine.dockerapi import Docker
from experiments.node import target as T
from experiments.node.testbed import SSHD, Node, keygen
from fakedocker import FakeDocker, wait_until

LOGS = "docker_container.logs"


@unittest.skipUnless(os.path.exists(SSHD), "openssh-server 가 없음")
class Base(unittest.TestCase):
    idle = 45
    allowed = None

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = t.name
        self.fake = FakeDocker(self.d + "/d.sock").start()
        self.addCleanup(self.fake.stop)
        self.serve()
        self.node = Node(self.mk("n"), self.d + "/b.sock", self.idle)
        self.addCleanup(self.node.stop)
        self.t = self.node.target()
        self.addCleanup(self.t.disconnect)

    def mk(self, name):
        os.mkdir(os.path.join(self.d, name))
        return os.path.join(self.d, name)

    def serve(self):
        self.srv = server.BrokerServer(self.d + "/b.sock", allowed_uids=[os.getuid() if self.allowed is None else self.allowed], docker=Docker(self.fake.path),
                                       settings={"stacks_dir": self.d}, journal=server.Journal(stream=None))
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def code(self, fn):
        with self.assertRaises(T.NodeError) as c:
            fn()
        return c.exception.code

    def ssh(self, *extra, cmd="dac-relay", stdin=b""):
        """ssh 를 직접 부른다. 답이 올 때까지 입력을 닫지 않는다 (닫으면 창을 닫은 것으로 본다)."""
        a = self.t.ssh_args(False)
        i = a.index("--")
        with subprocess.Popen([*a[:i], *extra, "--", a[i + 1], cmd], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as p:
            timer = threading.Timer(15, p.kill)
            timer.start()
            try:
                p.stdin.write(stdin)
                p.stdin.flush()
            except BrokenPipeError:
                pass
            out = p.stdout.readline()
            timer.cancel()
            p.kill()
            try:
                p.stdin.close()
            except BrokenPipeError:
                pass
        return out

    def clean(self, sec=5):
        return wait_until(lambda: not self.node.relays() and self.srv.streams_open == 0 and self.fake.log_streams_open == 0, sec)

    def lines(self, st, n):
        got = []
        for ev in st.events():
            if ev and ev.get("event") == "line":
                got.append(ev["line"])
                if len(got) >= n:
                    break
        return got


class Deny(Base):
    def test_unregistered_key(self):
        keygen(self.d + "/other")
        t = self.node.target(key=self.d + "/other")
        self.assertEqual(self.code(lambda: t.call("docker_container.list")), "node_auth")
        self.assertEqual(list(t.stream(LOGS, {"container": "web1"}).events())[-1]["code"], "node_auth")
        self.assertEqual(self.srv.journal.entries, [])

    def test_changed_or_unknown_host_key_is_never_accepted(self):
        for text in (f"[127.0.0.1]:{self.node.port} {keygen(self.d + '/fakehost')}\n", ""):
            Node.write(self.node.known, text)
            self.assertEqual(self.code(lambda: self.t.call("docker_container.list")), "node_host_key")
            with open(self.node.known, encoding="utf-8") as f:
                self.assertEqual(f.read(), text)
        self.assertEqual(self.srv.journal.entries, [])

    def test_key_gives_nothing_but_the_relay(self):
        for cmd in ("id", "/bin/sh", "cat /etc/passwd", "dac-relay; id"):
            out = self.ssh(cmd=cmd, stdin=b"id\n")
            self.assertEqual(json.loads(out)["code"], "bad_request", cmd)
        a = self._no_clear()
        r = subprocess.run([*a, "-tt", "--", "127.0.0.1"], input=b"id\n", capture_output=True, timeout=20)     # 터미널
        self.assertIn(b"PTY allocation request failed", r.stderr)
        self.assertNotIn(b"uid=", r.stdout)
        self.assertIn(b"bad_request", self.ssh("-s", cmd="sftp", stdin=b"x\n"))        # 파일 전송
        r = self.forward()                                                           # 포트 전달
        self.assertEqual((r.returncode, r.stdout), (255, b""))
        with open(self.node.d + "/auth", encoding="utf-8") as f:
            text = f.read()
        Node.write(self.node.d + "/auth", text.replace("restrict,", ""))              # 비교: restrict 가 없으면 열린다
        self.assertIn(b"SSH-2.0", self.forward().stdout)

    def forward(self):
        return subprocess.run([*self._no_clear(), "-W", f"127.0.0.1:{self.node.port}", "--", "127.0.0.1"], input=b"x\n", capture_output=True, timeout=20)

    def _no_clear(self):
        a = self.t.ssh_args(False)
        a = a[:a.index("--")]
        i = a.index("ClearAllForwardings=yes")
        return a[:i - 1] + a[i + 1:]

    def test_bad_settings(self):
        kw = dict(key="k", known_hosts="h", control_dir="c")
        for name, host, extra in (("a", "-oProxyCommand=id", {}), ("a", "h;id", {}), ("a", "", {}), ("a", "a b", {}), ("a", "h\n", {}), ("local", "h", {}), ("../x", "h", {}),
                                  ("a", "h", {"user": "root"}), ("a", "h", {"user": "-x"}), ("a", "h", {"port": 0}), ("a", "h", {"port": "22"}), ("a", "h", {"port": 70000})):
            with self.subTest(name=name, host=host, **extra), self.assertRaises(ValueError):
                T.SSHTarget(name, host, **kw, **extra)

    def test_node_checks_again(self):
        for a, p, code in (("docker_container.exec", {}, "unknown_action"), (LOGS, {"container": "../x"}, "invalid_param"), ("docker_container.stop", {"container": "web1", "x": 1}, "invalid_param")):
            self.assertEqual(self.t.call(a, p)["code"], code)
        self.assertEqual([r for r in self.fake.requests if r[0] != "GET"], [])

    def test_too_large(self):
        self.assertEqual(json.loads(self.ssh(stdin=b"x" * (5 * 2 ** 20)))["code"], "request_too_large")


class DenyPeer(Base):
    allowed = 4242

    def test_other_account(self):
        self.assertEqual(self.t.call("docker_container.list")["code"], "forbidden_peer")


class Works(Base):
    def test_call_and_actor(self):
        r = self.t.call("docker_container.inspect", {"container": "web1"}, actor={"user": "admin", "source": "127.0.0.1"})
        self.assertTrue(r["ok"], r)
        self.t.call("docker_container.nope", actor={"user": "admin", "source": "127.0.0.1"})
        self.assertEqual(self.srv.journal.entries[-1]["user"], "admin")

    def test_request_is_not_in_the_command_line(self):
        st = self.t.stream(LOGS, {"container": "web1", "tail": 77})
        self.lines(st, 1)
        with open(f"/proc/{st.channel.proc.pid}/cmdline", "rb") as f:
            self.assertNotIn(b"web1", f.read())
        self.assertFalse([c for _, c in self.node.children() if "web1" in c])
        st.close()

    def test_logs_in_order_then_cleanup(self):
        st = self.t.stream(LOGS, {"container": "web1", "tail": 10})
        got = self.lines(st, 43)
        self.assertEqual(got, ["out line 1", "err line 1", "out split", *(f"tick {i}" for i in range(1, 41))])
        self.assertEqual(len(self.node.relays()), 1)
        st.close()
        self.assertTrue(self.clean())
        self.assertIsNotNone(st.channel.proc.poll())

    def test_central_killed(self):
        st = self.t.stream(LOGS, {"container": "web1"})
        self.lines(st, 5)
        st.channel.proc.kill()
        self.assertTrue(self.clean())
        st.close()

    def test_error_event_passes(self):
        evs = list(self.t.stream(LOGS, {"container": "nope"}).events())
        self.assertEqual([e["code"] for e in evs], ["container_not_found"])

    def test_node_cut_says_so(self):
        st = self.t.stream(LOGS, {"container": "web1"})
        self.lines(st, 3)
        for p, _ in self.node.children():
            with contextlib.suppress(ProcessLookupError):   # 앞의 것이 죽으며 함께 끝남
                os.kill(p, signal.SIGKILL)
        self.assertEqual(list(st.events())[-1]["code"], "node_unreachable")
        st.close()

    def test_broker_down_and_back(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.assertEqual(self.t.call("docker_container.list")["code"], "broker_unavailable")
        self.serve()
        self.assertTrue(self.t.call("docker_container.inspect", {"container": "web1"})["ok"])

    def test_sshd_back_after_restart(self):
        self.assertTrue(self.t.call("docker_container.inspect", {"container": "web1"})["ok"])
        self.node.stop()
        self.assertEqual(self.code(lambda: self.t.call("docker_container.list")), "node_unreachable")
        self.node.start()
        self.assertTrue(self.t.call("docker_container.inspect", {"container": "web1"})["ok"])

    def test_silent_host_does_not_hang_and_others_go_on(self):
        with socket.socket() as s:      # 받아 놓고 아무 말도 하지 않는 서버
            s.bind(("127.0.0.1", 0))
            s.listen(20)
            dead, res = self.node.target(port=s.getsockname()[1], connect_timeout=2), []
            ths = [threading.Thread(target=lambda: res.append(self.code(lambda: dead.call("docker_container.list")))) for _ in range(6)]
            t0 = time.monotonic()
            [th.start() for th in ths]
            self.assertTrue(self.t.call("docker_container.inspect", {"container": "web1"})["ok"])
            self.assertLess(time.monotonic() - t0, 1.8)
            [th.join(15) for th in ths]
            self.assertEqual(res, ["node_unreachable"] * 6)
            self.assertLess(time.monotonic() - t0, 10)

    def test_twelve_streams_and_calls_together(self):
        sts = [self.t.stream(LOGS, {"container": "web1"}) for _ in range(12)]
        for st in sts:
            self.assertEqual(len(self.lines(st, 5)), 5)
        ok = []
        ths = [threading.Thread(target=lambda: ok.append(self.t.call("docker_container.inspect", {"container": "web1"})["ok"])) for _ in range(12)]
        [th.start() for th in ths]
        [th.join(20) for th in ths]
        self.assertEqual(ok, [True] * 12)
        [st.close() for st in sts]
        self.assertTrue(self.clean(10))


if __name__ == "__main__":
    unittest.main()
