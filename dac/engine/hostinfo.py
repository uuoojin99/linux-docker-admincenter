"""이 서버의 도커 설치 상태를 읽는다. 바꾸는 일은 engine_jobs.py 가 한다. 표준 라이브러리만 사용.

Host 는 명령 실행과 파일 위치를 한곳에 모은 것이다 (시험은 가짜 Host 를 쓴다).
"""
import hashlib
import json
import os
import pwd
import re
import shutil
import subprocess
import threading
import urllib.request

from .dockerapi import Docker

PACKAGES = ("docker-ce", "docker-ce-cli", "containerd.io", "docker-buildx-plugin", "docker-compose-plugin")
# 도커 공식 문서가 먼저 지우라고 하는 패키지
CONFLICTS = ("docker.io", "docker-doc", "docker-compose", "docker-compose-v2", "podman-docker", "containerd", "runc")
CODENAMES = ("jammy", "noble")
MIN_MAJOR = 25              # API 1.44 를 처음 지원한 버전
MIN_FREE = 3 * 2 ** 30
KEY_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "docker.asc")
VERSION_RE = re.compile(r"[0-9]+:([0-9]+)\.([0-9]+)\.([0-9]+)-[0-9A-Za-z.~+]{1,60}")
SIZE_RE = re.compile(r"[1-9][0-9]{0,3}[kmg]")
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "HOME": "/root",
       "DEBIAN_FRONTEND": "noninteractive", "NEEDRESTART_SUSPEND": "1"}


class _HttpsOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            raise ValueError("redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Host:
    wait_seconds = 60   # 도커가 다시 응답하기를 기다리는 시간

    def __init__(self, root="/", docker=None):
        self.root = root
        self.docker = docker or Docker()

    def path(self, p):
        return os.path.join(self.root, p.lstrip("/"))

    def has_dockerd(self):
        """소켓 파일은 도커를 지워도 남고, 설치돼 있어도 없을 수 있어서 프로그램이 있는지로 판단한다."""
        return os.path.exists(self.path("/usr/bin/dockerd"))

    def free_bytes(self):
        return shutil.disk_usage(self.path("/var/lib")).free

    def output(self, cmd, *, env, user=None, cwd="/", timeout=60):
        """(종료 코드, 표준 출력, 표준 오류). root 로 실행 중이면 user 계정으로 낮춰 실행한다."""
        drop = {}
        if os.geteuid() == 0:
            if not user:
                raise ValueError("user")
            pw = pwd.getpwnam(user)
            drop = {"user": pw.pw_uid, "group": pw.pw_gid, "extra_groups": []}
        r = subprocess.run(cmd, shell=False, env=dict(env), cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           errors="replace", timeout=timeout, check=False, **drop)
        return r.returncode, r.stdout, r.stderr

    def fetch(self, url, path, sha256, limit):
        """코드에 적힌 주소의 파일을 받는다. 체크섬이 다르면 지우고 ValueError."""
        h, size = hashlib.sha256(), 0
        opener = urllib.request.build_opener(_HttpsOnly)
        with opener.open(url, timeout=60) as r, open(path, "wb") as f:
            while True:
                part = r.read(2 ** 20)
                if not part:
                    break
                size += len(part)
                if size > limit:
                    break
                h.update(part)
                f.write(part)
        if size > limit or h.hexdigest() != sha256:
            os.unlink(path)
            raise ValueError("checksum")

    def run(self, cmd, log=None, timeout=60, env=None):
        """(종료 코드, 출력). log 를 주면 한 줄씩 바로 넘긴다."""
        p = subprocess.Popen(cmd, shell=False, env={**ENV, **(env or {})}, cwd="/", stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
        timer = threading.Timer(timeout, p.kill)
        timer.start()
        out = []
        try:
            for line in p.stdout:
                out.append(line)
                if log:
                    log(line.rstrip("\n"))
        finally:
            p.stdout.close()
            rc = p.wait()
            timer.cancel()
        return rc, "".join(out)


def os_release(host):
    out = {}
    try:
        with open(host.path("/etc/os-release"), encoding="utf-8") as f:
            for line in f:
                k, _, v = line.strip().partition("=")
                out[k] = v.strip('"')
    except OSError:
        pass
    return out


def supported(host):
    r = os_release(host)
    return r.get("ID") == "ubuntu" and r.get("VERSION_CODENAME") in CODENAMES


def installed(host, names):
    """{패키지: (버전, 고정 여부)}"""
    _rc, out = host.run(["/usr/bin/dpkg-query", "-W", "-f", "${Package}\\t${db:Status-Abbrev}\\t${Version}\\n", *names])
    found = {}
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[0] in names and parts[1][1:2] == "i":
            found[parts[0]] = (parts[2].strip(), parts[1][:1] == "h")
    return found


def version_key(v):
    m = VERSION_RE.fullmatch(v or "")
    return tuple(map(int, m.groups())) if m else None


def versions(host):
    """설치할 수 있는 버전, 새것부터. 저장소를 아직 추가하지 않았으면 빈 목록."""
    _rc, out = host.run(["/usr/bin/apt-cache", "-o", "Dir::Cache::pkgcache=", "-o", "Dir::Cache::srcpkgcache=", "madison", "docker-ce"])
    found = set()
    for line in out.splitlines():
        parts = [x.strip() for x in line.split("|")]
        if len(parts) == 3 and parts[2].startswith("https://download.docker.com/linux/ubuntu "):
            k = version_key(parts[1])
            if k and k[0] >= MIN_MAJOR:
                found.add(parts[1])
    return sorted(found, key=version_key, reverse=True)


CONFIG_PATH = "/etc/docker/daemon.json"
MANAGED_KEYS = ("live-restore", "log-driver", "log-opts")


def load_daemon(host):
    """(파일 원문 또는 None, 설정). 읽을 수 없는 모양이면 ValueError."""
    try:
        with open(host.path(CONFIG_PATH), encoding="utf-8") as f:
            raw = f.read()
    except FileNotFoundError:
        return None, {}
    cfg = json.loads(raw) if raw.strip() else {}
    if not isinstance(cfg, dict) or not isinstance(cfg.get("log-opts", {}), dict):
        raise ValueError("shape")
    return raw, cfg


def read_config(host):
    """화면에 보일 설정. 다른 항목은 이름만 알려 준다 (값에 비밀이 있을 수 있음). 읽을 수 없으면 None."""
    try:
        _raw, cfg = load_daemon(host)
    except (OSError, ValueError):
        return None
    opts = cfg.get("log-opts", {})
    size, count = str(opts.get("max-size", "")), str(opts.get("max-file", ""))
    return {"live_restore": cfg.get("live-restore") is True,
            "log_max_size": size if SIZE_RE.fullmatch(size) else None,
            "log_max_file": int(count) if count.isdigit() else None,
            "other_keys": sorted(k for k in cfg if k not in MANAGED_KEYS)}


def check(host):
    pk = installed(host, PACKAGES)
    cur = pk.get("docker-ce")
    return {"supported": supported(host), "current": cur[0] if cur else None, "held": bool(cur and cur[1]),
            "conflicts": sorted(installed(host, CONFLICTS)), "versions": versions(host),
            "free_bytes": host.free_bytes(), "min_free": MIN_FREE, "config": read_config(host)}
