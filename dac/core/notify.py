"""밖으로 보내는 알림. 모든 서버의 알림을 모아 웹훅 하나로 보낸다.

중개 서비스는 네트워크를 쓸 수 없으므로 웹이 보낸다. 1분마다 서버마다 지금 알림을 읽고, 생긴 것과 풀린 것을 한 번씩만 보낸다.

  DAC_HOME/notify.json        {kind, url, lang}. url 은 비밀값이다. 화면에는 앞부분만 보이고, 기록과 오류에 넣지 않는다
  DAC_HOME/notify_state.json  받는 쪽이 아는 알림. 보낸 뒤에만 바꾸므로 보내지 못하면 다음에 다시 보내고, DAC 를 다시 켜도 또 보내지 않는다
"""
from __future__ import annotations

import http.client
import ipaddress
import json
import re
import socket
import ssl
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

from dac.engine.metrics import COUNTED
from dac.engine.problems import level

from . import i18n, nodes
from .config import dac_home, write_private
from .target import LOCAL_TARGET, BrokerError

KINDS = ("slack", "discord", "json")
EVERY, TIMEOUT, MAX_WAIT = 60, 10, 1800
LOST = "lost"          # 노드에 연결되지 않음
LOST_AFTER = 3         # 잠깐 끊긴 것은 알리지 않는다
SHOWN = 15             # 한 번에 적는 줄 수
HOST_RE = re.compile(r"(?=.{4,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}")
HIDDEN = [ipaddress.ip_network(n) for n in ("64:ff9b::/96", "64:ff9b:1::/48", "2002::/16", "2001::/32", "::/96")]   # IPv4 주소를 감싼 IPv6
_lock = threading.Lock()


class NotifyError(BrokerError):
    """화면에는 broker.notify_* 문구로 보인다. 주소나 응답 내용은 넣지 않는다."""


# ---------------- 설정 ----------------
def _path(name="notify.json"):
    return dac_home() / name


