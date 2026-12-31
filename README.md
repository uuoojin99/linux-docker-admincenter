<h1 align="center">DAC · 도커 관리 센터</h1>

<p align="center">
  <b>여러 서버의 도커 컨테이너를 한 화면에서 보고, 눌러서 관리하고, 고치고, 만듭니다.</b><br>
  우분투에 설치하는 가벼운 웹 프로그램입니다.
</p>

<p align="center">
  <img alt="Ubuntu 22.04" src="https://img.shields.io/badge/Ubuntu-22.04-E95420?logo=ubuntu&logoColor=white">
  <img alt="Python 3.10+" src="https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white">
  <img alt="개발 중" src="https://img.shields.io/badge/상태-개발%20중-FBB315">
  <a href="LICENSE"><img alt="Apache License 2.0" src="https://img.shields.io/badge/License-Apache%202.0-2456C7"></a>
</p>

<p align="center">
  <a href="#30초-데모">데모</a> ·
  <a href="#화면-둘러보기">화면</a> ·
  <a href="#설치">설치</a> ·
  <a href="#다른-서버-연결하기">여러 서버</a> ·
  <a href="#구조와-보안">보안</a> ·
  <a href="#다른-도구와-비교">비교</a> ·
  <a href="#확인-상태">확인 상태</a>
</p>

![첫 화면: 맨 위에 고장 난 컨테이너 2개와 마지막 로그, 오른쪽에 누가 접속할 수 있는지](docs/images/home.png)

