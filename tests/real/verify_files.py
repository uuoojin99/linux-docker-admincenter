"""실제 도커에서 볼륨 파일의 보기·올리기·받기를 확인한다. 자동 시험에는 들어가지 않는다. DAC 를 설치한 서버에서 실행한다.

    sudo python3 tests/real/verify_files.py    (이미지를 내려받은 뒤 1분쯤)

묶음 dacverify-files 를 만들고 끝나면 지운다. 내려받은 nginx:1.29-alpine 과 postgres:17-alpine 은 남긴다. 다른 것은 건드리지 않는다.
큰 폴더의 목록을 도커의 파일 API 로 읽을 때와 시간을 비교해 보여 준다.
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from dac.engine import engine_jobs, stack_backup as sb, stack_jobs as sj, transfer, volume_files as vf  # noqa: E402
from dac.engine.dockerapi import Docker  # noqa: E402
from dac.engine.hostinfo import Host  # noqa: E402
from dac.engine.jobs import JobError  # noqa: E402

NAME, PORT, MANY = "dacverify-files", 18933, 20000
TEXT = f"""# DAC 확인용
services:
  web:
    image: nginx:1.29-alpine
    ports: ['127.0.0.1:{PORT}:80']
    volumes: ['html:/usr/share/nginx/html']
  db:
    image: postgres:17-alpine
    environment: {{POSTGRES_PASSWORD: dacverify}}
    volumes: ['data:/var/lib/postgresql/data']
