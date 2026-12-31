"""실행기가 할 수 있는 작업의 전체 목록. 여기 없는 종류는 요청도 실행도 거부한다.

SPEC 은 웹이 요청할 수 있는 것이다. INTERNAL 은 예약 확인(broker/schedule.py)만 요청한다.
"""
from . import engine_jobs, image_actions, schedule, stack_backup, stack_import, stack_jobs, stack_update, volume_files

SPEC = {**engine_jobs.SPEC, **image_actions.SPEC, **stack_jobs.SPEC, **stack_backup.SPEC, **stack_update.SPEC, **stack_import.SPEC, **volume_files.SPEC}
JOBS = {**engine_jobs.JOBS, **image_actions.JOBS, **stack_jobs.JOBS, **stack_backup.JOBS, **stack_update.JOBS, **stack_import.JOBS, **volume_files.JOBS, **schedule.JOBS}
INTERNAL = {**schedule.INTERNAL, **stack_import.INTERNAL}


def validate(kind, params):
    engine_jobs.validate(kind, params, {**SPEC, **INTERNAL})
