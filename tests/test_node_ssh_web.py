"""10단계 실험: 창을 닫거나 연결이 조용해졌을 때 노드가 정리되는가 (test_node_ssh.py 와 함께 돈다)."""
import os
import signal
import unittest
from unittest import mock

import _path  # noqa: F401
import test_node_ssh
import test_web_containers as twc
from dac.core import broker_client
from experiments.node.testbed import SSHD, Node
from fakedocker import wait_until

LOGS = test_node_ssh.LOGS


class Frozen(test_node_ssh.Base):
    """연결이 끊겼다는 소식 없이 조용해지는 경우: 노드가 스스로 정리한다."""
    idle = 1.5

    def test_alive_signal_keeps_it_open(self):
        st = self.node.target(beat=0.4).stream(LOGS, {"container": "web1"})
        self.assertEqual(len(self.lines(st, 70)), 70)      # 약 3.5초 > idle
        st.close()

    def test_no_signal(self):
        st = self.node.target(beat=0.4).stream(LOGS, {"container": "web1"})
        self.lines(st, 3)
        os.kill(st.channel.proc.pid, signal.SIGSTOP)
        try:
            self.assertTrue(self.clean(6))
        finally:
            os.kill(st.channel.proc.pid, signal.SIGCONT)
            st.close()


@unittest.skipUnless(os.path.exists(SSHD), "openssh-server 가 없음")
class Browser(twc.Logs):
    """브라우저 → 웹(SSE) → ssh → 노드. 지금 웹 코드는 고치지 않고 연결만 바꾼다."""

    def setUp(self):
        super().setUp()
        self.node = Node(self.enterTemp(), self.srv.server_address)
        self.addCleanup(self.node.stop)
        t = self.node.target()
        p = mock.patch.object(broker_client, "StreamCall", lambda action, params, actor=None, idle=15: t.stream(action, params, actor=actor, idle=idle))
        p.start()
        self.addCleanup(p.stop)

    def test_closing_the_window_cleans_the_node(self):
        with self.open() as s:
            self.assertIn(b"tick 9", self.read(s, b"tick 9"))
            self.assertEqual(len(self.node.relays()), 1)
        self.assertTrue(wait_until(lambda: not self.node.relays() and self.srv.streams_open == 0 and self.fake.log_streams_open == 0, 5))


if __name__ == "__main__":
    unittest.main()
