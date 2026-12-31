"""로그를 글 파일로 내려받기. 중개 서비스가 주는 대로 이어서 보내고 메모리에 쌓지 않는다."""
from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import quote

from . import context, download, ops
from .i18n import t
from .target import BrokerError

LINES = 100_000   # 컨테이너마다


def response(params: dict, name: str):
    download.hold()
    try:
        call = context.target().stream("docker_log.read", {**params, "tail": LINES, "follow": False}, actor=ops.actor(), idle=60)
        events = call.events()
        first = next((e for e in events if e), None)   # 오류는 파일이 아니라 화면에 보인다
        if not first or first.get("event") != "start":
            call.close()
            raise BrokerError((first or {}).get("code") or "broker_unavailable", (first or {}).get("detail"))
    except BaseException:
        download.free()
        raise
    cut = t("logs.cut")

    def body():
        done = False
        try:
            out, size = [], 0
            for ev in events:
                if ev and ev.get("event") == "line":
                    at = datetime.fromtimestamp(ev["at"] / 1000, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
                    out.append(f"{at} {ev['name'] + ' | ' if ev.get('name') else ''}{ev['line']}\n")
                    size += len(out[-1])
                    if size > 65536:
                        yield "".join(out).encode("utf-8", "replace")
                        out, size = [], 0
                done = done or bool(ev) and ev.get("event") == "end"
            yield ("".join(out) + ("" if done else f"--- {cut}\n")).encode("utf-8", "replace")
        finally:
            call.close()

    file = f"{name}-{datetime.now():%Y%m%d-%H%M%S}.log"
    return download.Held(body(), mimetype="application/octet-stream", headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(file, safe='')}"})