def _read(name):
    try:
        return json.loads(_path(name).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def parse(url) -> tuple[str, int, str]:
    """(호스트, 포트, 경로). https 와 도메인 이름만 받는다."""
    if not isinstance(url, str) or not 10 < len(url) <= 2000 or not url.isascii() or re.search(r"[\s\x00-\x1f\x7f\\]", url):
        raise NotifyError("notify_url")
    try:
        u = urlsplit(url)
        port = u.port or 443
    except ValueError:
        raise NotifyError("notify_url") from None
    if u.scheme != "https" or u.username is not None or u.password is not None or u.fragment or not u.hostname or not HOST_RE.fullmatch(u.hostname.lower()):
        raise NotifyError("notify_url")
    return u.hostname.lower(), port, (u.path or "/") + (f"?{u.query}" if u.query else "")


def shown(url) -> str:
    return f"https://{urlsplit(url).hostname}/…"


def settings() -> dict:
    """화면에 보일 것. 주소는 앞부분만."""
    s, st = _read("notify.json"), _read("notify_state.json")
    return {"on": bool(s), "kind": s.get("kind"), "url": shown(s["url"]) if s else None, "sent": st.get("sent"), "failed": st.get("failed") if s else None}


def save(kind, url, lang) -> None:
    """url 이 비어 있으면 저장한 주소를 그대로 쓴다."""
    kind, url = _given(kind, url)
    resolve(parse(url)[0], parse(url)[1])
    with _lock:
        same = _read("notify.json").get("url") == url
        write_private(_path(), json.dumps({"kind": kind, "url": url, "lang": lang}))
        if not same:   # 받는 곳이 바뀌면 지금 있는 알림부터 다시 알린다
            write_private(_path("notify_state.json"), "{}")


def _given(kind, url):
    if kind not in KINDS:
        raise NotifyError("invalid_param", "kind")
    url = url or _read("notify.json").get("url")
    parse(url)
    return kind, url


def remove() -> None:
    with _lock:
        for n in ("notify.json", "notify_state.json"):
            _path(n).unlink(missing_ok=True)


def test(kind, url, lang) -> None:
    kind, url = _given(kind, url)
    send(kind, url, _body(kind, i18n.t("notify.test_text", lang), []))


# ---------------- 보내기 ----------------
def _public(ip) -> bool:
    a = ipaddress.ip_address(ip)
    a = getattr(a, "ipv4_mapped", None) or a
    return a.is_global and not a.is_multicast and not any(a.version == n.version and a in n for n in HIDDEN)


def resolve(host, port) -> str:
    """접속할 주소. 하나라도 내부 주소면 거부한다. 확인한 바로 그 주소에 접속해야 그사이 바뀐 이름에 속지 않는다."""
    try:
        got = [r[4][0] for r in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]
    except (OSError, UnicodeError):
        raise NotifyError("notify_dns") from None
    if not got or not all(_public(ip.split("%")[0]) for ip in got):
        raise NotifyError("notify_internal")
    return sorted(got, key=lambda ip: ":" in ip)[0]   # IPv6 가 막힌 서버가 많아 IPv4 를 먼저


class _Conn(http.client.HTTPSConnection):
    def __init__(self, host, port, ip):
        super().__init__(host, port, timeout=TIMEOUT, context=ssl.create_default_context())
        self.ip = ip

    def connect(self):
        self.sock = self._context.wrap_socket(socket.create_connection((self.ip, self.port), self.timeout), server_hostname=self.host)


def send(kind, url, body) -> None:
    host, port, path = parse(url)
    conn = _Conn(host, port, resolve(host, port))
    try:
        conn.request("POST", path, json.dumps(body, ensure_ascii=False).encode(), {"Content-Type": "application/json; charset=utf-8", "User-Agent": "docker-admincenter"})
        status = conn.getresponse().status   # 응답 내용은 읽지 않는다. 넘기는 주소(3xx)도 따라가지 않는다
    except (OSError, http.client.HTTPException, ValueError):
        raise NotifyError("notify_connect") from None
    finally:
        conn.close()
    if not 200 <= status < 300:
        raise NotifyError("notify_refused", str(status))


# ---------------- 글 ----------------
def _title(code, lang):
    if code == LOST:
        return i18n.t("notify.lost", lang)
    for key in (f"alert.{code}.title", f"problem.{code}"):
        text = i18n.t(key, lang)
        if text != key:
            return text.replace(" ({code})", "")
    return code


def _line(e, lang):
    mark = "✅" if e["state"] == "resolved" else "🔴" if e["level"] == "bad" else "🟡"
    where = f"{e['server']} · {e['name']}" if e["name"] else e["server"]
    return f"{mark} [{where}] {_title(e['code'], lang)}" + (f" — {i18n.t('notify.resolved', lang)}" if e["state"] == "resolved" else "")


def _body(kind, text, events):
    if kind == "slack":   # <!channel> 같은 부르기가 되지 않게
        return {"text": text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")}
    if kind == "discord":
        return {"content": text[:1900], "allowed_mentions": {"parse": []}}
    return {"source": "docker-admincenter", "text": text, "events": events}


def message(kind, events, lang):
    lines = [_line(e, lang) for e in events[:SHOWN]]
    if len(events) > SHOWN:
        lines.append(i18n.t("notify.more", lang, n=len(events) - SHOWN))
    return _body(kind, "\n".join(["DAC", *lines]), [{**e, "title": _title(e["code"], lang)} for e in events])


# ---------------- 살펴보기 ----------------
def _name(v):
    return re.sub(r"[^\w.@ -]", "", str(v or ""))[:128]   # 노드가 보낸 글을 그대로 옮기지 않는다


class Watcher:
    def __init__(self):
        self.misses: dict[str, int] = {}
        self.wait, self.next = EVERY, 0.0
        self.stop = threading.Event()

    def start(self):
        threading.Thread(target=self._loop, name="notify", daemon=True).start()

    def _loop(self):
        while not self.stop.wait(EVERY):
            try:
                self.tick(time.time())
            except Exception as exc:  # noqa: BLE001 - 알림이 안 되어도 다른 기능은 계속한다
                print(f"[DAC] notify: {type(exc).__name__}", file=sys.stderr, flush=True)

    def _ask(self, tgt):
        """서버의 지금 알림 {코드|이름: 시작된 때}. 읽지 못하면 None."""
        try:
            rows = tgt.call("docker_metric.now", {}, actor={"user": None, "source": "notify"}, timeout=20)["data"]["alerts"]
            return {f"{a['code']}|{_name(a['name'])}": int(a["started"] or 0) for a in rows if not a["ended"] and not a.get("acked") and a["code"] in COUNTED}
        except (BrokerError, KeyError, TypeError, ValueError, OSError):
            return None

    def now(self, told):
        """{서버|코드|이름: 시작된 때}. 읽지 못한 서버는 전에 알던 것을 그대로 둔다. 확인했음으로 표시한 것은 알린 것이 있을 때만 이어 간다."""
        servers = {LOCAL_TARGET.name: LOCAL_TARGET, **{n: nodes.get(n) for n in nodes.names()}}
        with ThreadPoolExecutor(max_workers=8) as pool:
            got = dict(zip(servers, pool.map(self._ask, servers.values())))
        out = {}
        for server, alerts in got.items():
            self.misses[server] = 0 if alerts is not None else self.misses.get(server, 0) + 1
            if alerts is None:
                out.update({k: v for k, v in told.items() if k.startswith(server + "|")})
                if server != LOCAL_TARGET.name and self.misses[server] >= LOST_AFTER:
                    out.setdefault(f"{server}|{LOST}|", int(time.time()))
            else:
                out.update({f"{server}|{k}": v for k, v in alerts.items()})
        return out

    def tick(self, now):
        conf = _read("notify.json")
        if not conf or now < self.next:
            return
        state = _read("notify_state.json")
        told = state.get("told", {})
        cur = self.now(told)
        event = lambda k, state, since: dict(zip(("server", "code", "name"), k.split("|", 2)), state=state, since=since, level="bad" if f"|{LOST}|" in k else level(k.split("|")[1]))   # noqa: E731
        # 같은 알림이 풀렸다가 다시 생긴 것은 시작된 때가 다르다
        new = [event(k, "firing", v) for k, v in sorted(cur.items(), key=lambda x: x[1]) if told.get(k) != v]
        again = {(e["server"], e["name"]) for e in new}
        gone = [event(k, "resolved", v) for k, v in told.items() if k not in cur]
        events = new + [e for e in gone if (e["server"], e["name"]) not in again and e["server"] in {LOCAL_TARGET.name, *nodes.names()}]   # 같은 것의 문제가 바뀌었으면 새 문제만 알린다
        try:
            if events:
                send(conf["kind"], conf["url"], message(conf["kind"], events, conf.get("lang")))
        except BrokerError as exc:
            self.wait = min(self.wait * 2, MAX_WAIT)
            self.next = now + self.wait
            state["failed"] = {"at": now, "code": exc.code, "detail": exc.detail}
        else:
            self.wait, self.next = EVERY, 0.0
            if events:
                state["sent"] = now
            state.update(told=cur, failed=None)
        with _lock:
            if _read("notify.json").get("url") == conf["url"]:   # 그사이 바꾸거나 껐으면 남기지 않는다
                write_private(_path("notify_state.json"), json.dumps(state))
