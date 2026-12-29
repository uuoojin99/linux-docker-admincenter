"""시험용 가짜 서버: 명령을 실행하지 않고 기록만 하며, 파일은 임시 폴더 안에만 쓴다."""
import json
import os

from dac.engine import hostinfo
from dac.engine.dockerapi import Docker

V1, V2, V3 = (f"5:{v}-1~ubuntu.22.04~jammy" for v in ("28.5.1", "29.9.3", "29.10.2"))


class FakeDockerApi:
    def __init__(self, host):
        self.host = host

    def negotiate(self):
        self.host.check_up()
        return {"engine": "29"}

    def info(self):
        self.host.check_up()
        return {"LiveRestoreEnabled": self.host.daemon().get("live-restore", False)}

    def containers(self, all=True):
        self.host.check_up()
        return [{"Id": i, "Names": ["/" + i], "State": s} for i, s in self.host.containers.items()]

    def inspect(self, ref):
        return {"HostConfig": {"RestartPolicy": {"Name": self.host.policies.get(ref, "no")}}}

    def start(self, ref):
        if ref in self.host.unstartable:
            from dac.engine.dockerapi import DockerError
            raise DockerError(500, "boom")
        self.host.containers[ref] = "running"


class FakeHost(hostinfo.Host):
    def __init__(self, root, *, installed=None, conflicts=(), codename="jammy", os_id="ubuntu"):
        super().__init__(root)
        self.calls = []
        self.pkgs = dict(installed or {})
        self.pkgs.update({c: "1.0" for c in conflicts})
        self.held = set()
        self.fail = {}          # 명령에 들어 있는 단어 → 종료 코드
        self.containers = {}
        self.policies = {}
        self.unstartable = set()
        self.bad_when = lambda cfg: False   # 이 설정이면 도커가 뜨지 않는다
        self.up = "docker-ce" in self.pkgs
        self.docker = FakeDockerApi(self)
        self.wait_seconds = 0
        self.free = 50 * 2 ** 30
        os.makedirs(self.path("/etc/apt/sources.list.d"))
        with open(self.path("/etc/os-release"), "w") as f:
            f.write(f'ID={os_id}\nVERSION_CODENAME={codename}\n')

    def daemon(self):
        try:
            with open(self.path("/etc/docker/daemon.json")) as f:
                return json.load(f)
        except FileNotFoundError:
            return {}

    def check_up(self):
        if not self.up:
            from dac.engine.dockerapi import DockerUnavailable
            raise DockerUnavailable(FileNotFoundError("x"))

    def has_dockerd(self):
        return "docker-ce" in self.pkgs

    def free_bytes(self):
        return self.free

    def _restart(self):
        self.up = not self.bad_when(self.daemon())
        if self.up and not self.daemon().get("live-restore"):
            for c in self.containers:
                self.containers[c] = "running" if self.policies.get(c, "no") != "no" else "exited"
        return 0 if self.up else 1

    def run(self, cmd, log=None, timeout=60, env=None):
        self.calls.append(list(cmd))
        text = " ".join(cmd)
        for word, rc in self.fail.items():
            if word in text:
                return rc, "failed: " + word
        if cmd[0].endswith("dpkg-query"):
            return 0, "".join(f"{p}\t{'hi' if p in self.held else 'ii'} \t{v}\n" for p, v in self.pkgs.items() if p in cmd)
        if "madison" in cmd:
            return 0, "".join(f" docker-ce | {v} | https://download.docker.com/linux/ubuntu jammy/stable amd64 Packages\n"
                              for v in (V3, V2, V1, "5:24.0.9-1~ubuntu.22.04~jammy", "$(evil)"))
        if cmd[0].endswith("apt-get") and "install" in cmd:
            for a in cmd[cmd.index("install") + 1:]:
                name, _, ver = a.partition("=")
                self.pkgs[name] = ver or "1"
            self._restart()
        elif cmd[0].endswith("apt-get") and "remove" in cmd:
            for a in cmd[cmd.index("remove") + 1:]:
                self.pkgs.pop(a, None)
            self.up = "docker-ce" in self.pkgs
        elif cmd[0].endswith("apt-mark"):
            (self.held.update if cmd[1] == "hold" else self.held.difference_update)(cmd[2:])
        elif cmd[0].endswith("dockerd"):
            with open(cmd[-1]) as f:
                return (1, "unknown option") if "bad" in f.read() else (0, "configuration OK")
        elif cmd[0].endswith("systemctl") and cmd[1] in ("restart", "start", "enable"):
            return self._restart(), ""
        return 0, ""


def fake_host(tmp, sock):
    """웹 시험용: 실제 서버의 파일을 보지 않는다."""
    h = FakeHost(os.path.join(tmp, "root"), installed={"docker-ce": V2})
    h.docker = Docker(sock)
    return h
