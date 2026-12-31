"""중개 서비스가 준비한 파일을 조각으로 받아 브라우저에 이어서 보낸다. 통째로 메모리에 올리지 않는다."""
from __future__ import annotations

import base64
import contextlib
import threading
from urllib.parse import quote

from flask import Response

from . import context, ops
from .target import BrokerError

MAX = 3   # 웹의 스레드(32개)를 다 쓰지 않게
_slots = threading.BoundedSemaphore(MAX)


def hold() -> None:
    if not _slots.acquire(blocking=False):
        raise BrokerError("transfer_busy")


free = _slots.release


class Held(Response):
    """한 번도 보내지 않고 버려져도 자리를 돌려준다."""
    _held = True

    def close(self):
        if self._held:
            self._held = False
            _slots.release()
        super().close()


def response(tid: str) -> Response:
    hold()
    try:
        tgt, who = context.target(), ops.actor()   # 보내는 동안에는 요청 맥락이 없다
        first = ops.guarded("docker_transfer.read", {"id": tid, "offset": 0}, tgt, who)["data"]
    except BaseException:
        _slots.release()
        raise

    def body():
        data = base64.b64decode(first["data"])
        sent = len(data)
        try:
            yield data
            while sent < first["size"]:
                data = base64.b64decode(ops.guarded("docker_transfer.read", {"id": tid, "offset": sent}, tgt, who)["data"]["data"])
                sent += len(data)
                yield data
        finally:
            if sent < first["size"]:   # 받다가 그만두었다
                with contextlib.suppress(BrokerError):
                    ops.guarded("docker_transfer.cancel", {"id": tid}, tgt, who)

    # 브라우저가 화면으로 열지 않고 늘 저장하게 한다. 볼륨의 HTML 이 DAC 의 주소에서 실행되면 안 된다
    return Held(body(), mimetype="application/octet-stream", headers={"Content-Length": str(first["size"]), "Content-Disposition": f"attachment; filename*=UTF-8''{quote(first['file'], safe='')}"})
