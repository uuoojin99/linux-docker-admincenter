"""SSH 로 노드의 중개 서비스를 부른다 (중앙 쪽). ssh 설정은 LAC lac/core/target.py 의 것을 따른다.

ssh 의 표준입출력을 소켓 한 쌍에 이어서, 웹이 쓰는 broker_client.StreamCall 을 고치지 않고 쓴다.
- 짧은 요청: 연결 하나를 여럿이 나눠 쓴다 (ControlMaster). 노드마다 동시에 SLOTS 개
- 새 연결은 한꺼번에 OPENING 개까지만 연다. sshd 는 로그인 전인 접속이 10개를 넘으면 일부를 버린다(MaxStartups)
- 실시간: 연결을 따로 연다. sshd 는 연결 하나에 10개까지만 받아서(MaxSessions) 섞으면 짧은 요청이 막힌다
"""
import contextlib
import json
import os
import re
import socket
import subprocess
import tempfile
import threading
import time

from dac import VERSION

from . import broker_client
from .target import BrokerError

SSH = "/usr/bin/ssh"
NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
HOST_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}|[0-9a-fA-F:]{2,39}")
USER_RE = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"}


class NodeError(BrokerError):
    """code: node_unreachable, node_auth(키가 등록되지 않음), node_host_key(호스트 키가 다르거나 모름), node_busy, node_bad_response"""


def why(err):
    low = err.lower()
    if "host key" in low or "remote host identification" in low:
        return "node_host_key"
    if "permission denied" in low or "too many authentication failures" in low:
        return "node_auth"
    return "node_unreachable"


class Channel:
    """ssh 하나. sock 은 노드의 중개 서비스와 이어진 소켓처럼 쓴다. beat 초마다 살아 있다는 신호(빈 줄)를 보낸다."""

    def __init__(self, args, beat):
        self.sock, far = socket.socketpair()
        self.err = tempfile.TemporaryFile()
        try:
            self.proc = subprocess.Popen(args, stdin=far, stdout=far, stderr=self.err, env=ENV, close_fds=True, start_new_session=True)
        except OSError as e:
            self.sock.close()
            self.err.close()
            raise NodeError("ssh_missing" if isinstance(e, FileNotFoundError) else "node_unreachable", type(e).__name__) from None
        finally:
            far.close()
        self.sending = threading.Lock()
        self.stop = threading.Event()
        threading.Thread(target=self._beat, args=(beat,), daemon=True).start()

    def _beat(self, beat):
        while not self.stop.wait(beat):
            try:
                with self.sending:
                    self.sock.send(b"\n", socket.MSG_DONTWAIT)
            except BlockingIOError:
                pass
            except OSError:
                return

    def send(self, data):
        with self.sending:
            self.sock.sendall(data)

    def reason(self):
        """ssh 가 연결하지 못했으면 이유. 아니면 None."""
        try:
            if self.proc.wait(5) != 255:
                return None
        except subprocess.TimeoutExpired:
            return None
        self.err.seek(0)
        text = self.err.read(4000).decode("utf-8", "replace").strip()
        return NodeError(why(text), text[-300:])

    def close(self):
        if self.stop.is_set():
            return
        self.stop.set()
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()
        try:
            self.proc.wait(2)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.err.close()


class NodeStream(broker_client.StreamCall):
    """sse.stream 이 쓰는 StreamCall 과 같다. 연결 방법만 다르다."""

    def __init__(self, channel, idle):
        self.channel, self.sock = channel, channel.sock
        self.buf, self.closed = b"", False

    def events(self):
        last = None
        for ev in super().events():
            last = ev
            yield ev
        if not self.closed and not (last and (last.get("event") in ("end", "error") or last.get("ok") is False)):
            e = self.channel.reason()       # 끝났다는 말 없이 끊김
            yield {"event": "error", "ok": False, "code": e.code if e else "node_unreachable", "detail": None}

    def close(self):
        self.closed = True
        self.channel.close()


