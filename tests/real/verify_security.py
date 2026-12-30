"""실제 도커에서 보안 점검을 확인한다. 자동 시험에는 들어가지 않는다. DAC 를 설치한 서버에서 실행한다.

    sudo python3 tests/real/verify_security.py           설정 점검 (몇 초)
    sudo python3 tests/real/verify_security.py --scan    + 이미지 취약점 검사 (처음에는 자료 4GB 를 받느라 몇 분)

취약한 컨테이너는 만들기만 하고 켜지 않는다. 이름은 dacverify- 로 시작하고 끝나면 지운다.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from dac.engine import catalog, engine_jobs, security, vulnscan  # noqa: E402
from dac.engine.actions import Context  # noqa: E402
from dac.engine.dockerapi import Docker, DockerError  # noqa: E402
from dac.engine.hostinfo import Host  # noqa: E402
from dac.engine.jobs import JobError  # noqa: E402

WEAK = {
    "privileged": ({"Privileged": True}, "privileged"),
    "socket": ({"Binds": ["/var/run/docker.sock:/x"]}, "docker_socket"),
    "hostpid": ({"PidMode": "host"}, "host_pid"),
    "hostnet": ({"NetworkMode": "host"}, "host_network"),
    "hostipc": ({"IpcMode": "host"}, "host_ipc"),
    "device": ({"Devices": [{"PathOnHost": "/dev/null", "PathInContainer": "/dev/x", "CgroupPermissions": "r"}]}, "devices"),
    "cap": ({"CapAdd": ["SYS_ADMIN"]}, "capability"),
    "seccomp": ({"SecurityOpt": ["seccomp=unconfined"]}, "security_opt"),
    "apparmor": ({"SecurityOpt": ["apparmor=unconfined"]}, "security_opt"),
    "etc": ({"Binds": ["/etc:/x:ro"]}, "sensitive_bind"),
    "root": ({"Binds": ["/:/x:ro"]}, "sensitive_bind"),
    "db": ({"PortBindings": {"5432/tcp": [{"HostIp": "0.0.0.0", "HostPort": "15999"}]}}, "db_open"),
}
SAFE = {"Memory": 64 * 2 ** 20, "SecurityOpt": ["no-new-privileges:true"], "CapDrop": ["ALL"]}


def main():
    if os.geteuid() != 0:
        sys.exit("sudo 로 실행하세요")
    docker = Docker()
    host = Host(docker=docker)
    ctx = Context(docker, {}, host=host)
    image = next(ln.split("image:")[1].strip() for t, body in catalog.files("db-redis") if t == "compose.yaml" for ln in body.splitlines() if "image:" in ln)
    progress = engine_jobs.Progress(lambda s: print(f"  단계: {s}", flush=True), lambda ln: print(f"    {ln[:160]}", flush=True))
    made, bad = [], []

    def report(what, ok):
        print("통과" if ok else "실패", what, flush=True)
        if not ok:
            bad.append(what)
    try:
        try:
            docker.image(image)
        except DockerError:
            repo, _, digest = image.partition("@")
            for _ in docker.pull(f"{repo.rsplit(':', 1)[0]}@{digest}", ""):
                pass
        for name, hc in [*((n, h) for n, (h, _c) in WEAK.items()), ("safe", SAFE)]:
            made.append(docker.container_create(f"dacverify-weak-{name}", {"Image": image, "User": "999", "HostConfig": hc, "ExposedPorts": {"5432/tcp": {}}})["Id"])
        d = security.scan(ctx, {})["data"]
        found = {c["name"]: {f["code"] for f in c["findings"] if f["level"] == "high"} for c in d["containers"]}
        for name, (_h, code) in WEAK.items():
            report(f"취약한 컨테이너를 찾음: {name} ({code})", code in found.get(f"dacverify-weak-{name}", ()))
        report("안전한 컨테이너는 위험이 없음", found.get("dacverify-weak-safe") == set())
        if "--scan" in sys.argv[1:]:
            iid = next(c["ImageID"] for c in docker.containers() if c["Id"] == made[-1])
            t0 = time.time()
            try:
                vulnscan.scan(host, {"image": iid}, progress)
                r = vulnscan.result(ctx, {"image": iid})["data"]
                report(f"취약점 검사가 끝남 ({time.time() - t0:.0f}초, {r['counts']})", True)
            except JobError as e:
                report(f"취약점 검사: {e.code} {e.detail or ''}", False)
            report("검사한 이미지 파일을 지움", not os.path.exists(vulnscan.HOME + "/work/image.tar"))
    finally:
        for i in made:
            docker.container_delete(i)
    left = [c["Names"][0] for c in docker.containers() if c["Names"][0].startswith("/dacverify-weak-")]
    print("남은 것:", ", ".join(left) or "없음")
    print("결과:", "모두 통과" if not bad else f"실패 {len(bad)}건")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
