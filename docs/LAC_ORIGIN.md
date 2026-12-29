# LAC에서 가져온 코드

- 저장소: https://github.com/uuoojin99/linux-web-admincenter
- 커밋: `b940bc8aebe3eaa1a7444eedc53d3d21f5ce9ca5`
- 공통 변경: 이름을 DAC로 바꾸고, Tailscale 외부 접속과 여러 서버(노드) 부분을 뺐다.

| DAC | LAC | 달라진 점 |
| --- | --- | --- |
| `dac/core/lockout.py`, `totp.py`, `sessions.py`, `i18n.py` | `lac/core/` 같은 이름 | 이름과 설명만 |
| `dac/core/audit.py` | `lac/core/audit.py` | 작업 묶음 표를 도커용으로 |
| `dac/core/auth.py` | `lac/core/auth.py` | Host 검사 추가, 없는 계정 이름은 기록하지 않음, 지운 계정의 세션 즉시 종료 |
| `dac/core/admins.py` | `lac/core/admins.py`, `tailnet.py` | 내 2단계 인증 등록·끄기를 이 화면으로 옮김 |
| `dac/core/config.py`, `context.py`, `target.py`, `ops.py` | 같은 이름 | 중개 서비스에 맞게 다시 씀 |
| `dac/modules/audit/`, `dac/cli.py` | `lac/modules/audit/`, `lac/cli.py` | 작업 이력과 점검 명령을 뺌 |
| `dac/static/`, `dac/templates/` | `lac/static/`, `lac/templates/` | 쓰지 않는 화면의 코드와 스타일을 뺌 |
| `dac/i18n/*.json` | `lac/i18n/*.json` | 쓰는 문구만 가져오고 DAC 문구 추가 |
| `deploy/` | `deploy/` | 구성을 참고해 다시 씀 |
