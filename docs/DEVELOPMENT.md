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
- LAC 코드(`~/linux-web-admin`)가 git 저장소가 아니어서 `docs/LAC_ORIGIN.md`에 적을 커밋 번호가 없다. GitHub에서 받은 커밋을 기준으로 할지 정해야 한다
- 스택 파일(`/srv/dac/stacks/<이름>`)을 누가 쓰는지: root 소유이므로 올린 파일 저장도 중개 서비스 작업이 되어야 한다
