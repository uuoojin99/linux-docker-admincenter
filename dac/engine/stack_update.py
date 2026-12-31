"""묶음 업데이트 (root 실행기): 같은 태그의 새 이미지로 바꾼다. 표준 라이브러리만 사용.

받기 → 멈추고 백업 → 바뀐 것만 다시 만들기 → 정상인지 확인. 실패하면 이전 이미지와 데이터로 되돌린다.
받기를 먼저 하므로 여기서 실패하면 아무것도 멈추지 않는다. 이전 이미지는 ID 로 기억하고, 끝날 때까지 지우지 못하게 한다.
"""
import contextlib
import json
import os

from . import stack_backup as sb, stack_jobs as sj
from .engine_jobs import _need_space, _write
from .jobs import JobError

HOLD = "/var/lib/dac-broker/update-hold.json"
SPEC = {"docker_stack.upgrade": {"name": sj._name}}


@contextlib.contextmanager
def hold(host, ids):
    path = host.path(HOLD)
    _write(path, json.dumps(sorted(ids)), 0o600)
    try:
        yield
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)


def held(ctx, image_id):
    """업데이트가 되돌릴 때 쓸 이미지인가. 서버가 꺼져 남은 기록은 일하는 실행기가 없으면 보지 않는다."""
    try:
        with open(ctx.host.path(HOLD), encoding="utf-8") as f:
            ids = json.load(f)
    except (OSError, ValueError):
        return False
    lock = ctx.jobs.running_lock(wait=False) if ctx.jobs else None
    if lock:
        lock.close()
        return False
    return image_id in ids


def update(host, params, p):
    name = params["name"]
    meta = sj._active(host, name)
    if meta["status"] != "ready":
        raise JobError("stack_not_ready")
    cfg = sj.load_cfg(host, name)
    refs = {n: s["image"] for n, s in cfg["services"].items() if "build" not in s and s.get("image") and "@" not in s["image"]}
    if not refs:
        raise JobError("nothing_to_update")
    _need_space(host)
    old, was, before = sj.images_used(host, name), sb._running(host, name), sj.image_ids(host, refs.values())
    with hold(host, {*old.values(), *before.values()}):
        p.step("pull")
        try:
            sj._compose(host, p, name, ["pull", "--ignore-buildable", "--policy", "always", *sorted(refs)], "pull_failed")
        except BaseException:   # 몇 개만 받았을 수 있다
            sj._retag(host, before)
            raise
        now = sj.image_ids(host, refs.values())
        changed = sorted(n for n, ref in refs.items() if old.get(n) and now.get(ref) and old[n] != now[ref])
        if not changed:
            return {"name": name, "applied": "none", "updated": []}
        what = {n: refs[n] for n in changed}
        try:
            with sb.undoable(host, p, name, "before_update", "update_undone"):
                p.step("up")
                sj._up(host, p, name)
                sj._settle(host, name)
        except JobError as e:
            if e.code in ("update_undone", "undo_failed"):
                sj.note(host, name, p.who, "update", e.code, images=what)
            raise
        finally:
            if not was:   # 꺼 둔 것은 확인만 하고 다시 끈다
                sj._compose(host, p, name, ["stop"], None, 300)
    sj.note(host, name, p.who, "update", "updated", images=what)
    return {"name": name, "applied": "updated", "updated": changed}


JOBS = {"docker_stack.upgrade": update}
