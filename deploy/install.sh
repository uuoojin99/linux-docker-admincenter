#!/bin/sh
# DAC 설치·갱신: sudo sh deploy/install.sh [--port 5100]
#
#  1) python3-flask, python3-waitress 설치 (apt, 없을 때만)
#  2) 전용 계정 dac (시스템 계정, 로그인 불가). docker·sudo 그룹에는 넣지 않는다
#  3) 코드 → /opt/dac (root 소유), 데이터 → /var/lib/dac (dac 전용 0700), 서비스 파일 → /srv/dac/stacks (root 소유)
#  4) systemd: dac-broker (root), dac-web (dac, 127.0.0.1 에만), 관리 명령 /usr/local/bin/dac
#  5) 관리자 계정이 없으면 만들기
#
# 다시 실행하면 코드만 새로 바꾸고 데이터는 그대로 둔다. 도커와 기존 컨테이너는 건드리지 않는다.
# 제거: sudo dac uninstall [--purge]
set -eu

APP=/opt/dac
DATA=/var/lib/dac
ACCOUNT=dac
DEFAULTS=/etc/default/dac-web
SRC=$(cd "$(dirname "$0")/.." && pwd)

die() { echo "오류: $*" >&2; exit 1; }

PORT=""
while [ $# -gt 0 ]; do
    case "$1" in
        --port) [ $# -ge 2 ] || die "--port 다음에 번호를 쓰세요"; PORT=$2; shift 2 ;;
        *) die "사용법: sudo sh deploy/install.sh [--port 5100]" ;;
    esac
done
OLD_PORT=$(sed -n 's/^DAC_PORT=\([0-9][0-9]*\)$/\1/p' "$DEFAULTS" 2>/dev/null | tail -n 1)
PORT=${PORT:-${OLD_PORT:-5100}}
case "$PORT" in ''|*[!0-9]*|??????*) die "포트가 올바르지 않습니다: $PORT" ;; esac
if [ "$PORT" -lt 1024 ] || [ "$PORT" -gt 65535 ]; then die "포트는 1024~65535 사이여야 합니다: $PORT"; fi

[ "$(id -u)" = 0 ] || die "root 권한이 필요합니다: sudo sh deploy/install.sh"
[ "$SRC" != "$APP" ] || die "내려받은 저장소 폴더에서 실행하세요 ($APP 자신을 덮어쓸 수 없음)"
for f in app.py dac/web.py broker/server.py deploy/dac deploy/uninstall.sh deploy/dac-web.service deploy/dac-broker.service \
        deploy/dac-job.service deploy/dac-job.path deploy/dac-schedule.service deploy/dac-schedule.timer templates_catalog/site/compose.yaml; do
    [ -f "$SRC/$f" ] || die "저장소 파일이 없습니다: $f"
done
if systemctl is-active -q dac-job.service || [ "$(systemctl show -p ActiveState --value dac-job.service 2>/dev/null)" = activating ]; then
    die "DAC 가 도커 설치 같은 작업을 하고 있습니다. 끝난 뒤 다시 실행하세요."
fi
if ss -ltn | awk '{print $4}' | grep -Eq "[:.]$PORT\$" \
        && ! { systemctl is-active -q dac-web && [ "$PORT" = "${OLD_PORT:-5100}" ]; }; then
    die "$PORT 번 포트를 다른 프로그램이 쓰고 있습니다. 다른 번호로 실행하세요: sudo sh deploy/install.sh --port 5180"
fi

echo "== 1) 필요한 패키지"
NEED=""
/usr/bin/python3 -c 'import flask' 2>/dev/null || NEED="$NEED python3-flask"
/usr/bin/python3 -c 'import waitress' 2>/dev/null || NEED="$NEED python3-waitress"
if [ -n "$NEED" ]; then
    export DEBIAN_FRONTEND=noninteractive
    # shellcheck disable=SC2086
    apt-get install -y -q $NEED || { apt-get update -q && apt-get install -y -q $NEED; }
fi

echo "== 2) 계정 $ACCOUNT"
if ! id "$ACCOUNT" >/dev/null 2>&1; then
    useradd --system --user-group --home-dir "$DATA" --no-create-home --shell /usr/sbin/nologin \
        --comment "Docker Admin Center" "$ACCOUNT"
