"""실행기가 할 수 있는 작업의 전체 목록. 여기 없는 종류는 요청도 실행도 거부한다."""
from . import engine_jobs, image_actions, stack_backup, stack_jobs, vulnscan

SPEC = {**engine_jobs.SPEC, **image_actions.SPEC, **stack_jobs.SPEC, **stack_backup.SPEC, **vulnscan.SPEC}
JOBS = {**engine_jobs.JOBS, **image_actions.JOBS, **stack_jobs.JOBS, **stack_backup.JOBS, **vulnscan.JOBS}


def validate(kind, params):
    engine_jobs.validate(kind, params, SPEC)
