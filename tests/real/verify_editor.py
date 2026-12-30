"""실제 도커에서 편집기의 적용과 되돌리기를 확인한다. 자동 시험에는 들어가지 않는다. DAC 를 설치한 서버에서 실행한다.

    sudo python3 tests/real/verify_editor.py    (이미지를 내려받은 뒤 1~2분)

묶음 dacverify-edit 하나에 설정이 서로 다른 컨테이너 10개를 만들고, 끝나면 볼륨까지 지운다. 이미지는 남긴다.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from dac.engine import stack_jobs as sj  # noqa: E402
from dac.engine.actions import Context  # noqa: E402
from dac.engine.dockerapi import Docker  # noqa: E402
from dac.engine.engine_jobs import Progress  # noqa: E402
from dac.engine.hostinfo import Host  # noqa: E402
from dac.engine.jobs import JobError  # noqa: E402

NAME, PW = "dacverify-edit", "Verify-pa$$w0rd"
A = "image: alpine:3\n    command: [sleep, infinity]\n    init: true\n    "
TEXT = f"""# DAC 확인용
services:
  web: {{image: 'nginx:alpine', ports: ['127.0.0.1:18931:80'], mem_limit: 64m, restart: unless-stopped, networks: [front, back]}}
  cache:
    image: redis:8-alpine
    command: [redis-server, --save, '']
    healthcheck: {{test: [CMD, redis-cli, ping], interval: 2s}}
  db:
    image: postgres:17-alpine
    environment:
      POSTGRES_PASSWORD: '{PW}'
      TZ: Asia/Seoul
    volumes: ['data:/var/lib/postgresql/data']
    networks: [back]
    shm_size: 128m
  user:
    {A}user: '1000:1000'
    working_dir: /tmp
  readonly:
    {A}read_only: true
    tmpfs: [/run]
  caps:
    {A}cap_drop: [ALL]
    cap_add: [CHOWN]
    security_opt: ['no-new-privileges:true']
  limits:
    {A}cpus: 0.25
    mem_limit: 32m
    pids_limit: 50
    ulimits: {{nofile: {{soft: 1000, hard: 2000}}}}
  hosts:
    {A}extra_hosts: ['db.example:10.0.0.2']
    dns: [1.1.1.1]
    hostname: inner
  labels:
    {A}labels: {{team: a, 'x.y': 'true'}}
    logging: {{driver: json-file, options: {{max-size: 1m}}}}
    restart: on-failure:3
  sysctl:
    {A}sysctls: {{net.core.somaxconn: 1024}}
    stop_grace_period: 3s