fi
# 이미지 취약점 검사기를 실행하는 계정. DAC 의 데이터와 도커에 접근할 수 없다
id dac-scan >/dev/null 2>&1 || useradd --system --user-group --home-dir /nonexistent --no-create-home --shell /usr/sbin/nologin \
    --comment "Docker Admin Center (scanner)" dac-scan
[ "$(id -u "$ACCOUNT")" != 0 ] || die "$ACCOUNT 계정이 root 입니다"
for g in docker sudo lxd; do
    if id -nG "$ACCOUNT" | tr ' ' '\n' | grep -qx "$g"; then
        die "$ACCOUNT 계정이 $g 그룹에 있습니다. root 권한과 같으므로 빼야 합니다: sudo gpasswd -d $ACCOUNT $g"
    fi
done

echo "== 3) 코드와 데이터"
NEW="$APP.new"
rm -rf "$NEW"
install -d -o root -g root -m 0755 "$NEW"
cp -r "$SRC/app.py" "$SRC/dac" "$SRC/broker" "$SRC/deploy" "$SRC/templates_catalog" "$SRC/LICENSE" "$SRC/NOTICE" "$NEW/"
find "$NEW" -name __pycache__ -type d -prune -exec rm -rf {} +
chown -R root:root "$NEW"
find "$NEW" -type d -exec chmod 0755 {} +
find "$NEW" -type f -exec chmod 0644 {} +
/usr/bin/python3 -m compileall -q "$NEW/app.py" "$NEW/dac" "$NEW/broker" >/dev/null   # 템플릿 안의 .py 는 사용자의 서비스에 들어가는 파일이라 건드리지 않는다
rm -rf "$APP.old"
[ ! -d "$APP" ] || mv "$APP" "$APP.old"
mv "$NEW" "$APP"
install -d -o "$ACCOUNT" -g "$ACCOUNT" -m 0700 "$DATA"
install -d -o root -g root -m 0755 /srv/dac /srv/dac/stacks /etc/dac
install -d -o root -g root -m 0700 /var/lib/dac-broker /var/lib/dac-broker/jobs /var/lib/dac-broker/jobs/queue \
    /var/lib/dac-broker/stacks /var/lib/dac-broker/docker /var/lib/dac-broker/backups
if [ "$PORT" != "${OLD_PORT:-}" ]; then
    printf '# DAC 웹 포트. 바꾼 뒤: sudo dac restart\nDAC_PORT=%s\n' "$PORT" > "$DEFAULTS"
    chmod 0644 "$DEFAULTS"
fi

echo "== 4) 서비스"
install -o root -g root -m 0644 "$APP/deploy/dac-broker.service" "$APP/deploy/dac-web.service" \
    "$APP/deploy/dac-job.service" "$APP/deploy/dac-job.path" \
    "$APP/deploy/dac-schedule.service" "$APP/deploy/dac-schedule.timer" /etc/systemd/system/
install -o root -g root -m 0755 "$APP/deploy/dac" /usr/local/bin/dac
systemctl daemon-reload
systemctl enable -q dac-broker.service dac-web.service dac-job.path dac-schedule.timer
systemctl restart dac-broker.service dac-web.service dac-job.path dac-schedule.timer
i=0
until [ -S /run/dac/broker.sock ] && ss -ltn | grep -q "127.0.0.1:$PORT "; do
    i=$((i + 1))
    if [ $i -ge 30 ]; then
        journalctl -u dac-broker -u dac-web -n 20 --no-pager >&2 || true
        die "서비스가 시작되지 않았습니다. 위 기록을 확인하세요. 이전 코드는 $APP.old 에 있습니다."
    fi
    sleep 0.5
done
rm -rf "$APP.old"

echo "== 5) 관리자 계정"
if [ ! -s "$DATA/admins.json" ]; then
    if [ -t 0 ]; then
        echo "웹에 로그인할 관리자 'admin' 의 비밀번호를 정하세요 (8자 이상)."
        /usr/local/bin/dac passwd admin || echo "나중에 만들려면: sudo dac passwd admin"
    else
        echo "관리자 계정을 만드세요: sudo dac passwd admin"
    fi
fi
echo
echo "설치 완료: 이 서버의 브라우저에서 http://127.0.0.1:$PORT"
echo "다른 PC 에서는 그 PC 의 터미널에서: ssh -L $PORT:127.0.0.1:$PORT ${SUDO_USER:-사용자}@서버주소  → 그 PC 의 브라우저에서 같은 주소"
