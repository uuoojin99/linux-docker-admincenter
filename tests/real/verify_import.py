"""실제 도커에서 'DAC로 가져오기'를 확인한다. 자동 시험에는 들어가지 않는다. DAC 를 설치한 서버에서 실행한다.

    sudo python3 tests/real/verify_import.py    (이미지를 내려받은 뒤 3분쯤)

이름이 dacverify-imp 로 시작하는 묶음·볼륨·네트워크를 만들고 끝나면 지운다. 내려받은 nginx:1.29-alpine, postgres:17-alpine 은 남긴다. 다른 것은 건드리지 않는다.
웹+DB, 단일 DB, 사용자 네트워크 둘인 묶음을 가져와 데이터가 같은지, 편집되는지, 중간에 실패하면 원래대로 돌아오는지 본다.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from dac.engine import engine_jobs, stack_backup as sb, stack_import as si, stack_jobs as sj  # noqa: E402
from dac.engine.dockerapi import Docker  # noqa: E402
from dac.engine.hostinfo import Host  # noqa: E402
from dac.engine.jobs import JobError  # noqa: E402

PRE, PORT, PW = "dacverify-imp", 18941, "Imp0rt-s3cr3t$x"
DB = """image: postgres:17-alpine
    restart: always
    environment: {POSTGRES_PASSWORD: '%s', TZ: Asia/Seoul}
    volumes: ['data:/var/lib/postgresql/data']
    healthcheck: {test: [CMD-SHELL, pg_isready -U postgres], interval: 2s, retries: 20}""" % PW.replace("$", "$$")
WEB_DB = f"""services:
  web:
    image: nginx:1.29-alpine
    restart: unless-stopped
    ports: ['127.0.0.1:{PORT}:80']
    volumes: ['html:/usr/share/nginx/html']
    depends_on: {{db: {{condition: service_healthy}}}}
  db:
    {DB}
volumes: {{html: {{}}, data: {{}}}}
"""
TWO_NETS = f"""services:
  front:
    image: nginx:1.29-alpine
    restart: always
    ports: ['127.0.0.1:{PORT + 1}:80']
    networks: [pub]
  api:
    image: nginx:1.29-alpine
    container_name: {PRE}-the-api
    networks: [pub, priv]
  db:
    {DB}
    networks: [priv]
