#!/bin/sh
# DAC 설치·갱신: sudo sh deploy/install.sh [--port 5100]
# 노드로 설치   : sudo sh deploy/install.sh --node '중앙 서버의 공개 키' [--read-only]
#   중앙 서버의 화면(서버 → 노드)이 보여 주는 명령이다. 웹과 관리자 계정은 설치하지 않는다.
#   계정 dac-node 를 만들고, 그 키로는 중개 서비스에 요청을 넘기는 일(broker/relay.py)만 할 수 있게 한다.
#   --read-only: 중앙 서버가 보기만 할 수 있다. SSH 서버의 설정은 바꾸지 않는다.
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
KEY=""
READONLY=0
NODE_USER=dac-node
NODE_HOME=/var/lib/dac-node
USAGE="사용법: sudo sh deploy/install.sh [--port 5100] 또는 [--node 'ssh-ed25519 …' [--read-only]]"
while [ $# -gt 0 ]; do
    case "$1" in
        --port) [ $# -ge 2 ] || die "--port 다음에 번호를 쓰세요"; PORT=$2; shift 2 ;;
        --node) [ $# -ge 2 ] || die "$USAGE"; KEY=$2; shift 2 ;;
        --read-only) READONLY=1; shift ;;
        *) die "$USAGE" ;;
    esac
done
if [ -n "$KEY" ]; then
    { [ "$(printf '%s' "$KEY" | wc -l)" = 0 ] && printf '%s\n' "$KEY" | grep -Eqx 'ssh-ed25519 [A-Za-z0-9+/]{68}'; } \
        || die "키가 올바르지 않습니다. 중앙 서버의 화면에 나온 명령을 그대로 복사하세요."
elif [ $READONLY = 1 ]; then
    die "$USAGE"
fi
# 웹을 설치하는가: 노드로만 쓰는 서버는 갱신할 때도 웹을 설치하지 않는다
WEB=1
if [ ! -e /etc/systemd/system/dac-web.service ] && { [ -n "$KEY" ] || { [ -z "$PORT" ] && [ -e "$NODE_HOME/.ssh/authorized_keys" ]; }; }; then WEB=0; fi
OLD_PORT=$(sed -n 's/^DAC_PORT=\([0-9][0-9]*\)$/\1/p' "$DEFAULTS" 2>/dev/null | tail -n 1)
PORT=${PORT:-${OLD_PORT:-5100}}
case "$PORT" in ''|*[!0-9]*|??????*) die "포트가 올바르지 않습니다: $PORT" ;; esac
if [ "$PORT" -lt 1024 ] || [ "$PORT" -gt 65535 ]; then die "포트는 1024~65535 사이여야 합니다: $PORT"; fi

[ "$(id -u)" = 0 ] || die "root 권한이 필요합니다: sudo sh deploy/install.sh"
[ "$SRC" != "$APP" ] || die "내려받은 저장소 폴더에서 실행하세요 ($APP 자신을 덮어쓸 수 없음)"
for f in app.py dac/web.py broker/server.py broker/relay.py deploy/dac deploy/uninstall.sh deploy/dac-web.service deploy/dac-broker.service \
        deploy/dac-job.service deploy/dac-job.path deploy/dac-schedule.service deploy/dac-schedule.timer; do
    [ -f "$SRC/$f" ] || die "저장소 파일이 없습니다: $f"
done
if systemctl is-active -q dac-job.service || [ "$(systemctl show -p ActiveState --value dac-job.service 2>/dev/null)" = activating ]; then
    die "DAC 가 도커 설치 같은 작업을 하고 있습니다. 끝난 뒤 다시 실행하세요."
fi
if [ -n "$KEY" ] && [ ! -x /usr/sbin/sshd ]; then die "SSH 서버가 없습니다. 먼저 설치하세요: sudo apt install openssh-server"; fi
if [ $WEB = 1 ] && ss -ltn | awk '{print $4}' | grep -Eq "[:.]$PORT\$" \
        && ! { systemctl is-active -q dac-web && [ "$PORT" = "${OLD_PORT:-5100}" ]; }; then
    die "$PORT 번 포트를 다른 프로그램이 쓰고 있습니다. 다른 번호로 실행하세요: sudo sh deploy/install.sh --port 5180"
fi

echo "== 1) 필요한 패키지"
NEED=""
if [ $WEB = 1 ]; then
    /usr/bin/python3 -c 'import flask' 2>/dev/null || NEED="$NEED python3-flask"
    /usr/bin/python3 -c 'import waitress' 2>/dev/null || NEED="$NEED python3-waitress"
    [ -x /usr/bin/ssh ] || NEED="$NEED openssh-client"
fi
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
[ "$(id -u "$ACCOUNT")" != 0 ] || die "$ACCOUNT 계정이 root 입니다"
if [ -n "$KEY" ] && ! id "$NODE_USER" >/dev/null 2>&1; then
    # 셸은 sshd 가 고정된 명령을 실행하는 데 필요하다. 비밀번호는 없고('*'), 키로 할 수 있는 일은 authorized_keys 가 막는다
    useradd --system --gid "$ACCOUNT" --home-dir "$NODE_HOME" --no-create-home --shell /bin/sh --password '*' \
        --comment "Docker Admin Center (node)" "$NODE_USER"
