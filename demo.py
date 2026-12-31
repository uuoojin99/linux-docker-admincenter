#!/usr/bin/env python3
"""데모: 도커와 root 없이 가짜 데이터로 DAC 의 화면을 써 본다.

실행: python3 demo.py [포트]    (기본 5200, 127.0.0.1 에만 연다. 끝내기는 Ctrl+C)

- 시험용 가짜 도커(tests/fakecontainers.py)를 임시 폴더의 소켓에 띄운다. 실제 도커 소켓에는 접속하지 않고 docker 명령도 실행하지 않는다
- 웹, 중개 서비스, 실행기는 실제 코드 그대로다. 파일은 모두 임시 폴더에만 쓰고 끝나면 지운다
- 밖으로 접속하는 기능(노드 연결, 알림 보내기)은 막는다
"""
import atexit
import json
import math
import os
import shlex
import shutil
import signal
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tests")]
if os.geteuid() == 0:
    sys.exit("root 로 실행하지 않습니다. 일반 사용자로 실행하세요.")
try:
    import waitress
    import yaml
    import flask  # noqa: F401
except ImportError as e:
    sys.exit(f"{e.name} 이(가) 없습니다. 먼저 실행하세요: sudo apt install python3-flask python3-waitress python3-yaml")

USER, PASSWORD, NAME, LAN = "admin", "demo-1234", "demo-server", "192.168.0.10"
MB = 2 ** 20
SIZE = {"": 1, "b": 1, "k": 2 ** 10, "kb": 2 ** 10, "m": MB, "mb": MB, "g": 2 ** 30, "gb": 2 ** 30}


# ---------------- docker compose config 를 흉내 낸다. 흔히 쓰는 짧은 표기만 길게 푼다 ----------------
def _bytes(v):
    s = str(v).strip().lower()
    n = s.rstrip("bkmg")
    return str(int(float(n) * SIZE[s[len(n):]]))


def _port(v):
    if isinstance(v, dict):
        return {"mode": "ingress", "protocol": "tcp", **v, "target": int(v["target"]), **({"published": str(v["published"])} if v.get("published") else {})}
    body, _, proto = str(v).partition("/")
    *front, target = body.rsplit(":", 2) if not body.startswith("[") else body[1:].replace("]:", ":", 1).rsplit(":", 2)
    out = {"mode": "ingress", "target": int(target), "protocol": proto or "tcp"}
    if front:
        out["published"] = front[-1]
    if len(front) == 2:
        out["host_ip"] = front[0]
    return out


def _volume(v, folder, names):
    if isinstance(v, dict):
        return v
    parts = str(v).split(":")
    if len(parts) == 1:
        return {"type": "volume", "target": parts[0], "volume": {}}
    src, dst, ro = parts[0], parts[1], "ro" in parts[2:]
    out = {"type": "volume", "source": src, "target": dst, "volume": {}}
    if src[:1] in "./~":
        out = {"type": "bind", "source": os.path.normpath(os.path.join(folder, src)), "target": dst, "bind": {}}
    elif src not in names:
        raise ValueError(f'service refers to undefined volume {src}')
    return {**out, **({"read_only": True} if ro else {})}


def _pairs(v):
    if isinstance(v, list):
        v = {k: (x if eq else None) for k, eq, x in (str(i).partition("=") for i in v)}
    return {str(k): None if x is None else str(x).lower() if isinstance(x, bool) else str(x) for k, x in (v or {}).items()}


