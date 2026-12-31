"""DAC 웹 실행 진입점. root 로는 실행하지 않고 127.0.0.1 에만 연다 (다른 PC 에서는 SSH 터널).

실행: python3 app.py   (포트: 환경 변수 DAC_PORT, 기본 5100)
"""
import os
import sys

if os.geteuid() == 0:
    sys.exit("보안 정책: root 로 실행할 수 없습니다. 일반 사용자로 실행하세요.")

from dac.core import auth, config, notify  # noqa: E402
from dac.web import create_app  # noqa: E402

THREADS = 32   # 실시간 화면 하나가 스레드 하나를 차지한다 (docs/PLAN.md 구조)


def main() -> None:
    import waitress
    port = int(os.environ.get("DAC_PORT") or 5100)
    if not auth.has_admin():
        print(f"[안내] 관리자 계정이 없습니다. 먼저 실행하세요: {config.admin_hint()}", file=sys.stderr)
    print(f"[DAC] http://127.0.0.1:{port}", file=sys.stderr, flush=True)
    notify.Watcher().start()
    waitress.serve(create_app(), host="127.0.0.1", port=port, threads=THREADS, ident=None,
                   clear_untrusted_proxy_headers=True)


if __name__ == "__main__":
    main()
