#!/bin/bash
# 0단계 실제 확인. sudo 로 실행: sudo bash experiments/verify/run_real.sh
#
# 하는 일 (모두 dacverify- 이름, 끝나면 정리):
#   1. /srv/dac/stacks/dacverify-web 에 시험 스택 파일을 만든다 (root 소유, 다른 계정은 읽기만)
#   2. 중개 서비스를 root 로 띄운다 (sudo 를 실행한 계정의 uid 만 허용)
#   3. sudo 를 실행한 계정으로 real_verify.py 를 실행한다 (도커 소켓 접근 없음)
#   4. 볼륨이 남았는지 확인한 뒤 만든 것을 모두 지운다
# 내려받는 이미지: nginx:1.27-alpine (지우지 않음)
set -uo pipefail

if [ "$(id -u)" -ne 0 ] || [ -z "${SUDO_UID:-}" ] || [ "${SUDO_UID}" = "0" ]; then
  echo "일반 계정에서 sudo 로 실행하세요: sudo bash $0" >&2
  exit 1
fi
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
NAME=dacverify-web
STACKS=/srv/dac/stacks
SD="$STACKS/$NAME"
WORK=/run/dacverify
STATE=/var/lib/dacverify-broker
SOCK="$WORK/broker.sock"
CREATED_SRV_DAC=0
[ -d /srv/dac ] || CREATED_SRV_DAC=1

cleanup() {
  echo "== 정리"
  [ -n "${BROKER_PID:-}" ] && kill "$BROKER_PID" 2>/dev/null && wait "$BROKER_PID" 2>/dev/null
  if [ -f "$STATE/stacks/$NAME/compose.json" ]; then
    /usr/bin/docker compose -p "$NAME" -f "$STATE/stacks/$NAME/compose.json" down --remove-orphans >/dev/null 2>&1
  fi
  /usr/bin/docker volume rm "${NAME}_data" >/dev/null 2>&1 && echo "볼륨 ${NAME}_data 삭제"
  /usr/bin/docker network rm "${NAME}_default" >/dev/null 2>&1
  rm -rf "$SD" "$WORK" "$STATE"
  if [ "$CREATED_SRV_DAC" = 1 ]; then rm -rf /srv/dac; fi
  left=$(/usr/bin/docker ps -a --filter "label=com.docker.compose.project=$NAME" -q)
  [ -z "$left" ] && echo "남은 dacverify 컨테이너 없음" || echo "남은 컨테이너: $left"
}
trap cleanup EXIT

echo "== 1. 시험 스택 파일"
install -d -m 0755 /srv/dac "$STACKS" "$SD" "$SD/site" "$SD/site2"
echo "dacverify v1" > "$SD/site/index.html"
echo "dacverify v2" > "$SD/site2/index.html"
cat > "$SD/compose.yaml" <<'EOF'
services:
  web:
    image: nginx:1.27-alpine
    ports: ["127.0.0.1:18080:80"]
    mem_limit: 64m
    healthcheck: {test: ["CMD", "wget", "-q", "-O-", "http://127.0.0.1/"], interval: 5s}
    volumes: ["./site:/usr/share/nginx/html:ro", "data:/data"]
volumes:
  data: {}
EOF
sed 's#./site:#./site2:#' "$SD/compose.yaml" > "$SD/compose.v2.yaml"
cat > "$SD/compose.bad.yaml" <<'EOF'
services:
  web:
    image: nginx:1.27-alpine
    privileged: true
    volumes: ["/var/run/docker.sock:/var/run/docker.sock"]
EOF
chmod 0644 "$SD"/*.yaml "$SD"/site*/index.html

echo "== 2. 중개 서비스 (root, 허용 uid $SUDO_UID)"
install -d -m 0700 "$STATE"
cd "$REPO" && python3 -m experiments.broker.broker --socket "$SOCK" --allow-uid "$SUDO_UID" \
  --stacks-dir "$STACKS" --state-dir "$STATE/stacks" --audit "$STATE/audit.jsonl" 2> "$STATE/broker.log" &
BROKER_PID=$!
for _ in $(seq 50); do [ -S "$SOCK" ] && break; sleep 0.1; done
cat "$STATE/broker.log"
chmod 0755 "$WORK"
echo "== 이미지 받기 (처음 한 번)"
/usr/bin/docker pull -q nginx:1.27-alpine

echo "== 3. 확인 ($SUDO_USER 계정)"
sudo -u "#$SUDO_UID" -- python3 "$REPO/experiments/verify/real_verify.py" --sock "$SOCK" --stacks "$STACKS"
RC=$?

echo "== 4. 중개 서비스 쪽 확인"
if /usr/bin/docker volume inspect "${NAME}_data" >/dev/null 2>&1; then
  echo "[PASS] 스택 삭제 후에도 저장 데이터(볼륨) 남음"
else
  echo "[FAIL] 볼륨이 사라짐"; RC=1
fi
stat -c '%a %U %n' "$STATE/stacks/$NAME" "$STATE/stacks/$NAME/compose.json" 2>/dev/null
grep -c '"result": "denied"' "$STATE/audit.jsonl" | sed 's/^/거부 기록 수: /'
grep -o '"action": "docker_container.logs"[^}]*stream closed after [0-9]* events' "$STATE/audit.jsonl" | tail -1
grep -o '"action": "docker_exec.attach"[^}]*"message": "[^"]*"' "$STATE/audit.jsonl" | tail -1
if grep -q 'dacverify-42\|nginx/html' "$STATE/audit.jsonl"; then echo "[FAIL] 감사 기록에 내용이 남음"; RC=1; else echo "[PASS] 감사 기록에 터미널 입력·설정 내용 없음"; fi
exit $RC
