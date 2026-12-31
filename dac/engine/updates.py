"""새 버전 확인: 쓰고 있는 이미지마다 하루 한 번, 저장소의 같은 태그가 바뀌었는지 묻는다. 내려받지 않는다. 표준 라이브러리만 사용.

더 높은 태그(17 → 18)는 보지 않는다. 직접 만든 이미지와 digest 로 고정한 이미지는 묻지 않는다.
실패하면 조용히 넘기고 다음 날 다시 묻는다. 끄면 저장소에 접속하지 않는다.
"""
import json
import sys
import threading
import time

from . import problems, registry_auth, stack_jobs as sj, transfer
from .container_actions import PROJECT
from .dockerapi import DockerError
from .engine_jobs import _write
from .params import ActionError, image_parts, is_image, only

STATE = "/var/lib/dac-broker/updates.json"
DAY, EVERY, FIRST = 86400, 600, 120   # 초. 켜진 직후에는 다른 일이 먼저다
_lock = threading.Lock()   # 확인하는 스레드와 켜고 끄는 요청이 같은 파일을 쓴다


def load(host):
    """{"enabled", "images": {이름: {"at", "digest", "ok"}}}"""
    try:
        with open(host.path(STATE), encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("enabled"), bool) and isinstance(d.get("images"), dict):
            return d
    except (OSError, ValueError):
        pass
    return {"enabled": True, "images": {}}


def _change(host, fn):
    with _lock:
        d = load(host)
        fn(d)
        _write(host.path(STATE), json.dumps(d), 0o600)


def _key(ref):
    """확인할 수 있는 이름이면 이름:태그, 아니면 None"""
    if not is_image(ref):
        return None
    repo, tag, digest = image_parts(ref)
    return None if digest else f"{repo}:{tag}"


def _digests(host, docker, image_id):
    """이 이미지의 저장소 digest. 이름표가 옮겨 간 뒤에도 알 수 있게 처음 본 것을 기억한다."""
    seen = host.__dict__.setdefault("digests", {})
    if image_id not in seen:
        try:
            got = {d.rsplit("@", 1)[-1] for d in docker.image(image_id).get("RepoDigests") or []}
        except DockerError as e:
            if e.status != 404:
                raise
            got = set()
        if len(seen) > 500:
            seen.clear()
        seen[image_id] = got
    return seen[image_id]


def _built(host, name, cache):
    """DAC 로 만든 묶음에서 직접 빌드하는 서비스들"""
    if name not in cache:
        cache[name] = {n for n, s in ((sj.load_cfg(host, name) or {}).get("services") or {}).items() if "build" in s} if name and sj._name(name) else set()
    return cache[name]


def newer(host, docker, row, ref, state, built):
    """True: 새 버전이 있다, False: 최신이다, None: 모른다. 이름표가 아니라 컨테이너가 쓰는 이미지를 본다."""
    labels, key = row.get("Labels") or {}, _key(ref)
    latest = (state["images"].get(key) or {}).get("digest") if state["enabled"] and key else None
    if not latest or labels.get("com.docker.compose.service") in _built(host, labels.get(PROJECT), built):
        return None
    mine = _digests(host, docker, row.get("ImageID"))
    return latest not in mine and latest != row.get("ImageID") if mine else None


class Checker:
    def __init__(self, host, docker):
        self.host, self.docker = host, docker
        self.stop = threading.Event()

    def start(self):
        threading.Thread(target=self._loop, name="updates", daemon=True).start()

    def _loop(self):
        wait = FIRST
        while not self.stop.wait(wait):
            self.safe_tick(time.time())
            wait = EVERY

    def safe_tick(self, now):
        try:
            transfer.purge(self.host)   # 올리다 만 파일을 치운다
            self.tick(now)
        except Exception as e:  # noqa: BLE001 - 확인하지 못해도 중개 서비스는 계속 일한다
            print(f"dac-broker: 새 버전 확인: {type(e).__name__}", file=sys.stderr, flush=True)

    def _wanted(self):
        rows, built = problems.shown(self.docker.containers()), {}
        facts, out = problems.facts(self.host, self.docker, rows), set()
        for c in rows:
            labels, key = c.get("Labels") or {}, _key((facts.get(c["Id"]) or {}).get("image"))
            if key and labels.get("com.docker.compose.service") not in _built(self.host, labels.get(PROJECT), built) and _digests(self.host, self.docker, c.get("ImageID")):
                out.add(key)
        return out

    def tick(self, now):
        state = load(self.host)
        if not state["enabled"]:
            return
        want = self._wanted()
        if set(state["images"]) - want:
            _change(self.host, lambda d: d.update(images={k: v for k, v in d["images"].items() if k in want}))
        for ref in sorted(want):
            had = state["images"].get(ref) or {}
            if had and 0 <= now - had["at"] < DAY:
                continue
            if self.stop.is_set() or not load(self.host)["enabled"]:   # 그사이 껐다
                return
            try:
                digest = (self.docker.distribution(ref, registry_auth.header(self.host, ref)).get("Descriptor") or {}).get("digest")
            except DockerError:
                digest = None
            got = {"at": now, "digest": digest or had.get("digest"), "ok": bool(digest)}
            _change(self.host, lambda d, ref=ref, got=got: d["images"].update({ref: got}))


def brief(state):
    return {"enabled": state["enabled"], "checked": max((v["at"] for v in state["images"].values()), default=None)}


def update_status(ctx, p):
    only(p, [])
    d = load(ctx.host)
    return {"data": {**brief(d), "images": len(d["images"]), "failed": sum(not v["ok"] for v in d["images"].values())}, "commands": []}


def update_check(ctx, p):
    """하루 한 번 확인을 켜거나 끈다."""
    only(p, ["enabled"])
    on = p.get("enabled")
    if not isinstance(on, bool):
        raise ActionError("invalid_param", "enabled")
    _change(ctx.host, lambda d: d.update(enabled=on))
    return {"data": {"enabled": on}, "commands": []}


ACTIONS = {
    "docker_image.update_status": ("call", update_status, (), True),
    "docker_image.update_check": ("call", update_check, ("enabled",), False),
}
