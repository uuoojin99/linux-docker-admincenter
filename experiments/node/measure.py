"""SSH 중계를 잰다 (약 1분, 이 서버 안에서만. 도커는 가짜, 서버의 ssh 설정은 그대로): python3 -m experiments.node.measure"""
import os
import statistics
import sys
import tempfile
import threading
import time

sys.path[:0] = [os.path.join(os.path.dirname(os.path.abspath(__file__)), "../../tests")]
from broker import server  # noqa: E402
from dac.core import broker_client  # noqa: E402
from dac.engine.dockerapi import Docker  # noqa: E402
from experiments.node.testbed import Node  # noqa: E402
from fakedocker import FakeDocker  # noqa: E402

PARAMS = {"container": "web1"}


def pss(pid):
    try:
        with open(f"/proc/{pid}/smaps_rollup") as f:
            return next(int(x.split()[1]) for x in f if x.startswith("Pss:")) / 1024
    except OSError:       # root 가 만든 것은 읽지 못한다
        return 0


def ms(fn, n):
    out = []
    for _ in range(n):
        t = time.perf_counter()
        assert fn()["ok"]
        out.append((time.perf_counter() - t) * 1000)
    out.sort()
    return f"가운데 {statistics.median(out):.0f}ms, 느린 5% {out[int(n * .95)]:.0f}ms"


with tempfile.TemporaryDirectory() as d:
    fake = FakeDocker(d + "/d.sock").start()
    srv = server.BrokerServer(d + "/b.sock", allowed_uids=[os.getuid()], docker=Docker(fake.path), settings={"stacks_dir": d}, journal=server.Journal(stream=None))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    os.mkdir(d + "/n")
    node = Node(d + "/n", srv.server_address)
    t = node.target()
    try:
        one = "docker_container.inspect"
        print("요청 한 번, 지금 방식(소켓):", ms(lambda: broker_client.call(one, PARAMS, path=srv.server_address), 100))
        print("요청 한 번, SSH 새 연결마다:", ms(lambda: t.call(one, PARAMS, shared=False), 20))
        t.call(one, PARAMS)
        print("요청 한 번, SSH 연결 나눠 씀:", ms(lambda: t.call(one, PARAMS), 100))
        sts, stop, n, last, gap, bad = [t.stream("docker_container.logs", PARAMS) for _ in range(4)], time.monotonic() + 45, [0] * 4, [None] * 4, [0] * 4, []

        def read(i):
            want = 1
            for ev in sts[i].events():
                now = time.monotonic()
                if ev and ev.get("event") == "error":
                    bad.append(ev["code"])
                if ev and ev.get("event") == "line" and ev["line"].startswith("tick"):
                    if ev["line"] != f"tick {want}":
                        bad.append(ev["line"])
                    want += 1
                    n[i] += 1
                    gap[i] = max(gap[i], now - (last[i] or now))
                    last[i] = now
                if now > stop:
                    return
        ths = [threading.Thread(target=read, args=(i,)) for i in range(4)]
        [x.start() for x in ths]
        time.sleep(2)
        kids = [(pss(p), c) for p, c in node.children()]
        print(f"로그 하나에 드는 메모리: 중앙 {pss(sts[0].channel.proc.pid):.1f}MB, 노드 {sum(m for m, _ in kids) / 4:.1f}MB (중계 {sum(m for m, c in kids if 'relay.py' in c) / 4:.1f}MB)")
        print("로그를 보는 동안의 요청:", ms(lambda: t.call(one, PARAMS), 50))
        [x.join() for x in ths]
        print(f"실시간 로그 4개를 45초: {n}줄, 빠지거나 뒤바뀐 줄 {len(bad)}, 가장 긴 멈춤 {max(gap) * 1000:.0f}ms (보내는 간격 50ms)")
        t0 = time.monotonic()
        [s.close() for s in sts]
        while node.relays() or srv.streams_open or fake.log_streams_open:
            time.sleep(0.01)
            assert time.monotonic() - t0 < 60, "정리되지 않음"
        print(f"모두 닫고 노드가 깨끗해질 때까지 {(time.monotonic() - t0) * 1000:.0f}ms")
    finally:
        t.disconnect()
        node.stop()
        srv.shutdown()
        fake.stop()
