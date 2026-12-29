"""Compose 검사 경로의 웹 쪽 (dac 계정으로 실행).

1. dac 권한으로 `docker compose config --format json` 을 실행해 설정을 펼친다 (도커 접근 권한 불필요).
2. 펼친 결과를 중개 서비스로 보낸다. 중개 서비스가 정책 검사 → root 전용 위치 저장 → 저장한 결과로 실행.

펼친 결과에는 비밀값이 그대로 들어 있으므로 기록하지 않는다.
"""
import json
import os
import subprocess

from experiments.broker import client

DOCKER_BIN = "/usr/bin/docker"
FIXED_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
             "HOME": "/nonexistent", "DOCKER_CONFIG": "/nonexistent"}


class RenderError(Exception):
    def __init__(self, code, detail):
        super().__init__(code)
        self.code = code
        self.detail = detail


def render(stack_dir, name, compose_file="compose.yaml", timeout=60):
    """dac 권한으로 compose 설정을 펼쳐 dict 로 돌려준다."""
    path = os.path.join(stack_dir, compose_file)
    cmd = [DOCKER_BIN, "compose", "--project-directory", stack_dir, "-p", name, "-f", path,
           "config", "--format", "json"]
    r = subprocess.run(cmd, shell=False, env=dict(FIXED_ENV), capture_output=True, text=True,
                       timeout=timeout, cwd=stack_dir)
    if r.returncode != 0:
        # 오류 원문을 그대로 보여 준다 (추측하지 않음). 비밀값은 오류 문장에 나오지 않는다.
        raise RenderError("compose_invalid", r.stderr.strip()[-2000:])
    try:
        return json.loads(r.stdout)
    except ValueError:
        raise RenderError("compose_invalid", "not json") from None


def deploy(stack_dir, name, compose_file="compose.yaml", exposure="local", sock=client.DEFAULT_SOCK):
    cfg = render(stack_dir, name, compose_file)
    return client.call("docker_stack.deploy", {"name": name, "config": cfg, "exposure": exposure}, path=sock)