def compose_config(name, folder, text):
    """(코드, 결과, 오류)"""
    try:
        doc = yaml.safe_load(text)
        if not isinstance(doc, dict) or not isinstance(doc.get("services"), dict) or not doc["services"]:
            raise ValueError("no service selected")
        vols, nets, out = doc.get("volumes") or {}, doc.get("networks") or {}, {}
        for svc, s in doc["services"].items():
            if not isinstance(s, dict) or not (s.get("image") or s.get("build")):
                raise ValueError(f'service "{svc}" has neither an image nor a build context specified')
            s = {"command": None, "entrypoint": None, "networks": {"default": None}, **s}
            for k in ("command", "entrypoint"):
                s[k] = shlex.split(s[k]) if isinstance(s[k], str) else s[k]
            for k in ("environment", "labels"):
                if k in s:
                    s[k] = _pairs(s[k])
            for k in ("networks", "depends_on"):
                if isinstance(s.get(k), list):
                    s[k] = {x: {"condition": "service_started", "required": True} if k == "depends_on" else None for x in s[k]}
            if "ports" in s:
                s["ports"] = [_port(x) for x in s["ports"] or []]
            if "volumes" in s:
                s["volumes"] = [_volume(x, folder, vols) for x in s["volumes"] or []]
            if "mem_limit" in s:
                s["mem_limit"] = _bytes(s["mem_limit"])
            if isinstance((s.get("healthcheck") or {}).get("test"), str):
                s["healthcheck"] = {**s["healthcheck"], "test": ["CMD-SHELL", s["healthcheck"]["test"]]}
            out[svc] = s
        full = lambda group: {k: {"name": f"{name}_{k}", **(v or {})} for k, v in group.items()}   # noqa: E731
        return 0, json.dumps({"name": name, "services": out, "networks": full({"default": {}, **nets}), "volumes": full(vols)}), ""
    except (yaml.YAMLError, ValueError, TypeError, KeyError, AttributeError) as e:
        return 1, "", str(e)