networks: {{pub: {{}}, priv: {{internal: true}}}}
volumes: {{data: {{}}}}
"""


def sh(*cmd, check=True, **kw):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300, check=False, **kw)
    if check and r.returncode:
        raise RuntimeError(f"{' '.join(cmd)}\n{r.stderr[-600:]}")
    return r.stdout


def main():
    if os.geteuid() != 0:
        sys.exit("sudo 로 실행하세요")
    docker = Docker()
    host = Host(docker=docker)
    ours = lambda: [n for n in [c["Names"][0].lstrip("/") for c in docker.containers()] + [x["Name"] for x in docker.volumes() + docker.networks()] if n.startswith(PRE)]   # noqa: E731
    if ours() or any(m["name"].startswith(PRE) for m in sj.all_meta(host)):
        sys.exit(f"{PRE} 로 시작하는 것이 이미 있습니다. 이전 확인이 끝나지 않았으면 지운 뒤 다시 실행하세요")
    if si.pending(host):
        sys.exit("끝나지 않은 가져오기가 있습니다")
    log, bad, tmp = [], [], tempfile.mkdtemp(prefix="dacverify-")
    p = engine_jobs.Progress(lambda s: None, log.append, who="verify")

    def report(what, ok):
        print("통과" if ok else "실패", what, flush=True)
        if not ok:
            bad.append(what)

    def compose(name, *args):
        return sh("/usr/bin/docker", "compose", "-p", name, "-f", f"{tmp}/{name}.yaml", *args)

    def sql(c, q):
        return sh("/usr/bin/docker", "exec", c, "psql", "-U", "postgres", "-Atc", q).strip()

    def fill(c):
        for _ in range(60):   # 처음 켜질 때 한 번 껐다 켠다
            try:
                sql(c, "CREATE TABLE IF NOT EXISTS t AS SELECT g AS n, md5(g::text) AS v FROM generate_series(1, 20000) g")
                return
            except RuntimeError:
                time.sleep(1)
        raise RuntimeError("postgres")

    sums = lambda c: sql(c, "SELECT count(*), md5(string_agg(v, '' ORDER BY n)) FROM t")   # noqa: E731
    state = lambda c: (lambda i: (i["State"]["Status"], i["HostConfig"]["RestartPolicy"]["Name"]))(docker.inspect(c))   # noqa: E731

    def bring(new, project=None, container=None):
        pl = si.plan(host, project, container, new, "local")
        report(f"{new}: 가져올 수 있고 미리보기에 비밀번호가 없음 (빠지는 것: {[d['code'] for d in pl['dropped']]})", not pl["blocked"] and "s3cr3t" not in pl["text"])
        t0 = time.monotonic()
        try:
            r = si.run(host, {"project": project, "container": container, "name": new, "exposure": "local", "ids": [c["id"] for c in pl["containers"]]}, p)
        except JobError as e:
            r = {"code": e.code, "detail": e.detail}
        print(f"     {time.monotonic() - t0:.0f}초 {r.get('code', '')} {r.get('detail', '')}".rstrip(), flush=True)
        return r

    def editable(new):
        with open(os.path.join(host.path(sj.STACKS), new, "compose.yaml"), encoding="utf-8") as f:
            text = f.read()
        r = sj.compose(host, {"name": new, "text": text.replace("services:", "# 고침\nservices:", 1).replace("Asia/Seoul", "UTC"), "exposure": "local", "create": False, "secrets": {}, "version": None, "backup": False}, p)
        return "s3cr3t" not in text and r["applied"] != "created" and sj.load_cfg(host, new)["services"]

    box = lambda new, svc: sj._members(host, new)[svc][0]["Id"]   # noqa: E731
    news = [f"{PRE}-new{i}" for i in (1, 2, 3)]
    try:
        # 1. 웹 + DB
        a = f"{PRE}-a"
        with open(f"{tmp}/{a}.yaml", "w", encoding="utf-8") as f:
            f.write(WEB_DB)
        compose(a, "up", "-d", "--wait")
        fill(f"{a}-db-1")
        sh("/usr/bin/docker", "exec", f"{a}-web-1", "sh", "-c", "echo mine > /usr/share/nginx/html/index.html; ln -s index.html /usr/share/nginx/html/l; chown 101:101 /usr/share/nginx/html/index.html")
        want, page = sums(f"{a}-db-1"), lambda port=PORT: sh("/usr/bin/curl", "-sS", f"http://127.0.0.1:{port}/", check=False).strip()

        cp = host.run
        host.run = lambda cmd, *x, **k: (1, "일부러 실패") if cmd[0] == "/usr/bin/cp" else cp(cmd, *x, **k)
        report("복사하다 실패하면 원래 것이 원래 정책으로 다시 켜짐", bring(news[0], a).get("code") == "import_undone" and state(f"{a}-web-1") == ("running", "unless-stopped") and state(f"{a}-db-1") == ("running", "always"))
        host.run = lambda cmd, *x, **k: (1, "일부러 실패") if "up" in cmd else cp(cmd, *x, **k)
        report("켜다 실패해도 같음", bring(news[0], a).get("code") == "import_undone" and state(f"{a}-db-1") == ("running", "always"))
        host.run = cp
        for _ in range(30):
            if "healthy" == docker.inspect(f"{a}-db-1")["State"].get("Health", {}).get("Status"):
                break
            time.sleep(1)
        report("되돌린 뒤 데이터와 웹이 그대로이고 새로 만든 것이 남지 않음", sums(f"{a}-db-1") == want and page() == "mine" and not [v for v in docker.volumes() if v["Name"].startswith(news[0])] and not sj.load_meta(host, news[0]) and not si.pending(host))

        report("웹+DB 를 가져옴", "code" not in bring(news[0], a))
        report("데이터가 같고 웹이 보임", sums(box(news[0], "db")) == want and page() == "mine" and sh("/usr/bin/docker", "exec", box(news[0], "web"), "stat", "-c", "%u %F", "/usr/share/nginx/html/index.html", "/usr/share/nginx/html/l").split("\n")[:2] == ["101 regular file", "0 symbolic link"])
        report("비밀번호가 $ 까지 같음", sh("/usr/bin/docker", "exec", box(news[0], "db"), "printenv", "POSTGRES_PASSWORD").strip() == PW)
        report("원래 것은 지우지 않고 멈춤, 자동 재시작 꺼짐", state(f"{a}-web-1") == ("exited", "no") and state(f"{a}-db-1") == ("exited", "no"))
        report("편집할 수 있고 데이터가 이어짐", bool(editable(news[0])) and sums(box(news[0], "db")) == want)

        # 2. docker run 으로 만든 DB 하나 (이름 없는 볼륨)
        b = f"{PRE}-solo"
        sh("/usr/bin/docker", "run", "-d", "--name", b, "--restart", "on-failure:3", "-e", f"POSTGRES_PASSWORD={PW}", "-p", f"127.0.0.1:{PORT + 2}:5432", "-m", "256m", "postgres:17-alpine")
        fill(b)
        want = sums(b)
        report("단일 DB 를 가져옴", "code" not in bring(news[1], container=docker.inspect(b)["Id"]))
        report("데이터가 같고 편집할 수 있음", sums(box(news[1], b)) == want and bool(editable(news[1])))

        # 3. 네트워크 둘
        c = f"{PRE}-c"
        with open(f"{tmp}/{c}.yaml", "w", encoding="utf-8") as f:
            f.write(TWO_NETS)
        compose(c, "up", "-d", "--wait")
        fill(f"{c}-db-1")
        want = sums(f"{c}-db-1")
        report("네트워크 둘인 묶음을 가져옴", "code" not in bring(news[2], c))
        find = lambda svc, host_: subprocess.run(["/usr/bin/docker", "exec", box(news[2], svc), "getent", "hosts", host_], capture_output=True, check=False).returncode == 0   # noqa: E731
        report("데이터가 같고, 서로 부르던 이름과 나뉜 네트워크가 그대로임", sums(box(news[2], "db")) == want and find("api", "db") and find("front", "api") and find("front", f"{PRE}-the-api") and not find("front", "db"))
        report("편집할 수 있음", bool(editable(news[2])))
    except Exception as e:  # noqa: BLE001
        report(f"도중에 멈춤: {type(e).__name__}: {e}", False)
    finally:
        print("정리하는 중…", flush=True)
        host.run = Host(docker=docker).run
        for n in si.pending(host):
            if n in news:
                si.recover(host, {}, p)
                break
        for n in news:
            if sj.load_meta(host, n):
                sj.remove(host, {"name": n, "confirm": n, "with_data": True}, p)
            shutil.rmtree(sb._dir(host, n), ignore_errors=True)
        for n in (f"{PRE}-a", f"{PRE}-c"):
            if os.path.exists(f"{tmp}/{n}.yaml"):
                compose(n, "down", "--volumes")
        sh("/usr/bin/docker", "rm", "-f", "-v", f"{PRE}-solo", check=False)
        shutil.rmtree(tmp)
    left = ours()
    report(f"남은 것 없음 {left or ''}", not left)
    if bad:
        print("\n--- 마지막 기록 ---", *log[-60:], sep="\n")
    print("\n" + ("모두 통과" if not bad else f"실패 {len(bad)}개: {json.dumps(bad, ensure_ascii=False)}"))
    sys.exit(bool(bad))


if __name__ == "__main__":
    main()
