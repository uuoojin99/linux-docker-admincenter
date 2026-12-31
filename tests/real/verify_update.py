"""실제 도커에서 업데이트, 되돌리기, 재시작 뒤 이미지 유지를 확인한다. 자동 시험에는 들어가지 않는다. DAC 를 설치한 서버에서 실행한다.

    sudo python3 tests/real/verify_update.py    (이미지를 내려받은 뒤 2~3분)

이 서버 안에서만 열리는 이미지 저장소(dacverify-registry, 127.0.0.1:18932)를 띄우고, 거기에 시험용 이미지를 올려 가며 묶음 dacverify-update 를 업데이트한다.
끝나면 이 스크립트가 만든 컨테이너, 볼륨, 백업, 이미지를 지운다. 내려받은 alpine:3 과 registry:2 는 남긴다. 다른 것은 건드리지 않는다.
"""
import os
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from dac.engine import stack_backup as sb, stack_jobs as sj, stack_update as su, updates  # noqa: E402
from dac.engine.actions import Context  # noqa: E402
from dac.engine.dockerapi import Docker, DockerError  # noqa: E402
from dac.engine.engine_jobs import Progress  # noqa: E402
from dac.engine.hostinfo import Host  # noqa: E402
from dac.engine.jobs import JobError  # noqa: E402

NAME, REG, PORT = "dacverify-update", "dacverify-registry", 18932
REF = f"127.0.0.1:{PORT}/dacverify:1"
TEXT = f"""# DAC 확인용
services:
  app:
    image: {REF}
    init: true
    volumes: ['data:/data']
  side:
    image: alpine:3
    command: [sleep, infinity]
    init: true
volumes: {{data: {{}}}}
"""
# 켜질 때마다 데이터에 한 줄을 쓴다. 되돌린 뒤 이 줄이 남아 있으면 데이터는 되돌아오지 않은 것이다
START = "echo v{n} >> /data/log; {then}"
VERSIONS = {1: ("exec sleep infinity", ""), 2: ("exec sleep infinity", ""), 3: ("exit 1", ""), 4: ("exec sleep infinity", "HEALTHCHECK --interval=1s --retries=2 CMD false\n")}


def sh(*args, stdin=None):
    """docker 명령 하나. 실패하면 멈춘다."""
    r = subprocess.run(["/usr/bin/docker", *args], input=stdin, capture_output=True, text=True, timeout=300, check=False)
    if r.returncode:
        raise SystemExit(f"docker {' '.join(args)}: {r.stderr.strip()[-500:]}")
    return r.stdout.strip()


