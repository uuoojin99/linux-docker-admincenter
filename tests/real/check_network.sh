#!/bin/sh
# 컨테이너에서 인터넷이 되는지 확인한다. 설정은 바꾸지 않는다. 약 1분.
#   sudo sh tests/real/check_network.sh | tee /tmp/dacverify-net.txt
# 결과에는 서버의 내부 주소가 들어 있으므로 공개된 곳에 올리지 않는다.
[ "$(id -u)" = 0 ] || { echo "sudo 로 실행하세요"; exit 1; }
PATH=/usr/sbin:/usr/bin:/sbin:/bin
cd "$(dirname "$0")/../.." || exit 1
IMG=$(sed -n 's/^ *image: \(redis:.*\)$/\1/p' templates_catalog/db-redis/compose.yaml)
NS=$(sed -n 's/^nameserver \([0-9.]*\)$/\1/p' /run/systemd/resolve/resolv.conf | head -1)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
try() {   # 이름, 도커 옵션, 컨테이너 안에서 할 일. 끝나면 컨테이너는 바로 지워진다
    if timeout -k 5 40 docker run --rm --name "dacverify-net-$1" --cap-drop ALL --security-opt no-new-privileges --user 65534 $2 --entrypoint sh "$IMG" -c "$3" >"$T/$1" 2>&1
    then echo "됨    $1"; else echo "안 됨 $1"; sed 's/^/        /' "$T/$1" | tail -4; fi
}
docker pull -q "$IMG" >/dev/null || echo "이미지를 받지 못함"
echo "== 컨테이너에서"
try gateway-dns "" "nslookup pypi.org $NS" &
try public-dns "" "nslookup pypi.org 1.1.1.1" &
try tcp-by-ip "" "nc -z -w 8 1.1.1.1 443" &
wait
echo "== 전달 규칙"
iptables -V
iptables -S FORWARD; for c in DOCKER-USER DOCKER-FORWARD DOCKER-ISOLATION-STAGE-1 ts-forward ufw-before-forward ufw-user-forward; do iptables -S "$c" 2>/dev/null; done
echo "== 주소 변환"
iptables -t nat -S POSTROUTING; iptables -t nat -S ts-postrouting 2>/dev/null
echo "== 다른 규칙 묶음"
nft list tables 2>/dev/null
iptables-legacy -S FORWARD 2>/dev/null
echo "== 규칙별로 지나간 양"
iptables -L FORWARD -v -n
