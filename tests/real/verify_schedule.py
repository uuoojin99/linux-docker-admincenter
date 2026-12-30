"""실제 서버에서 예약 백업을 확인한다. 약 1분. DAC 를 설치한 서버에서 실행한다.

    sudo python3 tests/real/verify_schedule.py

dacverify-schedule 서비스를 만들고, 예약 시각이 막 지난 것처럼 꾸민 뒤 systemd 가 백업까지 하는지 본다.
끝나면 서비스, 저장 데이터, 백업, 예약을 모두 지운다. 다른 서비스에 지금 할 예약이 있으면 함께 실행될 수 있다.
"""
import json
import os
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from dac.engine import engine_jobs, jobkinds, schedule as sc, stack_backup as sb, stack_jobs as sj  # noqa: E402
from dac.engine.actions import Context  # noqa: E402
from dac.engine.dockerapi import Docker  # noqa: E402
from dac.engine.hostinfo import Host  # noqa: E402

NAME = "dacverify-schedule"
TEXT = "services:\n  db:\n    image: redis:8-alpine\n    command: redis-server --appendonly yes\n    volumes: ['data:/data']\n    mem_limit: 64m\nvolumes:\n  data:\n"


def systemctl(*args):
    return subprocess.run(["/usr/bin/systemctl", *args], capture_output=True, text=True, check=False).stdout.strip()


def main():
    if os.geteuid() != 0:
        sys.exit("sudo 로 실행하세요")
    os.umask(0o022)
    if systemctl("is-active", "dac-schedule.timer") != "active":
        sys.exit("예약 타이머가 없습니다. 먼저 실행하세요: sudo sh deploy/install.sh")
    host = Host(docker=Docker())
    if sj.load_meta(host, NAME) or sb.backups(host, NAME):
        sys.exit(f"{NAME} 이(가) 이미 있습니다")
    ctx, progress, bad = Context(host.docker, {}, host=host), engine_jobs.Progress(lambda s: print("  단계:", s, flush=True), lambda ln: None), []

    def job(kind, **p):
        jobkinds.validate(kind, p)
        return jobkinds.JOBS[kind](host, p, progress)

    def report(what, ok):
        print("통과" if ok else "실패", what, flush=True)
        if not ok:
            bad.append(what)

    def fire():
        """예약 시각이 지난 것으로 꾸미고 확인을 한 번 띄운다. 결과를 최대 60초 기다린다."""
        path, t0 = sc._path(host, NAME), time.time()
        s = sc._load(path)
        engine_jobs._write(path, json.dumps({**s, "since": sc._slot(s, t0) - 1}), 0o600)
        state = sc._path(host, NAME, "state")
        if os.path.exists(state):
            os.unlink(state)
        systemctl("start", "dac-schedule.service")
        while time.time() < t0 + 60:
            st = sc._load(state)
            if st and "run" not in st and st.get("at"):
                return st
            time.sleep(1)
        return {"code": "시간 초과"}

    try:
        job("docker_stack.compose", name=NAME, text=TEXT, exposure="local", create=True)
        sc.schedule_set(ctx, {"name": NAME, "every": "day", "weekday": None, "hour": time.localtime().tm_hour, "keep": 1})
        report("다음 예약이 앞으로의 시각", sc.schedule_list(ctx, {})["data"][0]["next"] > time.time())
        st = fire()
        report(f"systemd 가 예약 백업을 함 ({st.get('code') or '성공'} {st.get('detail') or ''})", st.get("code") is None)
        first = [b["id"] for b in sb.backups(host, NAME)]
        report("백업 1개가 생김", len(first) == 1)
        report("서비스가 다시 켜짐", sb._running(host, NAME))
        st = fire()
        ids = [b["id"] for b in sb.backups(host, NAME)]
        report("다시 하면 오래된 것을 지워 1개만 남음", st.get("code") is None and len(ids) == 1 and ids != first)
        report("알림 없음", not any(n == NAME for _c, n in sc.warnings(host, time.time())))
    finally:
        sc._drop(host, NAME)
        if sj.load_meta(host, NAME):
            job("docker_stack.remove", name=NAME, confirm=NAME, with_data=True)
        shutil.rmtree(sb._dir(host, NAME), ignore_errors=True)
    print("결과:", "모두 통과" if not bad else f"실패 {len(bad)}건")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
