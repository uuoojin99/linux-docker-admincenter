# DAC 진행 기록

## 0단계: 확인 실험 (브랜치 `phase-0`, 진행 중)

2026-12-29 시작. 실험 코드는 `experiments/`에 두고 1단계에서 정식 구조(`dac/`, `broker/`)로 새로 만든다.

### 환경

| 항목 | 값 |
| --- | --- |
| OS | Ubuntu 22.04.5, Python 3.10 |
| Flask / waitress | 2.0.1 / 1.4.4 (apt) |
| Docker | Engine 29.10.2, API 1.57 (서버 최소 1.40), Compose v5.8.1, buildx 0.39.1 (공식 apt 저장소, `apt-mark hold`) |
| VM | CPU 4, 메모리 3.8GB, 디스크 여유 18GB (계획 권장치 8GB/60GB보다 적음: 5단계 전에 늘릴 것) |
| xterm.js | @xterm/xterm 6.0.0, npm 레지스트리 tarball의 sha512가 공개 값과 일치. 파일별 sha256은 `experiments/web/static/vendor/xterm/VERSION` |

계획서의 “Docker 29는 API 1.44 이상만 받는다”와 달리 29.10.2 서버는 최소 1.40을 알린다. DAC는 서버 값과 관계없이 1.44 미만을 거부한다(`dockerapi.MIN_API`).

### 만든 것

| 파일 | 내용 |
| --- | --- |
| `experiments/engine/policy.py` | 펼친 Compose 설정과 기존 컨테이너(inspect) 검사. 모르는 키는 거부 |
| `experiments/engine/dockerapi.py` | 표준 라이브러리 도커 API: 버전 확인, 로그 스트림(다중 스트림 해석), exec hijack |
| `experiments/engine/actions.py` | 등록된 작업 9개와 값 검사. compose 실행은 `shell=False`, 절대경로, 고정 환경변수 |
| `experiments/broker/broker.py`, `client.py` | 중개 서비스: `SO_PEERCRED` uid 확인, JSON 한 줄 요청, 스트림 정리, 감사 기록(LAC 필드) |
| `experiments/web/app.py`, `stackflow.py` | waitress 32 스레드, SSE 12개 제한, 엄격한 CSP, 터미널(출력 SSE·입력 POST), compose config를 웹 계정으로 실행 |
| `experiments/web/static/csp-style-shim.js` | xterm의 `<style>` 내용을 CSSOM 스타일시트로 넣는 우회 (CSP 유지) |
| `experiments/mockup/` | 클릭되는 ‘서비스 만들기’ 시안 (`/mockup/`, `?nodocker=1`, `?test=1`) |
| `experiments/verify/run_real.sh`, `real_verify.py` | 실제 도커 확인 (sudo로 사용자가 실행) |
| `tests/` | 자동 시험 85개 (가짜 도커 소켓, 시스템 변경 없음) |

### 자동 시험 결과

`python3 -m unittest discover -s tests` → 85개 통과 (연속 15회 반복 통과).

- 거부 시험: 정책 36개(privileged, 호스트 네임스페이스, 장치, 위험 capability, seccomp·AppArmor 끄기, 소켓·바깥 폴더·`..`·심볼릭 링크 연결, 쓰기 연결, 볼륨 위장, 비밀·env_file 바깥 파일, 빌드 옵션, 포트 범위, 모르는 키), 중개 서비스(다른 uid, 모르는 작업, 깨진 요청, 4MiB 초과, 잘못된 이름·값, 정책 위반 시 저장·실행 안 함, 감사 기록에 비밀값 없음, 다른 사람 터미널 세션, 터미널 수 제한, API 1.44 미만)
- 실제 waitress 1.4.4: SSE 전달(50ms 간격 줄이 버퍼링 없이 도착), 브라우저를 끊으면 웹→중개→도커 연결까지 정리, SSE 12개를 열어도 다른 요청 1초 안에 응답, 13번째는 503
- 실제 `docker compose config`(도커 권한 없이): `env_file: /etc/shadow`는 권한 오류, `../../` 연결·소켓 연결·포트 IP 없음·볼륨 위장은 펼친 뒤 정책에서 거부, env_file은 값으로 펼쳐져 저장본이 원본 파일에 기대지 않음

