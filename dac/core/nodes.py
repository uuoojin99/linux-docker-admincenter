"""중앙 서버가 아는 노드 목록과 SSH 키.

DAC_HOME/nodes.json           [{"name", "host", "port", "fingerprint", "added"}]
DAC_HOME/ssh/id_ed25519       중앙의 개인 키. dac 계정만 읽고, 화면·로그·오류에 넣지 않는다
DAC_HOME/ssh/known/<이름>      등록할 때 사람이 확인한 호스트 키. 달라지면 연결하지 않는다 (자동으로 바꾸지 않는다)
"""
from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import json
import os
import re
import subprocess
import threading
from datetime import datetime

from .config import dac_home, write_private
from .ssh_target import ENV, HOST_RE, NAME_RE, NodeError, SSHTarget
from .target import BrokerError

KEYGEN, KEYSCAN = "/usr/bin/ssh-keygen", "/usr/bin/ssh-keyscan"
USER = "dac-node"
KEY_RE = re.compile(r"ssh-ed25519 ([A-Za-z0-9+/]{68})")
FP_RE = re.compile(r"SHA256:[A-Za-z0-9+/]{43}")
MAX_NODES = 20
_lock = threading.RLock()
_targets: dict[str, SSHTarget] = {}


def _dir(*parts):
    base = dac_home() / "ssh"
    for d in (base, base / "known", base / "ctl"):
        d.mkdir(mode=0o700, exist_ok=True)
    return base.joinpath(*parts)


def load() -> list[dict]:
    try:
        return json.loads((dac_home() / "nodes.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []


def names() -> list[str]:
    return [n["name"] for n in load()]


def _target(name, host, port, known=None) -> SSHTarget:
    return SSHTarget(name, host, port=port, user=USER, key=str(_dir("id_ed25519")), known_hosts=str(known or _dir("known", name)),
                     control_dir=str(_dir("ctl")), alias=f"dac-{name}")


def get(name: str) -> SSHTarget | None:
    n = next((n for n in load() if n["name"] == name), None)
    if n is None:
        return None
    with _lock:
        t = _targets.get(name)
        if t is None or (t.host, t.port) != (n["host"], n["port"]):
            t = _targets[name] = _target(name, n["host"], n["port"])
        return t


def _run(cmd, **kw):
    """ssh-keygen 이 없는 서버에서는 무엇을 설치할지 알려 준다."""
    try:
        return subprocess.run(cmd, env=ENV, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
    except FileNotFoundError:
        raise NodeError("ssh_missing", cmd[0]) from None


def public_key() -> str:
    """노드에 등록할 공개 키. 없으면 만든다."""
    path = _dir("id_ed25519")
    with _lock:
        if not path.exists():
            _run([KEYGEN, "-q", "-t", "ed25519", "-N", "", "-C", "dac", "-f", str(path)], check=True, stdout=subprocess.DEVNULL, timeout=20)
        return " ".join((path.with_name("id_ed25519.pub")).read_text(encoding="ascii").split()[:2])


def fingerprint(blob: str) -> str:
    return "SHA256:" + base64.b64encode(hashlib.sha256(base64.b64decode(blob)).digest()).decode().rstrip("=")


def _check(host, port, name="any"):
    if not (isinstance(name, str) and NAME_RE.fullmatch(name) and name != "local"):
        raise BrokerError("invalid_param", "name")
    if not (isinstance(host, str) and HOST_RE.fullmatch(host)):
        raise BrokerError("invalid_param", "host")
    if type(port) is not int or not 1 <= port <= 65535:
        raise BrokerError("invalid_param", "port")


def _scan(host, port) -> str:
    """노드가 지금 내놓는 호스트 키 (ssh-ed25519). 믿어도 되는지는 사람이 지문을 비교해 정한다."""
    try:
        out = _run([KEYSCAN, "-T", "5", "-t", "ed25519", "-p", str(port), "--", host], stdout=subprocess.PIPE, timeout=15).stdout.decode("ascii", "replace")
    except subprocess.TimeoutExpired:
        out = ""
    for line in out.splitlines():
        m = KEY_RE.fullmatch(line.partition(" ")[2].strip())
        with contextlib.suppress(binascii.Error):
            if m and base64.b64decode(m[1], validate=True):
                return m[1]
    raise NodeError("node_unreachable", f"{host}:{port}")


def scan(host, port) -> str:
    _check(host, port)
    return fingerprint(_scan(host, port))


def add(name, host, port, confirmed) -> dict:
    """confirmed: 사람이 노드의 화면과 비교한 지문. 그사이 다른 키가 나오면 등록하지 않는다."""
    _check(host, port, name)
    if not (isinstance(confirmed, str) and FP_RE.fullmatch(confirmed)):
        raise BrokerError("invalid_param", "fingerprint")
    with _lock:
        if len(load()) >= MAX_NODES:
            raise BrokerError("invalid_param", "nodes")
        if any(n["name"] == name or (n["host"], n["port"]) == (host, port) for n in load()):
            raise BrokerError("node_exists", name)
    public_key()
    blob = _scan(host, port)
    if fingerprint(blob) != confirmed:
        raise NodeError("node_host_key", fingerprint(blob))
    trial = _dir("known", f".{name}.new")
    write_private(trial, f"dac-{name} ssh-ed25519 {blob}\n")
    t = _target(name, host, port, trial)
    try:
        info = t.info()          # 키가 등록됐고 중개 서비스가 답하는지 본 뒤에만 저장한다
        with _lock:
            if name in names():
                raise BrokerError("node_exists", name)
            os.replace(trial, _dir("known", name))
            row = {"name": name, "host": host, "port": port, "fingerprint": confirmed, "added": datetime.now().astimezone().isoformat(timespec="seconds")}
            write_private(dac_home() / "nodes.json", json.dumps([*load(), row], ensure_ascii=False, indent=1))
            _targets.pop(name, None)
    finally:
        t.disconnect()
        trial.unlink(missing_ok=True)
    return {"name": name, **info}


def remove(name) -> None:
    with _lock:
        t, rows = get(name), load()
        if t is None:
            raise BrokerError("server_not_found")
        write_private(dac_home() / "nodes.json", json.dumps([n for n in rows if n["name"] != name], ensure_ascii=False, indent=1))
        _targets.pop(name, None)
        _dir("known", name).unlink(missing_ok=True)
    t.disconnect()
