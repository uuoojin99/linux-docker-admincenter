"""실시간 화면(SSE): 중개 서비스의 스트림 작업을 브라우저로 흘려보낸다.

연결 하나가 waitress 스레드 하나를 차지하므로 동시에 12개까지만 연다. 10분마다 끊어 브라우저가 다시 접속하게 한다
(그때 로그인을 다시 확인하므로, 로그아웃시킨 기기가 계속 보지 못한다).
"""
from __future__ import annotations

import json
import threading
import time

from flask import Response

from . import broker_client, ops
from .target import BrokerError

MAX_STREAMS = 12
HEARTBEAT = 15
MAX_AGE = 600
_slots = threading.BoundedSemaphore(MAX_STREAMS)


def stream(action: str, params: dict) -> Response:
    if not _slots.acquire(blocking=False):
        raise BrokerError("too_many_streams")
    try:
        call = broker_client.StreamCall(action, params, actor=ops.actor(), idle=HEARTBEAT)
    except (broker_client.BrokerUnavailable, OSError) as exc:
        _slots.release()
        raise BrokerError("broker_unavailable", str(exc)) from None

    def gen():
        end = time.monotonic() + MAX_AGE
        try:
            yield "retry: 3000\n\n"
            for ev in call.events():
                if ev is None:
                    yield ": ping\n\n"   # 끊긴 브라우저를 알아채기 위한 빈 줄
                else:
                    if ev.get("code"):
                        ev["error"] = texts.get(ev["code"], ev["code"])
                    yield "data: " + json.dumps(ev, ensure_ascii=False) + "\n\n"
                if time.monotonic() > end:
                    return
            yield 'data: {"event": "closed"}\n\n'
        finally:
            call.close()
            resp.release()

    # 응답을 보내기 시작한 뒤에는 요청 맥락(언어)이 없으므로 오류 문구를 미리 만든다
    texts = {c: ops.error_text(c) for c in (*ops.STATUS, "docker_error", "internal_error")}
    resp = _StreamResponse(gen(), mimetype="text/event-stream", headers={"X-Accel-Buffering": "no"})
    resp.call = call
    return resp


class _StreamResponse(Response):
    """gen() 이 한 번도 실행되지 않고 버려져도 자리를 돌려준다."""
    call = None
    _released = False

    def release(self):
        if not self._released:
            self._released = True
            _slots.release()

    def close(self):
        super().close()
        self.call.close()
        self.release()
