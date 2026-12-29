"""감사 기록 화면의 검색 조건 해석."""
from __future__ import annotations

import re
from datetime import datetime

from dac.core import audit

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
FILTER_KEYS = ("user", "module", "action", "result", "interface", "host", "channel", "q")


def parse_filters(args) -> dict:
    """요청 인자 → audit.matches 필터. since/until 은 YYYY-MM-DD(로컬, until 은 그날 끝까지) 또는 days=N."""
    f: dict = {}
    for k in FILTER_KEYS:
        v = (args.get(k) or "").strip()
        if v:
            if len(v) > 200:
                raise ValueError("audit.invalid_filter")
            f[k] = v
    if f.get("result") and f["result"] not in audit.RESULTS:
        raise ValueError("audit.invalid_filter")
    days = args.get("days")
    if days:
        if not str(days).isdigit() or not 0 < int(days) <= 3660:
            raise ValueError("audit.invalid_filter")
        today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        f["since"] = today.timestamp() - (int(days) - 1) * 86400
    for k in ("since", "until"):
        v = (args.get(k) or "").strip()
        if not v:
            continue
        if not DATE_RE.match(v):
            raise ValueError("audit.invalid_date")
        try:
            ts = datetime.strptime(v, "%Y-%m-%d").timestamp()
        except ValueError:
            raise ValueError("audit.invalid_date") from None
        f[k] = ts + (86400 if k == "until" else 0)
    if f.get("since") is not None and f.get("until") is not None and f["since"] >= f["until"]:
        raise ValueError("audit.invalid_range")
    return f
