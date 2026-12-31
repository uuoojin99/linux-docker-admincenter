"""20단계: 데모. 실제 도커 소켓과 docker 명령, 바깥에 닿지 않는지부터. 따로 띄운 프로세스에서 확인한다."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest

import _path
from dac.engine import stack_jobs as sj

TEXT = """services:
  web:
    image: nginx:1.29
    ports: ["127.0.0.1:18080:80", "91:90/udp", {target: 70, published: 71}]
    command: nginx -g 'daemon off;'
    healthcheck: {test: curl x, interval: 30s}
    depends_on: [db]
    mem_limit: 256m
    environment: {TZ: UTC}
  db:
    image: postgres:17
    environment: ["A=1", "B"]
    volumes: ["data:/var/lib/data", "./x:/y:ro", "/anon"]
volumes: {data: {}}
"""
# 접속한 유닉스 소켓과 실행한 명령을 적어 두고, 화면과 같은 요청을 보낸다
DRIVE = r"""
import json, os, re, socket, subprocess, sys, time
seen, ran, real, popen = [], [], socket.socket.connect, subprocess.Popen.__init__
def connect(self, at): seen.append(at if isinstance(at, str) else list(at)); return real(self, at)
def start(self, args, *a, **k): ran.append(args if isinstance(args, str) else list(args)); return popen(self, args, *a, **k)
socket.socket.connect, subprocess.Popen.__init__ = connect, start
sys.path.insert(0, sys.argv[1]); import demo
app = demo.build(sys.argv[2]); c = app.test_client(); at = "http://127.0.0.1:5100"
tok = lambda html: re.search(r'csrf-token" content="([^"]+)', html)[1]
page = c.get("/login", base_url=at).get_data(as_text=True)
c.post("/login", base_url=at, data={"username": demo.USER, "password": demo.PASSWORD, "csrf_token": tok(page)})
home = c.get("/", base_url=at).get_data(as_text=True); h = {"X-CSRF-Token": tok(home)}
get = lambda u: c.get(u, base_url=at).get_json()
post = lambda u, b: c.post(u, base_url=at, json=b, headers=h)
def job(r):
    j = r.get_json()["data"]["job"]
    for _ in range(100):
        d = get(f"/api/jobs/{j}")["data"]
        if d["state"] not in ("queued", "running"): return d["state"]
        time.sleep(.1)
out = {"badge": 'class="demo"' in home and "demo-bar" in page, "all": [x["name"] for x in get("/api/overview")["data"]["containers"]], "servers": get("/api/servers")["data"]["servers"]}
out["new"] = job(post("/api/compose", {"name": "mine", "text": "services: {a: {image: 'nginx:1.29', ports: ['8088:80']}}", "exposure": "local", "create": True, "secrets": {}, "version": None, "backup": False}))
out["bad"] = job(post("/api/compose", {"name": "bad", "text": "services: {a: {image: 'nginx:1.29', privileged: true}}", "exposure": "local", "create": True, "secrets": {}, "version": None, "backup": False}))
out["blocked"] = [post(u, {"host": "example.com", "port": 22, "url": "https://example.com"}).status_code for u in ("/api/nodes/scan", "/api/nodes", "/api/notify", "/api/notify/test")]
out["seen"], out["ran"] = seen, ran
print(json.dumps(out))
"""


class Demo(unittest.TestCase):
    def test_stays_inside(self):
        with tempfile.TemporaryDirectory() as d:
            r = subprocess.run([sys.executable, "-W", "ignore", "-c", DRIVE, _path.ROOT, d], capture_output=True, text=True, timeout=90)
            self.assertEqual(r.returncode, 0, r.stderr[-2000:])
            out = json.loads(r.stdout.splitlines()[-1])
            self.assertTrue(out["seen"])
            for at in out["seen"]:   # 임시 폴더의 소켓에만 접속한다
                self.assertTrue(isinstance(at, str) and at.startswith(d + "/"), at)
            self.assertFalse([c for c in out["ran"] if "docker" in str(c[0]) or "ssh" in str(c[0])], out["ran"])
        self.assertTrue(out["badge"])
        self.assertEqual((out["new"], out["bad"], out["blocked"]), ("success", "failed", [403] * 4))   # 정책은 실제 코드 그대로다
        self.assertIn("shop-web-1", out["all"])
        self.assertEqual([s["name"] for s in out["servers"]], ["demo-server"])   # 이 컴퓨터의 이름을 보이지 않는다

    def test_local_only_and_cleans_up(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        with tempfile.TemporaryDirectory() as d:
            p = subprocess.Popen([sys.executable, "-W", "ignore", os.path.join(_path.ROOT, "demo.py"), str(port)], env={**os.environ, "TMPDIR": d}, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            try:
                self.assertIn(f"http://127.0.0.1:{port}", p.stdout.readline())
                for _ in range(50):
                    with open("/proc/net/tcp") as f:
                        at = [ln.split()[1] for ln in f if f":{port:04X} 00000000" in ln]
                    if at:
                        break
                    time.sleep(.1)
                self.assertEqual(at, [f"0100007F:{port:04X}"])
                self.assertEqual(len(os.listdir(d)), 1)
            finally:
                p.terminate()
                p.wait(10)
                p.stdout.close()
            self.assertEqual(os.listdir(d), [])

    @unittest.skipUnless(os.path.exists(sj.COMPOSE[0]), "docker CLI 없음")
    def test_same_as_real_compose(self):
        code = "import sys,json; sys.path.insert(0, sys.argv[1]); import demo; print(demo.compose_config('t', sys.argv[2], sys.stdin.read())[1])"
        with tempfile.TemporaryDirectory() as d:
            with open(d + "/compose.yaml", "w") as f:
                f.write(TEXT)
            mine = json.loads(subprocess.run([sys.executable, "-c", code, _path.ROOT, d], input=TEXT, capture_output=True, text=True, check=True).stdout)
            real = json.loads(subprocess.run([*sj.COMPOSE, "--project-directory", d, "-p", "t", "-f", d + "/compose.yaml", "config", "--no-env-resolution", "--format", "json"], env=sj.RENDER_ENV, capture_output=True, text=True, check=True).stdout)
        real["networks"]["default"].pop("ipam", None)
        self.assertEqual(mine, real)


if __name__ == "__main__":
    unittest.main()
