"""오래 걸리는 root 작업의 요청함과 기록. 표준 라이브러리만 사용.

중개 서비스는 요청 파일만 만든다. systemd(dac-job.path)가 이를 보고 실행기(broker/job.py)를 띄운다.
그래서 항상 떠 있는 중개 서비스에는 패키지를 설치할 권한이 없고, 중개 서비스가 재시작돼도 작업은 계속된다.

  <base>/queue/<id>.json   기다리는 요청
  <base>/<id>/job.json     상태: queued → running → success | failed (멈춘 것은 interrupted)
  <base>/<id>/log          명령 출력
"""
import contextlib
import fcntl
import json
import os
import re
import secrets
import shutil
import threading
import time

ID_RE = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{6}")
KEEP = 30
EXPIRE = 60           # 이보다 오래된 요청은 실행하지 않는다 (재부팅 뒤 갑자기 실행되는 일 방지)
START_WAIT = EXPIRE  # 실행기가 이 안에 시작하지 않으면 멈춘 것으로 본다
MAX_LOG = 2 * 1024 * 1024
LOG_CHUNK = 128 * 1024
SHORT = ("docker_volume.files", "docker_volume.fetch")   # 곧 끝나는 조회. 다른 작업이 이것 때문에 거부되지 않게 기다린다


class JobError(Exception):
    def __init__(self, code, detail=None):
        super().__init__(code)
        self.code = code
        self.detail = detail


class Store:
    def __init__(self, base):
        self.base = base
        self.queue = os.path.join(base, "queue")
        self._lock = threading.Lock()
        for d in (base, self.queue):
            os.makedirs(d, mode=0o700, exist_ok=True)
            os.chmod(d, 0o700)

    def _dir(self, jid):
        if not isinstance(jid, str) or not ID_RE.fullmatch(jid):
            raise JobError("invalid_param", "id")
        return os.path.join(self.base, jid)

    @staticmethod
    def _write(path, data):
        tmp = path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)

    def ids(self):
        return sorted((n for n in os.listdir(self.base) if ID_RE.fullmatch(n)), reverse=True)

    def _short(self):
        """지금 도는 것이 짧은 조회뿐인가"""
        now = [j for j in self.latest(3) if j["state"] in ("queued", "running")]
        return bool(now) and all(j["kind"] in SHORT for j in now)

    def latest(self, n):
        """최근 것부터 n 개. 확인하는 사이에 지워진 것은 뺀다."""
        out = []
        for jid in self.ids()[:n]:
            with contextlib.suppress(JobError):
                out.append(self.get(jid))
        return out

    def forget(self, jid):
        """짧은 조회의 결과는 남기지 않는다."""
        shutil.rmtree(self._dir(jid), ignore_errors=True)

    def submit(self, kind, params, actor, now=None):
        end = time.monotonic() + 10
        while self._short() and time.monotonic() < end:
            time.sleep(0.05)
        with self._lock, open(os.path.join(self.base, ".submit"), "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)   # 중개 서비스와 예약 확인은 다른 프로세스다
            old = self.ids()
            if any(j["state"] in ("queued", "running") for j in self.latest(3)):
                raise JobError("job_busy")
            for j in old[KEEP - 1:]:
                shutil.rmtree(self._dir(j), ignore_errors=True)
            now = time.time() if now is None else now
            jid = time.strftime("%Y%m%d-%H%M%S-", time.localtime(now)) + secrets.token_hex(3)
            d = self._dir(jid)
            os.mkdir(d, 0o700)
            self._write(os.path.join(d, "job.json"), {
                "id": jid, "kind": kind, "state": "queued", "step": None, "percent": None, "code": None, "detail": None, "result": None,
                "user": actor.get("user"), "source": actor.get("source"), "created": now, "finished": None})
            req = os.path.join(d, "request")   # 다 쓴 뒤 요청함으로 옮긴다
            self._write(req, {"id": jid, "kind": kind, "params": params, "created": now})
            os.replace(req, os.path.join(self.queue, jid + ".json"))
            return jid

    def _load(self, jid):
        try:
            with open(os.path.join(self._dir(jid), "job.json"), encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            raise JobError("job_not_found") from None

    def update(self, jid, **kw):
        self._write(os.path.join(self._dir(jid), "job.json"), {**self._load(jid), **kw})

    def running_lock(self, wait=True):
        """실행기가 일하는 동안 쥐고 있는 잠금. wait=False 이고 남이 쥐고 있으면 None."""
        f = open(os.path.join(self.base, ".lock"), "a")
        try:
            fcntl.flock(f, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            f.close()
            return None
        return f

    def get(self, jid):
        j = self._load(jid)
        if j["state"] == "running" or (j["state"] == "queued" and time.time() - j["created"] > START_WAIT):
            lock = self.running_lock(wait=False)
            if lock:
                lock.close()
                j = self._load(jid)   # 잠금을 확인하는 사이에 끝났을 수 있다
                if j["state"] in ("queued", "running"):
                    j["state"] = "interrupted"
                    j["code"] = "job_interrupted"
        return j

    def add_log(self, jid, line):
        path = os.path.join(self._dir(jid), "log")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8", errors="replace") as f:
            if f.tell() < MAX_LOG:
                f.write(line + "\n")

    def log(self, jid, offset):
        """(글, 다음 위치)"""
        try:
            with open(os.path.join(self._dir(jid), "log"), "rb") as f:
                f.seek(offset)
                data = f.read(LOG_CHUNK)
        except FileNotFoundError:
            return "", 0
        if len(data) == LOG_CHUNK:   # 줄 가운데에서 자르지 않는다
            data = data[:data.rfind(b"\n") + 1] or data
        return data.decode("utf-8", "replace"), offset + len(data)
