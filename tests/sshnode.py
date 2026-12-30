"""시험용 노드: 지금 계정으로 127.0.0.1 의 빈 포트에 sshd 를 띄운다. 서버의 ssh 설정과 키는 읽거나 바꾸지 않는다."""
import getpass
import os
import signal
import socket
import subprocess
import sys
import time

from dac.core.ssh_target import SSHTarget

SSHD = "/usr/sbin/sshd"
RELAY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "broker", "relay.py")


def keygen(path):
    subprocess.run(["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "dacverify", "-f", path], check=True)
    with open(path + ".pub", encoding="ascii") as f:
        return " ".join(f.read().split()[:2])


class Node:
    def __init__(self, d, broker_sock, idle=45, pub=None):
        self.d = d
        p = lambda n: os.path.join(d, n)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        host, self.pub = keygen(p("host")), pub or keygen(p("central"))     # pub: 중앙의 공개 키
        self.known, self.log = p("known"), p("sshd.log")
        self.write(self.known, f"[127.0.0.1]:{self.port} {host}\n")
        self.write(p("auth"), f'restrict,command="{sys.executable} -I -S {RELAY} {broker_sock} {idle}" {self.pub}\n')
        self.write(p("conf"), f"""Port {self.port}
ListenAddress 127.0.0.1
HostKey {p('host')}
AuthorizedKeysFile {p('auth')}
PidFile none
UsePAM no
StrictModes no
PasswordAuthentication no
KbdInteractiveAuthentication no
Subsystem sftp internal-sftp
""")
        os.mkdir(p("ctl"), 0o700)
        self.start()

    @staticmethod
    def write(path, text):
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def start(self):
        self.proc = subprocess.Popen([SSHD, "-D", "-f", os.path.join(self.d, "conf"), "-E", self.log], start_new_session=True)
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", self.port), 1).close()
                return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError(open(self.log, encoding="utf-8").read())

    def target(self, **kw):
        kw = {"key": os.path.join(self.d, "central"), "known_hosts": self.known, "control_dir": os.path.join(self.d, "ctl"),
              "user": getpass.getuser(), "port": self.port, **kw}
        return SSHTarget("node-a", "127.0.0.1", **kw)

    def children(self):
        """이 sshd 가 만든 프로세스들 [(pid, 명령줄)]"""
        kids, names = {}, {}
        for n in filter(str.isdigit, os.listdir("/proc")):
            try:
                with open(f"/proc/{n}/stat") as f:
                    kids.setdefault(int(f.read().rsplit(")", 1)[1].split()[1]), []).append(int(n))
                with open(f"/proc/{n}/cmdline", "rb") as f:
                    names[int(n)] = f.read().replace(b"\0", b" ").decode("utf-8", "replace")
            except OSError:
                pass
        out, todo = [], [self.proc.pid]
        while todo:
            for k in kids.get(todo.pop(), []):
                out.append((k, names.get(k, "")))
                todo.append(k)
        return out

    def relays(self):
        return [p for p, c in self.children() if "relay.py" in c and "sh -c" not in c]

    def stop(self):
        kids = [p for p, _ in self.children()]
        self.proc.terminate()
        self.proc.wait()
        for p in kids:
            try:
                os.kill(p, signal.SIGTERM)
            except OSError:
                pass