# ---------------- 가짜 서버 ----------------
def build(tmp):
    os.environ.update(DAC_HOME=tmp + "/home", DAC_AUDIT_SYSLOG="0", DAC_BROKER_SOCK=tmp + "/b.sock")
    import socket
    socket.gethostname = lambda: NAME   # 이 컴퓨터의 이름을 화면에 보이지 않는다
    from broker import job, server
    from dac.core import auth
    from dac.engine import engine_jobs, metrics, stack_jobs as sj, updates
    from dac.engine.dockerapi import Docker
    from dac.engine.jobs import Store
    from dac.web import create_app
    from fakecontainers import StatefulDocker
    from test_update import ImageHost

    class Host(ImageHost):
        def output(self, cmd, *, env, user=None, cwd="/", timeout=60):
            if "config" not in cmd:
                return 1, "", "demo"
            with open(cmd[cmd.index("-f") + 1], encoding="utf-8") as f:
                return compose_config(cmd[cmd.index("-p") + 1], cwd, f.read())

        def run(self, cmd, log=None, timeout=60, env=None):
            if "compose" in cmd:
                time.sleep(.6)
            out = super().run(cmd, log, timeout, env)
            for c in list(fake.containers.values()):
                if c.get("_svc"):   # compose 가 만드는 것처럼 묶음의 네트워크에 넣는다
                    net = f"{c['Config']['Labels'][sj.PROJECT]}_default"
                    c["NetworkSettings"]["Networks"] = {net: {}}
                    if net not in fake.networks:
                        fake.network(net, labels={sj.PROJECT: net[:-8], "com.docker.compose.network": "default"})
            return out

    fake = StatefulDocker(tmp + "/d.sock").start()
    api = Docker(fake.path, timeout=5)
    host = Host(tmp + "/root", api)
    host.fake, use, turn, clock = fake, {}, {}, [time.time()]
    ago = lambda sec: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - sec))   # noqa: E731

    def stats(i):
        mem, cpu = use.get(i, (90 * MB, 1.5))
        base = turn.setdefault(i, [0, 0, len(turn)])
        base[0] += int(1000 * cpu * (1 + .4 * math.sin(clock[0] / 47 + base[2]) + .25 * math.sin(clock[0] / 13 + base[2])))
        base[1] += 100000
        return {"cpu_stats": {"cpu_usage": {"total_usage": base[0]}, "system_cpu_usage": base[1]}, "memory_stats": {"usage": mem}}

    for d in (api, broker_api := Docker(fake.path, timeout=5), meter_api := Docker(fake.path, timeout=5)):
        d.stats = stats
    fake.pull_lines = [{"status": "Pulling"}, {"status": "Pull complete"}]
    with open(host.path("/proc/meminfo"), "w") as f:
        f.write("MemTotal: 8000000 kB\nMemAvailable: 4400000 kB\n")
    ticks = [0]

    def tick(at):
        ticks[0] += 1
        with open(host.path("/proc/stat"), "w") as f:
            f.write(f"cpu  {12 * ticks[0] + int(6 * math.sin(ticks[0] / 9))} 0 0 {88 * ticks[0]} 0 0 0 0 0 0\n")
        clock[0] = at
        meter.tick(at)

    add_volume = fake.add_volume

    def volume(name, labels=None, options=None):
        add_volume(name, labels, options)
        where = f"/var/lib/docker/volumes/{name}/_data"
        fake.volumes[name]["Mountpoint"] = where
        os.makedirs(host.path(where), exist_ok=True)
    fake.add_volume = volume

    def add(name, image, *, stack=None, mem=90, limit=0, cpu=1.5, ports=(), status="running", text="Up 3 hours", log=(), since=11000, health=None, exit_code=0, mounts=None, inside=None):
        labels = {sj.PROJECT: stack, "com.docker.compose.service": name.split("-")[1]} if stack else {}
        i = fake.add(name, status, image, labels=labels, host={"Memory": limit * MB} if limit else None, mounts=mounts,
                     ports=[{"IP": ip, "PublicPort": p, "PrivatePort": q, "Type": "tcp"} for ip, p, q in ports] + [{"PrivatePort": inside, "Type": "tcp"}] * bool(inside))
        c = fake.containers[i]
        c["_status"], use[i] = text, (mem * MB, cpu)
        c["_tlog"] = [(time.time_ns() - int((since if status != "running" else 0) + (len(log) - n) * 7) * 10 ** 9, 2 if "rror" in x else 1, x) for n, x in enumerate(log)]
        c["NetworkSettings"]["Networks"] = {f"{stack}_default" if stack else "bridge": {}}
        c["State"].update(StartedAt=ago(since), FinishedAt=ago(since), ExitCode=exit_code)
        if health:
            c["State"]["Health"] = {"Status": "unhealthy", "Log": [{"Output": health}]}
        if stack:
            c["HostConfig"]["PortBindings"] = {f"{q}/tcp": [{"HostIp": ip, "HostPort": str(p)}] for ip, p, q in ports}
        return c

    for ref in ("nginx:1.29", "postgres:17", "node:24-slim", "grafana/grafana:12", "redis:8", "python:3.13"):
        fake.pull(ref)
    for n, i in enumerate(fake.images.values()):
        i.update(Size=(48 + 71 * n % 390) * MB, Created=int(time.time()) - (n + 2) * 86400 * 5)
        ref = i["RepoTags"][0].split(":")[0]
        port, folder = {"nginx": (80, None), "postgres": (5432, "/var/lib/postgresql/data"), "redis": (6379, "/data"), "grafana/grafana": (3000, "/var/lib/grafana")}.get(ref, (None, None))
        i["Config"] = {"ExposedPorts": {f"{port}/tcp": {}} if port else None, "Volumes": {folder: {}} if folder else None}
    volume("shop_data", {sj.PROJECT: "shop", "com.docker.compose.volume": "data"})
    fake.network("shop_default", labels={sj.PROJECT: "shop", "com.docker.compose.network": "default"})
    add("shop-web-1", "nginx:1.29", stack="shop", mem=119, limit=128, cpu=3, ports=[(LAN, 8080, 80)], log=["GET / 200", "GET /cart 200", "POST /order 502"] * 8)
    add("shop-api-1", "node:24-slim", stack="shop", mem=179, limit=512, cpu=5, text="Up 3 hours (unhealthy)", health="curl: (7) Failed to connect to localhost port 3000",
        log=["listening on 3000", "Error: connect ECONNREFUSED shop-db-1:5432"] * 8)
    add("shop-db-1", "postgres:17", stack="shop", inside=5432, mem=170, limit=1024, cpu=4, log=["database system is ready to accept connections", "checkpoint complete"] * 6,
        mounts=[{"Type": "volume", "Name": "shop_data", "Destination": "/var/lib/postgresql/data", "RW": True}])
    add("grafana", "grafana/grafana:12", mem=210, cpu=4, ports=[("127.0.0.1", 3000, 3000)], log=["HTTP Server Listen"])
    add("old-mysql", "mysql:8", mem=420, cpu=2, ports=[("0.0.0.0", 3306, 3306)], log=["ready for connections"])
    add("report-batch", "python:3.13", status="exited", text="Exited (1) 4 hours ago", exit_code=1, since=17600, log=["Traceback (most recent call last):", "ModuleNotFoundError: No module named 'requests'"])
    add("old-wiki", "dokuwiki:2025", status="exited", text="Exited (0) 3 days ago", since=260000)

    base = fake.handle

    def handle(method, path, query, body):   # 켜고 끄면 상태 글도 바뀐다
        if path == "/auth":
            return 401, {"message": "unauthorized: incorrect username or password"}   # 토큰을 받지 않는다
        r, parts = base(method, path, query, body), path.split("/")
        if method == "POST" and len(parts) == 4 and parts[3] in ("start", "stop", "restart") and r and r[0] < 400:
            time.sleep(.5)
            c, up = fake.find(parts[2]), parts[3] != "stop"
            c["_status"] = "Up 1 second" if up else "Exited (0) 1 second ago"
            c["State"].update(StartedAt=ago(1), FinishedAt=ago(1), ExitCode=0)
            c["State"].pop("Health", None)
        return r
    fake.handle = handle

    db = tmp + "/metrics.db"
    store = metrics.Store(db)
    meter = metrics.Collector(host, meter_api, store)
    meter.disk = lambda: (54, 100)

    # DAC 로 만든 묶음: 이력, 새 버전
    def save(text, create=False):
        sj.compose(host, {"name": "blog", "text": text, "exposure": "lan", "create": create, "secrets": {}, "version": None, "backup": False},
                   engine_jobs.Progress(lambda _s: None, lambda _l: None, who=USER))
    text = (f"services:\n  web:\n    image: nginx:1.29\n    ports: ['{LAN}:18080:80']\n    environment: {{TZ: UTC}}\n    mem_limit: 256m\n"
            "  db:\n    image: postgres:17\n    environment: {POSTGRES_PASSWORD: demo-secret-value}\n    volumes: ['data:/var/lib/postgresql/data']\nvolumes: {data: {}}\n")
    save(text, True)
    save(text.replace("TZ: UTC", "TZ: Asia/Seoul"))
    for c in fake.containers.values():
        if "blog" in c["Name"]:
            c["_ports"] = c["_ports"] or [{"PrivatePort": 5432, "Type": "tcp"}]
            c["HostConfig"]["Memory"] = 256 * MB if "web" in c["Name"] else 0
            c["_tlog"] = [(time.time_ns() - n * 5 * 10 ** 9, 1, "GET / 200" if "web" in c["Name"] else "checkpoint complete") for n in range(20, 0, -1)]
    fake.release("grafana/grafana:12", 2)
    updates.Checker(host, api).tick(time.time())
    for k in range(180):
        tick(time.time() - 1800 + k * 10)

    # 웹, 중개 서비스, 실행기 (실제 코드)
    jobs, journal = Store(tmp + "/jobs"), server.Journal(stream=None)
    srv = server.BrokerServer(tmp + "/b.sock", allowed_uids=[os.getuid()], docker=broker_api, settings={"stacks_dir": host.path(sj.STACKS), "metrics_db": db}, host=host, journal=journal, jobs=jobs)

    def forever(fn, every):
        def loop():
            while True:
                try:
                    fn()
                except Exception as e:  # noqa: BLE001 - 데모가 멈추지 않게
                    print(f"[데모] {type(e).__name__}: {e}", file=sys.stderr)
                time.sleep(every)
        threading.Thread(target=loop, daemon=True).start()

    threading.Thread(target=srv.serve_forever, daemon=True).start()
    forever(lambda: job.Runner(jobs, host, journal).drain(), .3)
    forever(lambda: tick(time.time()), 10)

    auth.set_password(USER, PASSWORD)
    app = create_app({"DEMO": f"{USER} / {PASSWORD}"})

    @app.before_request
    def stay_inside():
        from flask import request
        from dac.core import ops
        if request.method != "GET" and request.path.startswith(("/api/nodes", "/api/notify")):
            return ops.bad("demo.blocked", 403)
        return None
    return app


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 5200
    tmp = tempfile.mkdtemp(prefix="dac-demo-")
    atexit.register(shutil.rmtree, tmp, ignore_errors=True)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    app = build(tmp)
    print(f"데모: http://127.0.0.1:{port}   이름 {USER}, 비밀번호 {PASSWORD}   (끝내기 Ctrl+C)", flush=True)
    waitress.serve(app, host="127.0.0.1", port=port, threads=32, ident=None)


if __name__ == "__main__":
    main()