def main():
    if os.geteuid() != 0:
        sys.exit("sudo 로 실행하세요")
    docker = Docker()
    host = Host(docker=docker)
    ctx = Context(docker, {}, host=host)
    names = {(c.get("Names") or ["?"])[0].lstrip("/") for c in docker.containers()}
    if sj.load_meta(host, NAME) or REG in names or any(sj._project_of(c) == NAME for c in docker.containers()) or sb.backups(host, NAME):
        sys.exit(f"{NAME} 이나 {REG} 이 이미 있습니다. 이전 확인이 끝나지 않았으면 지운 뒤 다시 실행하세요")
    log, bad, made = [], [], set()
    p = Progress(lambda s: print("   ", s, flush=True), log.append, who="verify")

    def report(what, ok):
        print("통과" if ok else "실패", what, flush=True)
        if not ok:
            bad.append(what)

    def publish(n):
        """버전 n 을 만들어 저장소에 올린다. 이 서버의 이름표는 쓰던 이미지에 그대로 둔다."""
        then, more = VERSIONS[n]
        had = sj.image_ids(host, [REF])
        sh("build", "-q", "-t", REF, "-", stdin=f"FROM alpine:3\nLABEL dacverify={n}\n{more}CMD [\"sh\", \"-c\", \"{START.format(n=n, then=then)}\"]\n")
        made.add(docker.image(REF)["Id"])
        sh("push", "-q", REF)
        latest = docker.distribution(REF)["Descriptor"]["digest"]
        sj._retag(host, had)
        return latest

    def run(fn, **params):
        try:
            return fn(host, {"name": NAME, **params}, p)
        except JobError as e:
            return {"code": e.code, "detail": e.detail}

    row = lambda: next(c for c in docker.containers() if sj._project_of(c) == NAME and c["Labels"].get("com.docker.compose.service") == "app")   # noqa: E731
    version = lambda: docker.inspect(row()["Id"])["Config"]["Labels"].get("dacverify")   # noqa: E731
    ids = lambda: {s: (cs[0]["Id"], cs[0]["ImageID"]) for s, cs in sj._members(host, NAME).items()}   # noqa: E731
    up = lambda: {cs[0]["State"] for cs in sj._members(host, NAME).values()} == {"running"}   # noqa: E731
    newer = lambda digest: updates.newer(host, docker, row(), REF, {"enabled": True, "images": {REF: {"digest": digest}}}, {})   # noqa: E731

    def data():
        with open(os.path.join(sb._volumes(host, NAME)["data"], "log"), encoding="utf-8") as f:
            return f.read().split()

    try:
        sh("run", "-d", "--name", REG, "--label", "dacverify=1", "-p", f"127.0.0.1:{PORT}:5000", "--tmpfs", "/var/lib/registry", "registry:2")
        for _ in range(60):
            if subprocess.run(["/usr/bin/curl", "-fsS", "-o", "/dev/null", f"http://127.0.0.1:{PORT}/v2/"], capture_output=True, check=False).returncode == 0:
                break
            time.sleep(0.5)
        one = publish(1)
        r = run(sj.compose, text=TEXT, exposure="local", create=True, secrets={}, version=None, backup=False)
        report(f"묶음을 만듦 ({r})", r.get("applied") == "created" and version() == "1")
        report("같은 이미지면 새 버전이 아님", newer(one) is False)

        two, first = publish(2), ids()
        report("저장소에 올라온 새 버전을 알아봄", newer(two) is True)
        sh("pull", "-q", REF)   # 새 이미지를 이미 받아 둔 경우
        new_tag = docker.image(REF)["Id"]
        report("받아 두면 이름표가 새 이미지로 옮겨 감", new_tag != first["app"][1])
        run(sj.restart)
        report("재시작: 컨테이너와 이미지 ID 가 같음", ids() == first and up())
        run(sj.stop), run(sj.start)
        report("중지 뒤 시작: 같음", ids() == first and up())
        r = run(sb.create)
        report(f"직접 백업한 뒤에도 같음 ({r})", "id" in r and ids() == first and up())
        report("받아 둔 새 이미지는 그대로 남음", docker.image(REF)["Id"] == new_tag)
        report("이름표가 옮겨 간 뒤에도 새 버전을 알아봄", newer(two) is True)

        before, r = data(), run(su.update)
        report(f"업데이트 ({r})", r.get("updated") == ["app"] and version() == "2" and up())
        report("데이터가 남아 있고, 바뀌지 않은 서비스는 새로 만들지 않음", data() == [*before, "v2"] and ids()["side"] == first["side"])
        report("업데이트한 뒤에는 새 버전이 아님", newer(two) is False)
        report("다시 누르면 아무것도 하지 않음", run(su.update).get("applied") == "none")

        for n, why in ((3, "켜지자마자 꺼지는 새 버전"), (4, "상태 검사에 실패하는 새 버전")):
            latest, image, before = publish(n), ids()["app"][1], data()
            r = run(su.update)
            report(f"{why}: 되돌림 ({str(r)[:160]})", r.get("code") == "update_undone")
            report("  이전 이미지로 돌아와 켜져 있음", version() == "2" and ids()["app"][1] == image and up())
            # 되돌린 이전 버전이 켜지면서 쓴 v2 한 줄만 늘어난다
            report(f"  새 버전이 쓴 데이터는 남지 않음 ({data()})", data() == [*before, "v2"])
            report("  새 버전 표시는 남아 있음", newer(latest) is True)
        h = sj.stack_history(ctx, {"name": NAME})["data"]
        report("변경 이력", [(x["kind"], x["result"], x["by"]) for x in h] == [("update", "update_undone", "verify")] * 2 + [("update", "updated", "verify")])
    finally:
        print("정리하는 중…", flush=True)
        if sj.load_meta(host, NAME):
            sj.remove(host, {"name": NAME, "confirm": NAME, "with_data": True}, p)
        shutil.rmtree(sb._dir(host, NAME), ignore_errors=True)
        for c in docker.containers():
            if (c.get("Names") or ["?"])[0] == "/" + REG and (c.get("Labels") or {}).get("dacverify") == "1":
                sh("rm", "-f", "-v", c["Id"])
        for i in [REF, *made]:
            try:
                docker.image_delete(i)
            except DockerError as e:
                if e.status != 404:
                    print(f"지우지 못한 이미지: {i[:30]} ({e.message[:100]})")
    left = [c for c in docker.containers() if sj._project_of(c) == NAME] + [v for v in docker.volumes() if v["Name"].startswith(NAME)] + [i for i in docker.images() if REF in (i.get("RepoTags") or [])]
    report("남은 것 없음", not left and not os.path.exists(os.path.join(sj.STACKS, NAME)) and not sb.backups(host, NAME))
    if bad:
        print("\n--- 마지막 기록 ---", *log[-60:], sep="\n")
    print("\n" + ("모두 통과" if not bad else f"실패 {len(bad)}개: " + ", ".join(bad)))
    sys.exit(bool(bad))


if __name__ == "__main__":
    main()
