"""실제 도커에서 템플릿을 만들고 확인한 뒤 지운다. 자동 시험에는 들어가지 않는다.

    sudo python3 tests/real/verify_templates.py            모두 (이미지를 받느라 몇 분 걸릴 수 있음)
    sudo python3 tests/real/verify_templates.py site app    고른 것만

만드는 것의 이름은 모두 dacverify- 로 시작하고, 끝나면 저장 데이터까지 지운다. 받은 이미지는 남긴다.
도메인이 필요한 site-https 는 정책과 설정 검사만 자동 시험에서 한다.
"""
import os
import secrets
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from dac.engine import engine_jobs, jobkinds, stack_backup as sb, stack_jobs as sj, topology  # noqa: E402
from dac.engine.dockerapi import Docker  # noqa: E402
from dac.engine.hostinfo import Host  # noqa: E402
from dac.engine.jobs import JobError  # noqa: E402

# 두 줄로 나눠 동시에 확인한다. 동시에 뜨는 것의 메모리 상한 합이 2GB 를 넘지 않게 묶었다
LANES = [["blog", "site", "db-redis", "app-node"], ["app", "db-postgres", "db-mysql", "app-python"]]
ALONE = ["app-scale", "app-java"]   # 메모리를 많이 써서 위의 것이 끝난 뒤 하나씩 확인한다
ALL = [t for lane in LANES for t in lane] + ALONE
host = Host(docker=Docker())


def job(progress, kind, **p):
    jobkinds.validate(kind, p)
    return jobkinds.JOBS[kind](host, p, progress)


def http(port, path="/", data=None):
    body = urllib.parse.urlencode(data).encode() if data else None
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", body, timeout=20) as r:
        return r.read().decode("utf-8", "replace")


def inside(name, service, *cmd):
    r = subprocess.run(["/usr/bin/docker", "exec", f"{name}-{service}-1", *cmd], capture_output=True, text=True, timeout=30, check=False)
    return r.returncode, (r.stdout + r.stderr).strip()


PY_APP = """import os, psycopg2
from http.server import BaseHTTPRequestHandler, HTTPServer
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        db = psycopg2.connect(host=os.environ["DB_HOST"], user=os.environ["DB_USER"], dbname=os.environ["DB_NAME"], password=open(os.environ["DB_PASSWORD_FILE"]).read())
        cur = db.cursor(); cur.execute("select 41+1"); body = ("db %s" % cur.fetchone()[0]).encode(); db.close()
        self.send_response(200); self.end_headers(); self.wfile.write(body)
HTTPServer(("0.0.0.0", 5000), H).serve_forever()
"""
APPS = {"app-python": ({"requirements.txt": "psycopg2-binary==2.9.13\n", "app.py": PY_APP}, "app.py", 5000),
        "app-node": ({"package.json": '{"name": "t", "version": "1.0.0", "scripts": {"start": "node server.js"}}',
                      "server.js": "require('http').createServer((q, r) => r.end('node ok')).listen(3000, '0.0.0.0')"}, None, 3000)}


def upload(tid):
    """웹이 올린 것과 같은 모양으로 zip 을 만든다. 실행기가 다 쓰면 지운다."""
    files, entry, port = APPS[tid]
    d, st = host.path(sj.UPLOADS), os.stat(os.path.dirname(host.path(sj.UPLOADS)))
    if not os.path.isdir(d):
        os.mkdir(d, 0o700)
        os.chown(d, st.st_uid, st.st_gid)
    token = secrets.token_hex(16)
    path = os.path.join(d, token + ".zip")
    with zipfile.ZipFile(path, "w") as z:
        for k, v in files.items():
            z.writestr(k, v)
    os.chown(path, st.st_uid, st.st_gid)
    return {"upload": token, "entry": entry, "port": port}


def sql(name, q):
    return inside(name, "db", "sh", "-c", 'PGPASSWORD="$(cat /run/secrets/db_password)" psql -h "$(hostname -i)" -U app -tAc "$1"', "_", q)


