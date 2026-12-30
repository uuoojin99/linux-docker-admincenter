#!/bin/sh
# DAC 제거: sudo dac uninstall [--purge]
#
#  기본    : 서비스, /opt/dac, dac 명령, /etc/default/dac-web 삭제.
#            취약점 검사 프로그램과 자료(/var/lib/dac-scan)도 지운다. 다시 받을 수 있다.
#            중앙 서버가 접속하던 계정(dac-node)과 키도 지운다.
#            데이터(/var/lib/dac: 관리자 계정·작업 기록), /etc/dac, dac 계정은 남긴다 → 다시 설치하면 이어서 씀
#  --purge : + /var/lib/dac, /var/lib/dac-broker, /etc/dac, dac 계정 삭제
#  도커, 컨테이너, 볼륨, /srv/dac (서비스 파일) 는 어떤 경우에도 지우지 않는다.
set -eu

PURGE=0
case "${1:-}" in
    "") ;;
    --purge) PURGE=1 ;;
    *) echo "사용법: sudo dac uninstall [--purge]" >&2; exit 1 ;;
esac
[ "$(id -u)" = 0 ] || { echo "root 권한이 필요합니다: sudo dac uninstall" >&2; exit 1; }

if [ $PURGE = 1 ] && [ -t 0 ]; then
    printf "관리자 계정과 작업 기록을 모두 지웁니다. 계속하려면 dac 를 입력하세요: "
    read -r answer
    [ "$answer" = dac ] || { echo "취소했습니다."; exit 1; }
fi

systemctl disable --now dac-schedule.timer dac-web.service dac-job.path dac-broker.service 2>/dev/null || true
rm -f /etc/systemd/system/dac-web.service /etc/systemd/system/dac-broker.service \
    /etc/systemd/system/dac-job.service /etc/systemd/system/dac-job.path \
    /etc/systemd/system/dac-schedule.service /etc/systemd/system/dac-schedule.timer /etc/default/dac-web
systemctl daemon-reload
rm -f /usr/local/bin/dac
# 중앙 서버의 접속을 끊고 노드 계정을 지운다
if id dac-node >/dev/null 2>&1; then pkill -u dac-node || true; userdel dac-node; fi
rm -rf /var/lib/dac-node /etc/dac/node-readonly
rm -rf /opt/dac /opt/dac.old /opt/dac.new
rm -rf /var/lib/dac-scan   # 다시 받을 수 있는 취약점 검사 프로그램과 자료 (약 4GB)
if id dac-scan >/dev/null 2>&1; then userdel dac-scan; fi

if [ $PURGE = 1 ]; then
    rm -rf /var/lib/dac /var/lib/dac-broker /etc/dac
    if id dac >/dev/null 2>&1; then userdel dac; fi
    echo "관리자 계정, 작업 기록, dac 계정을 지웠습니다."
else
    echo "데이터(/var/lib/dac)와 dac 계정은 남겼습니다. 모두 지우려면 다시 설치한 뒤: sudo dac uninstall --purge"
fi
rmdir /srv/dac/stacks /srv/dac 2>/dev/null || true
[ ! -d /srv/dac ] || echo "서비스 파일 /srv/dac 는 남겼습니다."
echo "DAC 제거 완료. 도커와 컨테이너는 그대로입니다."
