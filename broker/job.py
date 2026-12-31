"""root 작업 실행기 (systemd dac-job.service). 요청함에 요청이 생기면 dac-job.path 가 띄우고, 다 처리하면 끝난다.

요청함(/var/lib/dac-broker/jobs)은 root 만 쓸 수 있지만, 여기서도 종류와 값을 다시 검사한다.
"""
import json
import os
import sys
import time

from broker.server import Journal
from dac.engine import engine_jobs, jobkinds
from dac.engine.hostinfo import Host
from dac.engine.jobs import EXPIRE, ID_RE, SHORT, JobError, Store


class Runner:
    def __init__(self, store, host, journal):
        self.store = store
        self.host = host
        self.journal = journal

    def drain(self):
        """기다리는 요청을 모두 처리한다. 요청 파일은 실행하기 전에 지운다 (실패해도 되풀이하지 않게)."""
        done = 0
        lock = self.store.running_lock()
        try:
            while True:
                names = sorted(os.listdir(self.store.queue))
                if not names:
                    return done
                path = os.path.join(self.store.queue, names[0])
                try:
                    with open(path, encoding="utf-8") as f:
                        req = json.load(f)
                except (OSError, ValueError):
                    req = None
                os.unlink(path)
                if isinstance(req, dict) and names[0] == f"{req.get('id')}.json" and ID_RE.fullmatch(req["id"]):
                    self._run(req)
                    done += 1
        finally:
            lock.close()

    def _run(self, req):
        jid, kind, params = req["id"], req.get("kind"), req.get("params")
        s = self.store
        code = detail = result = None
        try:
            job = s.get(jid)
            if time.time() - float(req.get("created") or 0) > EXPIRE:
                raise JobError("job_expired")
            jobkinds.validate(kind, params)
            s.update(jid, state="running", started=time.time())
            progress = engine_jobs.Progress(lambda step: s.update(jid, step=step), lambda line: s.add_log(jid, line),
                                            lambda n: s.update(jid, percent=n), job.get("user"))
            result = jobkinds.JOBS[kind](self.host, params, progress)
        except JobError as e:
            code, detail = e.code, e.detail
        except Exception as e:  # noqa: BLE001 - 모르는 오류도 화면에 알린다
            code, detail = "internal_error", f"{type(e).__name__}: {e}"[:500]
        s.update(jid, state="failed" if code else "success", code=code, detail=detail, result=result, finished=time.time())
        if kind in SHORT and not code:
            return
        self.journal.record(action=str(kind), uid=os.getuid(), pid=os.getpid(),
                            target=params["name"] if isinstance(params, dict) and isinstance(params.get("name"), str) else jid,
                            actor={"user": job.get("user"), "source": job.get("source")},
                            result="denied" if code == "invalid_param" else "failure" if code else "success", message=code)


def main():
    if os.geteuid() != 0:
        print("dac-job: root 로 실행해야 합니다", file=sys.stderr)
        return 2
    Runner(Store("/var/lib/dac-broker/jobs"), Host(), Journal()).drain()
    return 0


if __name__ == "__main__":
    sys.exit(main())