volumes: {{html: {{}}, data: {{}}}}
"""


def main():
    if os.geteuid() != 0:
        sys.exit("sudo 로 실행하세요")
    docker = Docker()
    host = Host(docker=docker)
    if sj.load_meta(host, NAME) or any(sj._project_of(c) == NAME for c in docker.containers()):
        sys.exit(f"{NAME} 이 이미 있습니다. 이전 확인이 끝나지 않았으면 지운 뒤 다시 실행하세요")
    log, bad = [], []
    p = engine_jobs.Progress(lambda s: None, log.append, who="verify")

    def report(what, ok):
        print("통과" if ok else "실패", what, flush=True)
        if not ok:
            bad.append(what)

    def run(fn, volume="html", path="", **more):
        try:
            return fn(host, {"name": NAME, "volume": volume, "path": path, **more}, p)
        except JobError as e:
            return {"code": e.code, "detail": e.detail}

    def put(files, volume="html", path="", unpack=False, replace=True):
        tid = transfer.create(host, {"kind": "upload", "name": NAME, "volume": volume, "path": path, "unpack": unpack, "files": [{"path": n, "size": len(d)} for n, d in files]})
        for i, (_n, d) in enumerate(files):
            with open(transfer.path(host, tid, str(i)), "wb") as f:
                f.write(d)
        try:
            return run(vf.upload, volume, path, id=tid, replace=replace)
        finally:
            transfer.drop(host, tid)

    cid = lambda svc: sj._members(host, NAME)[svc][0]["Id"]   # noqa: E731
    inside = lambda svc, *cmd: subprocess.run(["/usr/bin/docker", "exec", cid(svc), *cmd], capture_output=True, text=True, timeout=120, check=False)   # noqa: E731
    page = lambda path="": subprocess.run(["/usr/bin/curl", "-sS", f"http://127.0.0.1:{PORT}/{path}"], capture_output=True, text=True, check=False).stdout   # noqa: E731
    names = lambda r: {x["name"]: x["kind"] for x in r.get("rows", [])}   # noqa: E731
    try:
        sj.compose(host, {"name": NAME, "text": TEXT, "exposure": "local", "create": True, "secrets": {}, "version": None, "backup": False}, p)
        report("새 볼륨에 이미지의 파일이 보임", names(run(vf.files)).get("index.html") == "file")
        report("덮어쓰기 전에 물음", put([("index.html", b"x")], replace=False).get("code") == "file_exists" and "nginx" in page())
        r = put([("index.html", "<h1>내 페이지</h1>".encode()), ("sub/a.txt", b"hello")])
        report(f"올린 HTML 이 바로 보임 ({r})", "내 페이지" in page() and page("sub/a.txt") == "hello")
        report("파일 주인이 폴더와 같고 컨테이너가 읽을 수 있음", inside("web", "stat", "-c", "%u %a", "/usr/share/nginx/html/sub/a.txt").stdout.strip() == inside("web", "stat", "-c", "%u", "/usr/share/nginx/html").stdout.strip() + " 644")
        b = io.BytesIO()
        with tarfile.open(fileobj=b, mode="w:gz") as t:
            m = tarfile.TarInfo("./t/b.txt")
            m.size = 3
            t.addfile(m, io.BytesIO(b"tar"))
        put([("a.tar.gz", b.getvalue())], unpack=True)
        report("압축을 풀어 넣음", page("t/b.txt") == "tar")
        r = run(vf.fetch, path="sub/a.txt")
        with open(transfer.path(host, r["id"], "0"), "rb") as f:
            report("받은 내용이 같음", f.read() == b"hello")
        transfer.drop(host, r["id"])

        inside("web", "ln", "-s", "/etc", "/usr/share/nginx/html/out")
        report("링크로 볼륨 밖에 쓰거나 읽을 수 없음", put([("dacverify-x", b"x")], path="out").get("code") == "file_unsafe" and put([("out", b"x")]).get("code") == "file_unsafe"
               and run(vf.fetch, path="out/passwd").get("code") == "file_unsafe" and run(vf.files, path="out").get("code") == "file_unsafe" and not os.path.exists("/etc/dacverify-x"))

        report("주인만 읽는 데이터베이스 폴더도 목록이 보임", "PG_VERSION" in names(run(vf.files, "data")) or "17" in names(run(vf.files, "data")))
        report("켜진 데이터베이스에는 올릴 수 없음", put([("x", b"x")], "data").get("code") == "volume_db_running")

        inside("web", "sh", "-c", f"mkdir /usr/share/nginx/html/many && cd /usr/share/nginx/html/many && seq 1 {MANY} | xargs touch && head -c 200000000 /dev/zero > big")
        t0 = time.monotonic()
        r = run(vf.files, path="many")
        t1 = time.monotonic()
        subprocess.run(["/usr/bin/docker", "cp", f"{cid('web')}:/usr/share/nginx/html/many", "-"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300, check=False)
        t2 = time.monotonic()
        report(f"파일 {MANY}개와 200MB 가 든 폴더의 목록: DAC {t1 - t0:.2f}초, 도커의 파일 API {t2 - t1:.2f}초", r.get("total") == MANY + 1 and len(r["rows"]) == vf.LIST_MAX and t1 - t0 < 3)

        sj.stop(host, {"name": NAME}, p)
        report("멈춘 뒤에도 보고 올릴 수 있음", "sub" in names(run(vf.files)) and put([("later.txt", b"1")]).get("files") == 1)
        sj.start(host, {"name": NAME}, p)
        report("다시 켜도 남아 있음", page("later.txt") == "1")
    finally:
        print("정리하는 중…", flush=True)
        if sj.load_meta(host, NAME):
            sj.remove(host, {"name": NAME, "confirm": NAME, "with_data": True}, p)
        shutil.rmtree(sb._dir(host, NAME), ignore_errors=True)
    left = [c for c in docker.containers() if sj._project_of(c) == NAME] + [v for v in docker.volumes() if v["Name"].startswith(NAME)]
    report("남은 것 없음", not left and not os.path.exists(os.path.join(sj.STACKS, NAME)))
    if bad:
        print("\n--- 마지막 기록 ---", *log[-40:], sep="\n")
    print("\n" + ("모두 통과" if not bad else f"실패 {len(bad)}개: {json.dumps(bad, ensure_ascii=False)}"))
    sys.exit(bool(bad))


if __name__ == "__main__":
    main()