> [!WARNING]
> **개발 중인 버전입니다.** 새 기능의 대부분은 가짜 도커로만 시험했고, 실제 도커 서버에서는 아직 확인하지 않았습니다. 중요한 서버에는 설치하지 마세요. 자세한 내용은 [확인 상태](#확인-상태)에 있습니다.

## 이런 점이 좋습니다

| | |
| --- | --- |
| **고장이 먼저** | 꺼지거나 응답 없는 컨테이너가 맨 위에 마지막 로그와 함께 보이고, 그 자리에서 다시 시작합니다. |
| **한눈에** | 모든 서버의 컨테이너가 상자로 보입니다. 상태, CPU·메모리, 접속 포트를 바로 알 수 있습니다. |
| **누가 접속하나** | 컨테이너를 모든 곳, 같은 네트워크, 이 서버 안, 접속 불가로 나눠 보여 줍니다. |
| **YAML과 함께** | 설정을 바꾸면 옆의 Compose YAML이 같이 바뀝니다. YAML을 직접 고쳐도 됩니다. |
| **가볍게** | 웹과 중개 서비스를 합쳐 메모리 약 35MB입니다(화면을 열기 전, 가짜 도커로 잼). npm과 별도 데이터베이스 서버가 필요 없습니다. |
| **안전하게** | 웹 프로그램에는 도커 권한이 없습니다. 위험한 설정은 별도 서비스가 다시 검사해 거부합니다. |

## 30초 데모

![고장 난 컨테이너의 로그를 보고 재시작한 뒤, 다른 컨테이너의 설정을 고쳐 적용하는 30초 영상](docs/images/demo.gif)

도커와 sudo 없이 가짜 데이터로 직접 눌러 볼 수 있습니다. 실제 도커에는 연결하지 않습니다.

```sh
sudo apt install python3-flask python3-waitress python3-yaml
git clone https://github.com/uuoojin99/linux-docker-admincenter.git
cd linux-docker-admincenter
python3 demo.py
```

<http://127.0.0.1:5200>에서 `admin` / `demo-1234`로 로그인합니다. `Ctrl+C`로 끝내면 바꾼 내용은 사라집니다. 노드 연결과 알림 보내기는 데모에서 막혀 있습니다.

## 화면 둘러보기

아래 그림은 모두 데모 화면입니다.

### 상자를 누르면 자세히

사용량 그래프(최대 90일)에 설정을 바꾼 때를 함께 표시합니다. 로그, 편집, 볼륨의 파일, 백업도 여기에 있습니다.

![컨테이너 상세: CPU와 메모리 그래프, 재시작과 중지 버튼](docs/images/detail.png)

### 설정과 YAML을 나란히 편집

이미지, 포트, 메모리, 환경변수, 볼륨을 고치면 YAML의 바뀐 줄이 표시됩니다. 적용하기 전에 다시 켜지는 컨테이너를 알려 주고, 켜지지 않으면 이전 설정으로 되돌립니다. 최근 설정 5개로 돌아갈 수도 있습니다.

![편집 화면: 왼쪽 설정과 오른쪽 Compose YAML, 바뀐 줄 표시](docs/images/edit.png)

### 이미지 이름만으로 만들기

이미지 이름을 넣고 **추가**를 누르면 포트, 볼륨, 데이터베이스 비밀번호의 기본값을 채웁니다. **서비스 추가**로 여러 컨테이너를 한 묶음으로 만들고, 이미 만든 묶음에도 더할 수 있습니다. 가지고 있는 Compose 파일을 붙여 넣어도 됩니다.

![만들기 화면: 서비스 두 개로 이루어진 묶음](docs/images/create.png)

### 묶음의 로그를 합쳐 보기

여러 컨테이너의 로그를 시간 순서로 합쳐 봅니다. 찾기, 기간, 복사, 내려받기를 할 수 있습니다.

![shop 묶음의 컨테이너 세 개 로그를 합쳐 보는 화면](docs/images/logs.png)

### 많으면 목록으로

이름, CPU, 메모리 순으로 정렬할 수 있습니다. `/`(찾기), `n`(만들기), `l`(로그) 같은 단축키는 `?`를 누르면 나옵니다.

![컨테이너를 한 줄씩 보여 주는 목록 화면](docs/images/list.png)

### 서버 상태

![서버의 CPU, 메모리, 저장 공간 그래프](docs/images/server.png)

### 어두운 화면과 휴대폰

<table>
  <tr>
    <td width="72%"><img alt="어두운 화면" src="docs/images/dark.png"></td>
    <td width="28%"><img alt="휴대폰 화면" src="docs/images/phone.png"></td>
  </tr>
</table>

## 할 수 있는 일

| 메뉴 | 내용 |
| --- | --- |
| **컨테이너** (첫 화면) | 상태와 문제 보기, 그래프, 로그, 시작·중지·재시작, 만들기, 편집, 새 버전으로 업데이트, 볼륨 파일 올리기·받기, 백업. 묶음(Compose 프로젝트)은 한꺼번에 시작·중지 |
| **자원** | 이미지, 비공개 레지스트리 로그인, 볼륨, 네트워크, 백업(예약, 되돌리기, 내려받기), 안 쓰는 것 정리 |
| **서버** | 자원 그래프와 알림(Slack, Discord, 웹훅으로 보내기), 도커 설치·업그레이드·설정·제거, 다른 서버(노드) 연결 |
| **기록** | 누가 언제 무엇을 했는지 |

- DAC 밖에서 만든 컨테이너도 보입니다. 로그를 보거나 시작·중지·재시작할 수 있습니다. 편집하려면 **DAC로 가져오기**로 새 묶음을 만듭니다. 원래 컨테이너는 지우지 않습니다.
- 비밀번호로 보이는 환경변수는 가리고, ‘값 보기’를 누른 사람을 기록합니다.
- 메모리·CPU 제한은 값을 바꿀 때 컨테이너를 끄지 않고 적용합니다.
- 실행한 명령과 출력을 화면 아래에서 볼 수 있습니다. 명령을 입력하는 터미널은 아닙니다.
- 한국어와 영어를 지원합니다.

## 설치

Ubuntu 22.04와 sudo 권한이 필요합니다. 도커는 없어도 됩니다. 설치한 뒤 웹에서 설치할 수 있습니다.

```sh
git clone -b main https://github.com/uuoojin99/linux-docker-admincenter.git
cd linux-docker-admincenter
sudo sh deploy/install.sh
```

설치 중에 관리자 `admin`의 비밀번호(8자 이상)를 정합니다. 끝나면 서버의 브라우저에서 <http://127.0.0.1:5100>을 엽니다.

DAC는 안전을 위해 서버 안에서만 열립니다. 다른 PC에서는 그 PC의 터미널에서 아래 명령을 실행한 채로 같은 주소를 엽니다.

```sh
ssh -L 5100:127.0.0.1:5100 사용자@서버주소
```

포트를 바꾸려면 `sudo sh deploy/install.sh --port 5180`처럼 설치합니다. 새 버전은 `git pull` 뒤에 설치 명령을 다시 실행하면 되고, 데이터는 그대로 남습니다.

## 다른 서버 연결하기

한 서버의 화면에서 다른 서버(노드)의 컨테이너도 함께 관리할 수 있습니다. 노드에는 웹 화면을 설치하지 않고, 새 포트도 열지 않습니다. SSH로 연결합니다.

1. 화면의 **서버 → 노드**에 나온 명령을 노드에서 실행합니다. 보기만 허용하려면 끝에 `--read-only`를 붙입니다.
2. 화면에 노드의 이름, 주소, SSH 포트를 넣습니다.
3. 노드의 터미널에 나온 호스트 키 지문과 화면의 지문이 같으면 추가합니다.

중앙 서버와 노드의 DAC 버전이 다르면 보기만 됩니다. 노드의 갱신은 `git pull` 뒤에 `sudo sh deploy/install.sh`입니다. 노드에서 중앙 서버의 접속을 끊으려면 `sudo dac node off`를 실행합니다.

## 관리 명령

| 명령 | 하는 일 |
| --- | --- |
| `sudo dac passwd <이름>` | 관리자 만들기, 비밀번호 바꾸기 |
| `sudo dac admins` | 관리자 목록 |
| `sudo dac totp <이름>` | 2단계 인증 등록 (`--disable`로 해제) |
| `sudo dac audit` | 최근 작업 기록 |
| `sudo dac status` | 상태 보기 |
| `sudo dac logs` | 최근 로그 |
| `sudo dac restart` | 다시 시작 |
| `sudo dac node` | 노드에서: 상태와 지문 보기 (`off` 접속 끊기, `read-only` 보기만, `full` 모두 허용) |
| `sudo dac uninstall` | DAC 제거. 도커와 컨테이너, 서비스 파일은 남음 |

`sudo dac uninstall --purge`는 관리자 계정과 작업 기록뿐 아니라 **DAC로 만든 백업도 모두 지웁니다.**

## 구조와 보안

```
브라우저 ── 127.0.0.1:5100 ── dac-web (dac 계정, 도커 권한 없음)
                                 │ 등록된 작업만 요청
                              dac-broker (root, 값과 정책을 다시 검사)
                                 ├─ 도커 API
                                 └─ dac-job (root, 설치·배포·백업처럼 오래 걸리는 작업)
다른 서버: dac-web ── SSH ── 노드의 dac-node 계정 (요청 전달만) ── 노드의 dac-broker
```

- 웹 프로그램에는 도커 소켓, sudo, docker 그룹 권한이 없습니다.
- 서버 전체 권한(privileged), 도커 소켓 연결, 호스트 네트워크·장치 공유, 서비스 폴더 밖의 폴더 연결은 항상 거부합니다. Compose를 직접 써도 같습니다.
- 포트는 고른 접속 범위(이 서버, 같은 네트워크, 인터넷)만큼만 엽니다.
- 노드도 모든 요청을 스스로 다시 검사합니다. 노드의 호스트 키가 등록할 때와 다르면 연결하지 않습니다.
- 환경변수 값과 비밀번호는 로그와 작업 기록에 남기지 않습니다.

그래도 관리자 계정을 빼앗기면 연결된 모든 서버의 서비스와 데이터를 지울 수 있습니다. 2단계 인증을 켜고, 비밀번호는 길게 정하세요.

## 다른 도구와 비교

Portainer CE와 Dockge는 2026-12-31에 공식 문서에서 확인한 내용만 적었습니다. 두 도구가 더 많은 환경을 지원하고 오래 쓰였습니다.

| | DAC | Portainer CE | Dockge |
| --- | --- | --- | --- |
| 설치 | 우분투에 systemd 서비스로 | 컨테이너로 [1] | 컨테이너로 [3] |
| 도커 소켓 | 웹 프로그램에는 주지 않고, 등록된 작업만 하는 별도 서비스가 사용 | 공식 설치 명령이 Portainer 컨테이너에 연결 [1] | 공식 Compose 파일이 Dockge 컨테이너에 연결 [4] |
| 여러 서버 | SSH. 노드에 새 포트를 열지 않음 | Agent 또는 Edge Agent [2] | 여러 agent [3] |
| 지원 환경 | 도커, Ubuntu 22.04 | 도커, 쿠버네티스, Podman [5] | 도커, Podman. 여러 리눅스 배포판 [3] |
| 웹 터미널 | 없음 (출력 보기만) | 확인하지 않음 | 있음 [3] |

출처: [1] [Portainer CE 설치](https://docs.portainer.io/start/install-ce/server/docker/linux) · [2] [Portainer 구조](https://docs.portainer.io/start/architecture) · [3] [Dockge README](https://github.com/louislam/dockge/blob/master/README.md) · [4] [Dockge compose.yaml](https://github.com/louislam/dockge/blob/master/compose.yaml) · [5] [Portainer 요구 사항](https://docs.portainer.io/start/requirements-and-prerequisites)

쿠버네티스를 쓰거나 우분투가 아니면 Portainer, 서버의 Compose 파일을 직접 관리하면서 웹 터미널도 쓰려면 Dockge가 맞습니다.

## 확인 상태

| 항목 | 상태 |
| --- | --- |
| 자동 시험 (가짜 도커 사용) | 통과 |
| Firefox 화면 확인: 컨테이너 100개, 키보드, 휴대폰 폭, 어두운 화면, 영어 (가짜 도커 사용) | 통과 |
| 이전 버전(0.4)의 설치, 컨테이너 만들기·중지·삭제, 백업·복원 | 실제 도커에서 확인 |
| 다른 서버 연결 (실제 SSH, 가짜 도커, 한 컴퓨터 안) | 통과. **서로 다른 실제 서버에서는 확인 전** |
| 새 첫 화면, 편집과 되돌리기, 업데이트, 볼륨 파일, 가져오기, 로그, 예약 백업과 내려받기 | **실제 도커에서 확인 전** |
| Slack·Discord로 알림 보내기, 비공개 레지스트리에서 받기 | 가짜 서버로 통과. **실제 서비스에서는 확인 전** |
| 웹에서 도커 설치·업그레이드·제거, 재부팅 후 자동 시작, Ubuntu 24.04 | **확인 전** |

### 알려진 한계

- 백업은 같은 서버의 디스크에 저장됩니다. 디스크가 고장 나면 함께 사라지므로 중요한 백업은 내려받아 따로 보관하세요. 내려받은 파일에는 비밀번호가 들어 있습니다.
- 알림을 메일로는 보내지 않습니다.
- 노드의 서버 안에서만 열린 포트(127.0.0.1)는 중앙 화면에서 바로 열 수 없습니다.
- 이미지의 알려진 취약점은 검사하지 않습니다. 위험한 설정만 알려 줍니다.

## 개발

Python 표준 라이브러리와 Flask, waitress, 순수 JavaScript·CSS만 씁니다. 빌드 도구와 npm은 필요 없습니다.

```sh
sudo apt install python3-flask python3-waitress
python3 demo.py                                 # 가짜 데이터로 화면 보기
sh tests/run_all.sh                             # 자동 시험. 실제 시스템을 바꾸지 않음
sudo python3 tests/real/verify_editor.py        # 실제 도커에서 편집과 되돌리기 확인
sudo python3 tests/real/verify_update.py        # 실제 도커에서 업데이트와 되돌리기, 이미지 유지 확인
sudo python3 tests/real/verify_files.py         # 실제 도커에서 볼륨 파일 올리기·받기 확인
sudo python3 tests/real/verify_import.py        # 실제 도커에서 DAC로 가져오기 확인
sudo python3 tests/real/verify_logs.py          # 실제 도커에서 로그 합쳐 보기와 백업 내려받기 확인
sudo python3 tests/real/verify_schedule.py      # 실제 도커에서 예약 백업 확인
sudo python3 tests/real/verify_security.py      # 실제 도커 확인. dacverify- 이름으로 만들고 지움
```

- [개발 계획](docs/PLAN.md)
- [진행 기록과 시험 결과](docs/DEVELOPMENT.md)
- [LAC에서 가져온 코드](docs/LAC_ORIGIN.md)

## 라이선스

[Apache License 2.0](LICENSE). Copyright 2026 uuoojin99.
