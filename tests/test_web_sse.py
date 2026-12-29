"""실제 waitress(우분투 22.04 패키지) 위에서 SSE 를 시험한다: 전달, 끊김 정리, 동시 연결 제한.

가짜 도커 소켓 → 중개 서비스 → 웹 → 원시 HTTP 소켓(브라우저 역할).
"""
import json
import os
import socket
import tempfile
import threading
import time
import unittest

import _path  # noqa: F401
from waitress.server import create_server

from experiments.broker import broker
from experiments.engine.dockerapi import Docker
from experiments.web.app import create_app
from fakedocker import FakeDocker, wait_until


class WebSSETest(unittest.TestCase):
    MAX_SSE = 3

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.fake = FakeDocker(os.path.join(d, "docker.sock")).start()
        self.bsock = os.path.join(d, "broker.sock")
        self.broker = broker.BrokerServer(self.bsock, allowed_uids=[os.getuid()], docker=Docker(self.fake.path),
                                          settings={"stacks_dir": d, "state_dir": d, "max_terminals": 2},
                                          audit=broker.Audit(stream=None))
        threading.Thread(target=self.broker.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.app = create_app(broker_sock=self.bsock, heartbeat=0.3, max_sse=self.MAX_SSE)
        self.web = create_server(self.app, host="127.0.0.1", port=0, threads=32)
        self.port = self.web.socket.getsockname()[1]
        threading.Thread(target=self.web.run, daemon=True).start()

    def tearDown(self):
        wait_until(lambda: self.broker.streams_open == 0)
        self.web.close()
        self.broker.shutdown()
        self.broker.server_close()
        self.fake.stop()
        self.tmp.cleanup()

    def open_sse(self, path):
        s = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        s.sendall(f"GET {path} HTTP/1.1\r\nHost: x\r\nAccept: text/event-stream\r\n\r\n".encode())
        return s

    def read_until(self, s, needle, limit=5.0):
        buf = b""
        end = time.time() + limit
        while needle not in buf and time.time() < end:
            part = s.recv(65536)
            if not part:
                break
            buf += part
        return buf

    def get(self, path):
        s = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        s.sendall(f"GET {path} HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n".encode())
        buf = b""
        while True:
            part = s.recv(65536)
            if not part:
                break
            buf += part
        s.close()
        return buf

    def test_headers_and_csp(self):
        r = self.get("/terminal")
        self.assertIn(b"Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'", r)

    def test_sse_delivers_lines_quickly(self):
        s = self.open_sse("/api/logs/web1/stream?tail=10")
        t0 = time.time()
        buf = self.read_until(s, b"tick 3")
        s.close()
        self.assertIn(b"Content-Type: text/event-stream", buf)
        self.assertIn(b'"line": "out line 1"', buf)
        self.assertIn(b'"stream": "stderr"', buf)
        # 가짜 데몬은 50ms 마다 한 줄을 보낸다. 버퍼링되면 이 안에 오지 않는다.
        self.assertLess(time.time() - t0, 1.5)

    def test_browser_close_cleans_up_all_the_way(self):
        s = self.open_sse("/api/logs/web1/stream")
        self.read_until(s, b"tick 1")
        self.assertEqual(self.fake.log_streams_open, 1)
        s.close()
        self.assertTrue(wait_until(lambda: self.fake.log_streams_open == 0, 3), "docker stream left open")
        self.assertTrue(wait_until(lambda: self.broker.streams_open == 0, 3), "broker stream left open")
        self.assertTrue(wait_until(lambda: self.app.extensions["dac_stats"]["sse_open"] == 0, 3))

    def test_idle_stream_gets_heartbeat_and_cleans_up(self):
        # TTY 컨테이너도 계속 줄을 보내므로, 대신 브라우저 쪽에서 핑 주기를 확인한다
        s = self.open_sse("/api/term/web1/stream")
        buf = self.read_until(s, b": ping", limit=3)
        self.assertIn(b'"event": "session"', buf)
        self.assertIn(b": ping", buf)
        s.close()
        self.assertTrue(wait_until(lambda: self.fake.exec_sessions_closed == 1, 3), "exec left open")
        self.assertTrue(wait_until(lambda: self.broker.sessions.count() == 0, 3))

    def test_sse_limit(self):
        socks = [self.open_sse("/api/logs/web1/stream") for _ in range(self.MAX_SSE)]
        for s in socks:
            self.read_until(s, b"tick 1")
        extra = self.get("/api/logs/web1/stream")
        self.assertIn(b"503", extra.split(b"\r\n", 1)[0])
        self.assertIn(b"too_many_streams", extra)
        # 다른 요청은 막히지 않는다
        self.assertIn(b'"ok":true', self.get("/api/containers").replace(b" ", b""))
        for s in socks:
            s.close()
        self.assertTrue(wait_until(lambda: self.app.extensions["dac_stats"]["sse_open"] == 0, 3))
        again = self.open_sse("/api/logs/web1/stream")
        self.assertIn(b"200 OK", self.read_until(again, b"tick 1"))
        again.close()

    def test_post_requires_header(self):
        s = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        body = json.dumps({"session": "A" * 32, "data": ""}).encode()
        s.sendall(b"POST /api/term/input HTTP/1.1\r\nHost: x\r\nConnection: close\r\nContent-Type: application/json\r\n"
                  b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
        r = s.makefile("rb").read()
        s.close()
        self.assertIn(b"403", r.split(b"\r\n", 1)[0])


class WebSSEFullLoad(WebSSETest):
    """계획서 수치: 스레드 32개, SSE 12개를 열어도 다른 요청이 응답한다."""
    MAX_SSE = 12

    def test_twelve_streams_do_not_block(self):
        socks = [self.open_sse("/api/logs/web1/stream") for _ in range(12)]
        for s in socks:
            self.read_until(s, b"tick 1")
        t0 = time.time()
        r = self.get("/api/containers")
        self.assertIn(b"200 OK", r)
        self.assertLess(time.time() - t0, 1.0)
        for s in socks:
            s.close()
        self.assertTrue(wait_until(lambda: self.fake.log_streams_open == 0, 5))

    test_sse_limit = None   # 위 시험으로 대신한다


if __name__ == "__main__":
    unittest.main()