### 확인 항목

| # | 항목 | 상태 |
| --- | --- | --- |
| 1 | 중개 서비스를 거친 실시간 로그가 끊김 없이 나오고, 창을 닫으면 정리되는가 | 가짜 소켓·실제 waitress에서 **예**. 실제 도커는 `run_real.sh` 결과 대기 |
| 2 | 펼친 Compose 결과(JSON)로 배포·업데이트·삭제가 되는가 | 펼치기·검사·저장 경로는 **예**. 실제 배포는 `run_real.sh` 결과 대기 |
| 3 | xterm.js가 LAC의 엄격한 CSP에서 동작하는가 | **그대로는 아니오.** xterm 6.0.0이 `<style>` 요소 내용으로 스타일을 넣어 `style-src 'self'`에 막힘(글자는 보이나 색·크기 미적용). CSSOM 우회(`csp-style-shim.js`)로 CSP를 바꾸지 않고 정상 표시(Firefox 130 헤드리스: 빨간색 `rgb(204,0,0)`, 칸 높이 22px). 빈 `<style>` 요소 추가로 위반 보고 5건은 남음. **우회 채택 여부는 사용자 결정 대기** |
| 4 | 우분투 22.04의 기본 Flask·waitress에서 동작하는가 | **예** (Flask 2.0.1, waitress 1.4.4에서 위 시험 모두 통과) |
| 5 | 도커를 모르는 사람이 시안에서 설명 없이 끝까지 진행하는가 | 시안 완성. **사람 시험 대기** (`/mockup/?test=1`이 걸린 시간과 누른 순서를 표시) |

### 화면 확인 (화면 규칙 8)

‘서비스 만들기’ 시안: 첫 화면에 버튼이 하나(‘+ 서비스 만들기’ 또는 ‘도커 설치’)만 있고, 각 단계는 카드 하나를 누르면 다음으로 넘어간다. 도커 용어는 ‘자세한 설정’의 도움말에만 있다. 실제로 도커를 모르는 사람이 시험하기 전까지는 판단하지 않는다.

### 확인하지 못한 것

- 실제 도커에서의 로그·터미널·배포·업데이트·삭제 (`sudo bash experiments/verify/run_real.sh` 실행 필요)
- Chrome 계열 브라우저에서의 xterm + CSSOM 우회 (Firefox만 확인)
- 실제 브라우저에서 터미널 입력의 체감 지연 (POST 묶음 15ms)
- 초보자 사용성 시험
- 0단계 POST 보호는 사용자 정의 헤더(`X-DAC`)만 씀. 1단계에서 LAC 로그인·CSRF로 바꾼다
- 중개 서비스 감사 기록의 `user`(웹 로그인 사용자)는 비어 있음. 1단계에서 웹이 요청에 실어 보내고 중개 서비스가 따로 기록하는 방식을 정한다

### 1단계로 넘길 것

- `dac` 계정이 없다. 지금 실험은 개발 계정 uid를 허용한다
- (해결) LAC의 git 기록은 `.git-data`에 있고, 수정된 파일 없이 GitHub `main`과 같은 `b940bc8`이다. 이 커밋을 출처로 한다
- 스택 파일(`/srv/dac/stacks/<이름>`)을 누가 쓰는지: root 소유이므로 올린 파일 저장도 중개 서비스 작업이 되어야 한다

## 1단계: 기반 (브랜치 `phase-1`, 실제 설치 확인 대기)

2026-12-29 시작. 0단계의 실제 도커 확인과 초보자 시험이 남은 상태에서, 사용자의 요청으로 이어서 진행했다.