networks: {{front: {{}}, back: {{internal: true}}}}
volumes: {{data: {{}}}}
"""


def main():
    if os.geteuid() != 0:
        sys.exit("sudo 로 실행하세요")
    docker = Docker()
    host = Host(docker=docker)
    ctx = Context(docker, {}, host=host)
    if sj.load_meta(host, NAME) or any(sj._project_of(c) == NAME for c in docker.containers()):
        sys.exit(f"{NAME} 이 이미 있습니다. 이전 확인이 끝나지 않았으면 DAC 화면에서 지운 뒤 다시 실행하세요")
    log, bad = [], []
    p = Progress(lambda s: print("   ", s, flush=True), log.append)

    def report(what, ok):
        print("통과" if ok else "실패", what, flush=True)
        if not ok:
            bad.append(what)

    def save(text, create=False, **kw):
        try:
            return sj.compose(host, {"name": NAME, "text": text, "exposure": "local", "create": create, "secrets": {}, "version": None, "backup": False, **kw}, p)["applied"]
        except JobError as e:
            return f"{e.code}: {e.detail}"

    def source():
        return sj.stack_source(ctx, {"name": NAME})["data"]

    def look():
        out = {}
        for svc, cs in sj._members(host, NAME).items():
            i = docker.inspect(cs[0]["Id"])
            cfg = {k: v for k, v in i["Config"].items() if k not in ("Hostname", "Labels")}
            labels = {k: v for k, v in (i["Config"]["Labels"] or {}).items() if not k.startswith("com.docker.compose")}
            hc = {k: v for k, v in i["HostConfig"].items() if k != "ConsoleSize"}
            hc["Binds"] = sorted(hc.get("Binds") or [])
            out[svc] = (cfg, labels, hc, sorted((m["Type"], m.get("Name"), m["Destination"], m["RW"]) for m in i["Mounts"]), sorted(i["NetworkSettings"]["Networks"]))
        return out

    ids = lambda: {s: cs[0]["Id"] for s, cs in sj._members(host, NAME).items()}   # noqa: E731
    states = lambda: {cs[0]["State"] for cs in sj._members(host, NAME).values()}   # noqa: E731
    try:
        r = save(TEXT, create=True)
        report(f"컨테이너 10개를 만듦 ({r})", r == "created" and len(ids()) == 10)
        before, first, text = look(), ids(), source()["text"]
        report("비밀값이 글에 없음", PW not in text and PW.replace("$$", "$") not in text and "***" in text)
        report("바꾸지 않고 저장하면 아무것도 다시 시작하지 않음", save(text) == "none" and ids() == first)
        # 모두 다시 만들게 한 뒤 이전 설정으로 돌아와 비교한다
        mark = text.replace("networks: {front: {}, back: {internal: true}}", "networks: {front: {}, back: {internal: true, labels: {x: '1'}}}")
        report("모두 다시 만듦", save(mark) == "recreated" and not set(ids().values()) & set(first.values()))
        report("이전 설정으로 돌아감", save(text, version=source()["versions"][0]["id"]) == "recreated")
        after = look()
        for svc in before:
            report(f"다시 만들어도 설정이 같음: {svc}", before[svc] == after.get(svc))
        now = ids()
        report("메모리·CPU 는 다시 시작 없이", save(text.replace("cpus: 0.25", "cpus: 0.5").replace("mem_limit: 32m", "mem_limit: 48m")) == "live" and ids() == now)
        hc = docker.inspect(now["limits"])["HostConfig"]
        report("실제로 바뀜", (hc["Memory"], hc["NanoCpus"]) == (48 << 20, 5 * 10 ** 8))
        text = source()["text"]
        r = save(text.replace("user: '1000:1000'", "user: '1001:1000'"))
        report("바뀐 하나만 다시 만듦", r == "recreated" and {k for k, v in ids().items() if v != now[k]} == {"user"})
        text, cfg = source()["text"], sj.load_cfg(host, NAME)
        for why, a, b, code in (("켜지자마자 꺼짐", "nginx:alpine', ports", "nginx:alpine', command: ['false'], ports", "update_undone"), ("없는 이미지", "nginx:alpine", "nginx:no-such-tag-dac", "pull_failed"),
                                ("상태 검사 실패", "redis-cli, ping", "redis-cli, nope, nope", "update_undone")):
            r = save(text.replace(a, b))
            report(f"{why}: 이전 것이 다시 뜸 ({r.splitlines()[0][:80]})", r.startswith(code) and states() == {"running"} and sj.load_cfg(host, NAME) == cfg and source()["text"] == text)
        now = ids()
        for s in ("privileged: true", "network_mode: host", "pid: host", "volumes: ['/var/run/docker.sock:/s:ro']", "devices: ['/dev/null:/dev/x']", "cap_add: [SYS_ADMIN]", "security_opt: ['seccomp=unconfined']"):
            r = save(text.replace("    user: '1001:1000'\n", f"    user: '1001:1000'\n    {s}\n"))
            report(f"거부: {s}", r.startswith("policy_denied") and ids() == now)
    finally:
        print("정리하는 중…", flush=True)
        if sj.load_meta(host, NAME):
            sj.remove(host, {"name": NAME, "confirm": NAME, "with_data": True}, p)
    left = [c for c in docker.containers() if sj._project_of(c) == NAME] + [v for v in docker.volumes() if v["Name"].startswith(NAME)]
    report("남은 것 없음", not left and not os.path.exists(os.path.join(sj.STACKS, NAME)))
    if bad:
        print("\n--- 마지막 기록 ---", *log[-60:], sep="\n")
    print("\n" + ("모두 통과" if not bad else f"실패 {len(bad)}개: " + ", ".join(bad)))
    sys.exit(bool(bad))


if __name__ == "__main__":
    main()