def check(tid, name, port, progress):
    """확인할 것: (설명, 통과 여부)"""
    if tid == "site":
        yield "페이지가 열림", "홈페이지가 열렸습니다" in http(port)
    if tid == "blog":
        yield "블로그 설치 화면이 열림", "WordPress" in http(port, "/wp-admin/install.php")
    if tid in ("app", "app-scale", "app-java"):
        nodes = [topology._node(c) for c in host.docker.containers() if sj._project_of(c) == name]
        role = {n["id"]: n["service"] for n in nodes}
        seen = {(role[x["from"]], role[x["to"]]) for x in topology.links(nodes)}
        yield "구성도의 연결이 맞음 (웹→앱→DB)", ("web", "app") in seen and ("app", "db") in seen and not {("web", "db"), ("web", "cache")} & seen
    if tid == "app-java":
        http(port, data={"text": "자바 <글>"})
        yield "Java 앱에 적은 글이 MySQL 에 저장됨", "자바 &lt;글&gt;" in http(port)
    if tid == "app-scale":
        word = f"확인-{time.time_ns()}"
        http(port, data={"text": word})
        pages = [http(port) for _ in range(12)]
        yield "어느 앱이 답해도 같은 글이 보임", all(word in x for x in pages)
        yield "앱 두 개가 나눠 맡음", len({x.split("이 화면을 만든 앱: ")[1].split("<")[0] for x in pages}) == 2
        yield "웹 서버에서 Redis 로 접속되지 않음", inside(name, "web", "nc", "-z", "-w", "3", "cache", "6379")[0] == 1
    if tid == "app":
        word = f"확인-{time.time_ns()}"
        http(port, data={"text": word})
        yield "적은 글이 저장됨", word in http(port)
        rc, out = inside(name, "app", "python", "-c", "import socket; socket.create_connection(('db', 5432), 3); print('ok')")
        yield "프로그램에서 데이터베이스로 접속됨", rc == 0 and out == "ok"
        rc, out = inside(name, "web", "nc", "-z", "-w", "3", "app", "8000")
        yield "웹 서버에서 프로그램으로 접속됨 (아래 확인이 의미 있는지)", rc == 0
        db = next(c for c in host.docker.containers() if c["Names"][0] == f"/{name}-db-1")
        for where in ("db", *(n["IPAddress"] for n in db["NetworkSettings"]["Networks"].values())):
            rc, out = inside(name, "web", "nc", "-z", "-w", "3", where, "5432")
            yield f"웹 서버에서 데이터베이스로 접속되지 않음 ({'이름' if where == 'db' else '주소'})", rc == 1
        sj.stop(host, {"name": name}, progress)
        sj.start(host, {"name": name}, progress)
        yield "중지했다가 시작해도 글이 남아 있음", word in http(port)
    if tid == "db-postgres":
        rc, out = inside(name, "db", "sh", "-c", 'PGPASSWORD="$(cat /run/secrets/db_password)" psql -h "$(hostname -i)" -U app -tAc "select 41+1"')
        yield "비밀번호로 접속됨", (rc, out) == (0, "42")
        rc, _ = inside(name, "db", "sh", "-c", 'PGPASSWORD=wrong psql -h "$(hostname -i)" -U app -tAc "select 1"')
        yield "틀린 비밀번호는 거부됨", rc != 0
        sql(name, "create table t as select g as id, md5(g::text) as v from generate_series(1, 1000) g")
        q = "select count(*) || ' ' || md5(string_agg(v, ',' order by id)) from t"
        first = sql(name, q)
        bid = job(progress, "docker_backup.create", name=name)["id"]
        yield "백업한 뒤 다시 켜짐", sql(name, q) == first
        sql(name, "delete from t where id > 10")
        yield "(데이터를 일부러 지움)", sql(name, q) != first
        job(progress, "docker_backup.restore", name=name, id=bid, confirm=name)
        yield "복원하면 데이터가 같음", first[0] == 0 and sql(name, q) == first
    if tid == "app-python":
        yield "내 Python 앱이 데이터베이스를 씀", http(port) == "db 42"
    if tid == "app-node":
        yield "내 Node 앱이 열림", http(port) == "node ok"
    if tid == "db-mysql":
        rc, out = inside(name, "db", "sh", "-c", 'MYSQL_PWD="$(cat /run/secrets/db_password)" mysql -h 127.0.0.1 -u app app -Ne "select 41+1"')
        yield "비밀번호로 접속됨", (rc, out) == (0, "42")
    if tid == "db-redis":
        rc, out = inside(name, "db", "redis-cli", "ping")
        yield "비밀번호 없이는 거부됨", "NOAUTH" in out


def verify(tid):
    """(출력할 줄, 실패 목록). 이번에 만든 것만 지운다."""
    name, port, made = f"dacverify-{tid}", 18080 + ALL.index(tid), False
    out, lines, bad = [f"[{tid}]"], [], []
    progress = engine_jobs.Progress(lambda s: print(f"  {tid}: {s}", flush=True), lines.append, lambda n: None)
    before = sj.load_meta(host, name)
    t0 = time.time()
    try:
        job(progress, "docker_stack.create", name=name, template=tid, exposure="local", port=port, domain=None, source=upload(tid) if tid in APPS else None)
        made = True
        out.append(f"   정상으로 시작됨 ({time.time() - t0:.0f}초)")
        for what, ok in check(tid, name, port, progress):
            out.append(f"   {'통과' if ok else '실패'} {what}")
            if not ok:
                bad.append(f"{tid}: {what}")
    except Exception as e:  # noqa: BLE001 - 어떤 오류든 알리고 정리한다
        code = getattr(e, "code", type(e).__name__)
        bad.append(f"{tid}: {code}")
        out += [f"   실패 {code} {getattr(e, 'detail', None) or e}", *("     | " + x for x in lines[-40:])]
    finally:
        if made or before is None and sj.load_meta(host, name):
            try:
                job(progress, "docker_stack.remove", name=name, confirm=name, with_data=True)
            except JobError as e:
                bad.append(f"{tid}: 정리 실패 {e.code} {e.detail}")
            if before is None:
                shutil.rmtree(sb._dir(host, name), ignore_errors=True)   # 이번에 만든 백업
    return out, bad


def main():
    if os.geteuid() != 0:
        sys.exit("sudo 로 실행하세요")
    os.umask(0o022)
    picked = sys.argv[1:] or ALL
    if set(picked) - set(ALL):
        sys.exit(f"고를 수 있는 것: {' '.join(ALL)}")
    host.docker.negotiate()
    lanes = [[t for t in lane if t in picked] for lane in LANES]
    with ThreadPoolExecutor(len(lanes)) as ex:
        results = [r for lane in ex.map(lambda lane: [verify(t) for t in lane], lanes) for r in lane]
    results += [verify(t) for t in ALONE if t in picked]
    bad = [b for _out, bs in results for b in bs]
    print("\n".join(ln for out, _b in results for ln in out))
    left = [c["Names"][0] for c in host.docker.containers() if c["Names"][0].startswith("/dacverify-")]
    left += [v["Name"] for v in host.docker.volumes() if v["Name"].startswith("dacverify-")]
    print("남은 것:", ", ".join(left) or "없음")
    print("결과:", "모두 통과" if not bad else f"실패 {len(bad)}건\n  " + "\n  ".join(bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