### 만든 것

| 위치 | 내용 |
| --- | --- |
| `dac/engine/` | 정책 검사, 도커 API, 등록된 작업 5개. 표준 라이브러리만 사용 |
| `broker/` | 중개 서비스. `SO_PEERCRED`로 `dac` 계정만 허용, 거부·실패는 항상 journald에 기록 |
| `dac/core/`, `dac/web.py`, `app.py` | 로그인, 세션, 잠금, 2단계 인증, 감사, 번역(LAC에서 가져옴), `ops.perform()` |
| `dac/modules/` | 내 서비스(상태 안내와 목록), 작업 기록. 메뉴에는 만든 화면만 넣는다 |
| `deploy/` | 설치·제거 스크립트, systemd 유닛 2개, `dac` 명령 |

등록된 작업: `docker_broker.ping`, `docker_engine.status`, `docker_container.list`, `docker_container.logs`, `docker_stack.check`. 모두 조회나 검사이고 도커를 바꾸지 않는다. 배포와 터미널 코드는 `experiments/`에 남겨 두고 해당 단계에서 옮긴다.

### 0단계보다 엄격해진 정책

- 볼륨·네트워크의 `name`은 `<서비스>_<키>`만 허용한다. compose는 이름이 같은 기존 볼륨·네트워크를 `external` 표시 없이도 쓰므로, `name: host`나 다른 서비스의 볼륨 이름으로 우회할 수 있다고 보고 막았다(실제 도커로 재현하지는 않음)
- `network_mode`에 네트워크 이름을 적는 것, 선언하지 않은 네트워크, 모양이 다른 값은 거부한다

### 정한 것

- 중개 서비스 기록의 `user`는 웹이 알려 준 로그인 사용자다. 기록에만 쓰고 권한 판단에는 쓰지 않는다. `os_user`가 커널이 확인한 계정이다
- 웹은 `127.0.0.1`, `localhost`, `::1` 이외의 Host 이름을 거부한다(DNS 리바인딩 방지)
- 도커가 없어도 중개 서비스는 실행된다(2단계에서 웹으로 설치하기 위해)

### 완료 기준 확인

| 기준 | 결과 |
| --- | --- |
| 등록되지 않은 작업이 모두 거부되고 기록됨 | 자동 시험 통과 (웹 감사 기록과 중개 서비스 기록 양쪽) |
| 금지 설정이 모두 거부되고 기록됨 | 자동 시험 통과 (보안 규칙 5·6·8) |
| 설치·제거 스크립트 | 문법, 잘못된 인자, 일반 계정 거부만 확인. **실제 설치는 확인 못 함** |

시험: `sh tests/run_all.sh`(파일별 동시 실행) 138개 통과. 부하를 준 상태에서 반복하다가 0단계 중개 서비스와 가짜 도커의 접속 대기열(5개)이 넘쳐 동시 접속이 거부되는 결함을 찾아 64개로 늘렸다(새 중개 서비스는 처음부터 64개). Firefox 헤드리스와 실제 waitress에서 로그인, 상태 안내, 목록, 2단계 인증 등록, 작업 기록, 휴대폰 폭을 확인했고 CSP 위반과 스크립트 오류가 없었다(도커는 가짜 소켓).

### 화면 확인 (화면 규칙 8)

문제가 있으면 이유와 ‘다시 확인’ 버튼이 나온다. 도커가 없거나 서비스가 하나도 없을 때는 아직 누를 다음 버튼이 없어 ‘다음 버전에 들어간다’고만 알린다. 2단계(설치)와 5단계(서비스 만들기)에서 해결한다.

### 확인하지 못한 것

- 실제 서버에서 설치, 제거, 재설치, 재부팅 뒤 자동 시작
- systemd 보안 제한(`ProtectSystem=strict`, `CapabilityBoundingSet` 등) 아래에서의 실제 동작
- 실제 도커와 연결된 화면, Chrome 계열 브라우저
