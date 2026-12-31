"""실제 도커에서 로그 합쳐 보기와 백업 내려받기를 확인한다. 자동 시험에는 들어가지 않는다. DAC 를 설치한 서버에서 실행한다.

    sudo python3 tests/real/verify_logs.py    (이미지를 내려받은 뒤 1분쯤)

묶음 dacverify-logs 를 만들고 끝나면 백업까지 지운다. 내려받은 busybox:1.37 은 남긴다. 다른 것은 건드리지 않는다.
"""
import base64
import io
import os
import sys
import tarfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from dac.engine import engine_jobs, logs, stack_backup as sb, stack_jobs as sj, transfer  # noqa: E402
from dac.engine.actions import Context  # noqa: E402
from dac.engine.dockerapi import Docker  # noqa: E402
from dac.engine.hostinfo import Host  # noqa: E402

NAME = "dacverify-logs"
TEXT = """# DAC 확인용
services:
  a:
    image: busybox:1.37
    command: ["sh", "-c", "i=0; while true; do i=$$((i+1)); echo a-$$i; sleep 0.1; done"]
  b:
    image: busybox:1.37
    logging: {driver: local}
    command: ["sh", "-c", "i=0; while true; do i=$$((i+1)); echo b-$$i; sleep 0.3; done"]
  mute:
    image: busybox:1.37
    logging: {driver: none}
    command: ["sleep", "600"]
  keep:
    image: busybox:1.37
    command: ["sh", "-c", "head -c 3000000 /dev/urandom > /d/x; sleep 600"]
    volumes: ['data:/d']
volumes: {data: {}}
"""


def main():
    if os.geteuid() != 0:
        sys.exit("sudo 로 실행하세요")
    docker = Docker()
    host = Host(docker=docker)
    if sj.load_meta(host, NAME) or any(sj._project_of(c) == NAME for c in docker.containers()) or sb.backups(host, NAME):
        sys.exit(f"{NAME} 이 이미 있습니다. 이전 확인이 끝나지 않았으면 지운 뒤 다시 실행하세요")
    log, bad = [], []
    p = engine_jobs.Progress(lambda s: None, log.append, who="verify")

    def report(what, ok):
        print("통과" if ok else "실패", what, flush=True)
        if not ok:
            bad.append(what)

    def read(sec=None, **params):
        """sec 초 동안 읽고 끊는다. 없으면 끝까지."""
        ctx = Context(docker, {}, host=host)
        if sec:
            threading.Timer(sec, ctx.cancel).start()
        return list(logs.log_read(ctx, params or {"name": NAME}))

    lines = lambda ev: [e for e in ev if e["event"] == "line"]   # noqa: E731
    count = lambda ev, svc: [int(e["line"].split("-")[1]) for e in lines(ev) if e["line"].startswith(svc + "-")]   # noqa: E731
    try:
        sj.compose(host, {"name": NAME, "text": TEXT, "exposure": "local", "create": True, "secrets": {}, "version": None, "backup": False}, p)
        time.sleep(6)
        ev = read(name=NAME, follow=False)
        report("json-file 과 local 드라이버의 로그를 함께 읽음", bool(count(ev, "a") and count(ev, "b")))
        report("시간 순서", [e["at"] for e in lines(ev)] == sorted(e["at"] for e in lines(ev)))
        report("로그를 남기지 않는 컨테이너의 이름을 알림", any("mute" in n for n in ev[0]["skipped"]))
        ev = read(sec=8, name=NAME, tail=20)
        for svc in "ab":
            n = count(ev, svc)
            report(f"이어서 읽을 때 빠지거나 겹치지 않음 ({svc}: {len(n)}줄)", len(n) > 15 and n == list(range(n[0], n[0] + len(n))))
        cid = sj._members(host, NAME)["a"][0]["Id"]
        threading.Timer(2, lambda: docker.request("POST", f"/containers/{cid}/restart", query={"t": "0"}, timeout=60)).start()
        n = count(read(sec=12, name=NAME, tail=0), "a")
        report("도중에 다시 켜진 컨테이너를 이어서 따라감", 1 in n and n.index(1) > 0 and len(n) > n.index(1) + 5)
        report("하나만 읽기, 기간", len(lines(read(container=cid, minutes=1, tail=5000, follow=False))) > 10)

        bid = sb.create(host, {"name": NAME}, p)["id"]
        ctx = Context(docker, {}, host=host)
        d, raw = sb.backup_fetch(ctx, {"name": NAME, "id": bid})["data"], b""
        try:
            while len(raw) < d["size"]:
                raw += base64.b64decode(transfer.read(ctx, {"id": d["id"], "offset": len(raw)})["data"]["data"])
        finally:
            transfer.drop(host, d["id"])
        with tarfile.open(fileobj=io.BytesIO(raw)) as t:
            vol = next(m for m in t if "/vol-" in m.name)
            with tarfile.open(fileobj=io.BytesIO(t.extractfile(vol).read())) as inner:
                report("내려받은 백업에서 볼륨의 파일을 꺼냄", any(m.name.endswith("x") and m.size == 3000000 for m in inner))
    finally:
        print("정리하는 중…", flush=True)
        for b in sb.backups(host, NAME):
            sb.remove(host, {"name": NAME, "id": b["id"]}, p)
        if sj.load_meta(host, NAME):
            sj.remove(host, {"name": NAME, "confirm": NAME, "with_data": True}, p)
    left = [c for c in docker.containers() if sj._project_of(c) == NAME] + [v for v in docker.volumes() if v["Name"].startswith(NAME)] + sb.backups(host, NAME)
    report("남은 것 없음", not left)
    if bad:
        print("\n--- 마지막 기록 ---", *log[-60:], sep="\n")
        sys.exit(1)
    print("모두 통과")


if __name__ == "__main__":
    main()