fi
for a in "$ACCOUNT" "$NODE_USER"; do
    id "$a" >/dev/null 2>&1 || continue
    [ "$(id -u "$a")" != 0 ] || die "$a 계정이 root 입니다"
    for g in docker sudo lxd; do
        if id -nG "$a" | tr ' ' '\n' | grep -qx "$g"; then
            die "$a 계정이 $g 그룹에 있습니다. root 권한과 같으므로 빼야 합니다: sudo gpasswd -d $a $g"
        fi
    done
done

echo "== 3) 코드와 데이터"
NEW="$APP.new"
rm -rf "$NEW"
install -d -o root -g root -m 0755 "$NEW"
cp -r "$SRC/app.py" "$SRC/dac" "$SRC/broker" "$SRC/deploy" "$SRC/LICENSE" "$SRC/NOTICE" "$NEW/"
find "$NEW" -name __pycache__ -type d -prune -exec rm -rf {} +
chown -R root:root "$NEW"
find "$NEW" -type d -exec chmod 0755 {} +
find "$NEW" -type f -exec chmod 0644 {} +
/usr/bin/python3 -m compileall -q "$NEW/app.py" "$NEW/dac" "$NEW/broker" >/dev/null
rm -rf "$APP.old"
[ ! -d "$APP" ] || mv "$APP" "$APP.old"
mv "$NEW" "$APP"
install -d -o "$ACCOUNT" -g "$ACCOUNT" -m 0700 "$DATA"
install -d -o root -g root -m 0755 /srv/dac /srv/dac/stacks /etc/dac
install -d -o root -g root -m 0700 /var/lib/dac-broker /var/lib/dac-broker/jobs /var/lib/dac-broker/jobs/queue \
    /var/lib/dac-broker/stacks /var/lib/dac-broker/docker /var/lib/dac-broker/backups
if [ $WEB = 1 ] && [ "$PORT" != "${OLD_PORT:-}" ]; then
    printf '# DAC 웹 포트. 바꾼 뒤: sudo dac restart\nDAC_PORT=%s\n' "$PORT" > "$DEFAULTS"
    chmod 0644 "$DEFAULTS"
fi

echo "== 4) 서비스"
install -o root -g root -m 0644 "$APP/deploy/dac-broker.service" \
    "$APP/deploy/dac-job.service" "$APP/deploy/dac-job.path" \
    "$APP/deploy/dac-schedule.service" "$APP/deploy/dac-schedule.timer" /etc/systemd/system/
install -o root -g root -m 0755 "$APP/deploy/dac" /usr/local/bin/dac
UNITS="dac-broker.service dac-job.path dac-schedule.timer"
if [ $WEB = 1 ]; then
    install -o root -g root -m 0644 "$APP/deploy/dac-web.service" /etc/systemd/system/
    UNITS="$UNITS dac-web.service"
fi
if [ -n "$KEY" ]; then      # 키 파일과 중계 프로그램은 root 만 고칠 수 있다
    install -d -o root -g root -m 0755 "$NODE_HOME" "$NODE_HOME/.ssh"
    printf "restrict,command=\"/usr/bin/python3 -I -S $APP/broker/relay.py\" %s dac\\n" "$KEY" > "$NODE_HOME/.ssh/authorized_keys.new"
    chmod 0644 "$NODE_HOME/.ssh/authorized_keys.new"
    mv "$NODE_HOME/.ssh/authorized_keys.new" "$NODE_HOME/.ssh/authorized_keys"
    if [ $READONLY = 1 ]; then : > /etc/dac/node-readonly; else rm -f /etc/dac/node-readonly; fi
fi
systemctl daemon-reload
# shellcheck disable=SC2086
systemctl enable -q $UNITS
# shellcheck disable=SC2086
systemctl restart $UNITS
i=0
until [ -S /run/dac/broker.sock ] && { [ $WEB = 0 ] || ss -ltn | grep -q "127.0.0.1:$PORT "; }; do
    i=$((i + 1))
    if [ $i -ge 30 ]; then
        journalctl -u dac-broker -u dac-web -n 20 --no-pager >&2 || true
        die "서비스가 시작되지 않았습니다. 위 기록을 확인하세요. 이전 코드는 $APP.old 에 있습니다."
    fi
    sleep 0.5
done
rm -rf "$APP.old"
if [ -d /var/lib/dac-scan ]; then   # 0.9 에 있던 이미지 취약점 검사의 프로그램과 자료
    echo "   더 쓰지 않는 취약점 검사 자료를 지웁니다: /var/lib/dac-scan ($(du -sh /var/lib/dac-scan | cut -f1))"
    rm -rf /var/lib/dac-scan
fi
if id dac-scan >/dev/null 2>&1; then userdel dac-scan; fi

if [ -n "$KEY" ]; then
    echo
    echo "노드 설치 완료. 중앙 서버의 화면(서버 → 노드)에서 이 서버의 주소를 넣고, 아래 지문이 같은지 확인하세요."
    /usr/local/bin/dac node
fi
if [ $WEB = 0 ]; then
    [ -n "$KEY" ] || echo "노드 갱신 완료"
    exit 0
fi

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