class SSHTarget:
    SLOTS = 6
    SLOT_WAIT = 3
    OPENING = 3
    INFO_SECONDS = 60

    def __init__(self, name, host, *, key, known_hosts, control_dir, user="dac-node", port=22, connect_timeout=5, beat=15, alias=None):
        if not (isinstance(name, str) and NAME_RE.fullmatch(name)) or name == "local":
            raise ValueError("name")
        if not (isinstance(host, str) and HOST_RE.fullmatch(host)):
            raise ValueError("host")
        if not (isinstance(user, str) and USER_RE.fullmatch(user)) or user == "root":
            raise ValueError("user")
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("port")
        self.name, self.host, self.user, self.port = name, host, user, port
        self.key, self.known_hosts, self.control_dir = key, known_hosts, control_dir
        self.connect_timeout, self.beat = connect_timeout, beat
        self.alias = alias     # 호스트 키를 찾을 이름. 주소가 바뀌어도 같은 키인지 본다
        self.info_at, self.info_was = 0, None
        self.down = None       # 마지막 연결 실패. 다시 연결해 보는 요청은 한 번에 하나만 둔다
        self.probe = threading.Lock()
        self.slots = threading.BoundedSemaphore(self.SLOTS)
        self.opening = threading.BoundedSemaphore(self.OPENING)

    def ssh_args(self, shared):
        opts = ["BatchMode=yes", "StrictHostKeyChecking=yes", "UpdateHostKeys=no", f"UserKnownHostsFile={self.known_hosts}", "GlobalKnownHostsFile=/dev/null",
                "IdentitiesOnly=yes", "IdentityAgent=none", "PreferredAuthentications=publickey", f"ConnectTimeout={self.connect_timeout}",
                "ServerAliveInterval=15", "ServerAliveCountMax=2", "LogLevel=ERROR", "ForwardAgent=no", "ForwardX11=no",
                "ClearAllForwardings=yes", "PermitLocalCommand=no", "RequestTTY=no", *([f"HostKeyAlias={self.alias}"] if self.alias else [])]
        opts += ["ControlMaster=auto", f"ControlPath={self.control_dir}/%C", "ControlPersist=60"] if shared else ["ControlMaster=no", "ControlPath=none"]
        # -F /dev/null: 계정이나 서버의 ssh 설정이 끼어들지 않게
        return [SSH, "-F", "/dev/null", "-T", *(x for o in opts for x in ("-o", o)), "-i", self.key, "-p", str(self.port), "-l", self.user, "--", self.host, "dac-relay"]

    def call(self, action, params=None, *, actor=None, timeout=90):
        """LocalTarget.call 과 같다. 꺼진 노드에 여러 요청이 몰려 다른 노드의 화면까지 늦어지지 않게 한다."""
        down = self.down
        if down and not self.probe.acquire(blocking=False):
            raise NodeError(down.code, down.detail)
        try:
            res = self.raw(action, params, actor=actor, timeout=timeout)
            self.down = None
        except NodeError as exc:
            if exc.code != "node_busy":
                self.down, self.info_at = exc, 0
            raise
        finally:
            if down:
                self.probe.release()
        if not res.get("ok"):
            raise BrokerError(res.get("code") or "internal_error", res.get("detail"))
        return res

    def info(self):
        """{"version", "readonly", "hostname"}. 예전 버전이라 답하지 못하면 version 이 None."""
        if time.monotonic() - self.info_at > self.INFO_SECONDS or not self.info_was:
            try:
                self.info_was = self.call("docker_node.info", {}, timeout=15)["data"]
            except BrokerError as exc:
                if exc.code != "unknown_action":
                    raise
                self.info_was = {"version": None, "readonly": False, "hostname": None}
            self.info_at = time.monotonic()
        return self.info_was

    def view(self):
        """보기만 되는 이유: 'version' (중앙과 버전이 다름), 'readonly' (노드에서 정함), 아니면 None"""
        i = self.info()
        return "version" if i["version"] != VERSION else "readonly" if i["readonly"] else None

    def check_writable(self):
        why_ = self.view()
        if why_:
            raise BrokerError(f"node_{why_}")

    def raw(self, action, params=None, *, actor=None, timeout=90, shared=True):
        """노드의 중개 서비스가 준 답 그대로. 연결하지 못하면 NodeError."""
        if not self.slots.acquire(timeout=self.SLOT_WAIT):
            raise NodeError("node_busy", self.name)
        try:
            ch = Channel(self.ssh_args(shared), self.beat)
            try:
                ch.sock.settimeout(timeout)
                try:
                    ch.send(broker_client._line(action, params, actor))
                except (BrokenPipeError, ConnectionResetError):
                    pass
                try:
                    with ch.sock.makefile("rb") as f:
                        line = f.readline()
                except socket.timeout:
                    raise NodeError("node_unreachable", "timeout") from None
                except ConnectionResetError:
                    line = b""
                if not line.endswith(b"\n"):
                    raise ch.reason() or NodeError("node_bad_response", "no response")
                try:
                    return json.loads(line)
                except ValueError:
                    raise NodeError("node_bad_response", "not json") from None
            finally:
                ch.close()
        finally:
            self.slots.release()

    def stream(self, action, params=None, *, actor=None, idle=15):
        """첫 답이 올 때까지 기다린다 (연결됐는지 그때 안다). 연결하지 못한 이유는 events() 가 알린다."""
        wait = self.connect_timeout + 10
        if not self.opening.acquire(timeout=wait):
            raise NodeError("node_busy", self.name)
        try:
            ch = Channel(self.ssh_args(False), self.beat)
            st = NodeStream(ch, idle)
            try:
                ch.sock.settimeout(wait)
                ch.send(broker_client._line(action, params, actor))
                st.buf = ch.sock.recv(65536)
            except OSError:
                pass
            ch.sock.settimeout(idle)
            return st
        finally:
            self.opening.release()

    def disconnect(self):
        """나눠 쓰던 연결을 닫는다."""
        with contextlib.suppress(subprocess.TimeoutExpired):
            subprocess.run([SSH, "-F", "/dev/null", "-o", f"ControlPath={self.control_dir}/%C", "-O", "exit", "-p", str(self.port), "-l", self.user, "--", self.host],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=ENV, timeout=10)

