"""예약 확인 (systemd dac-schedule.timer 가 10분마다 띄운다). 할 것이 있으면 작업 하나를 요청하고 바로 끝난다."""
import os
import sys
import time

from dac.engine import schedule, stack_import
from dac.engine.hostinfo import Host
from dac.engine.jobs import JobError, Store


def tick(host, store):
    kind = stack_import.RECOVER if stack_import.pending(host) else schedule.KIND if schedule.pending(host, time.time()) else None   # 도중에 꺼진 가져오기를 먼저 되돌린다
    if not kind:
        return None
    try:
        return store.submit(kind, {}, {"user": None, "source": "schedule"})
    except JobError:   # job_busy: 다른 작업이 끝난 뒤 다음 번에
        return None


def main():
    if os.geteuid() != 0:
        print("dac-schedule: root 로 실행해야 합니다", file=sys.stderr)
        return 2
    tick(Host(), Store("/var/lib/dac-broker/jobs"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
