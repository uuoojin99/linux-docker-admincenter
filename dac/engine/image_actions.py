"""이미지 작업. 받기는 오래 걸려서 작업 실행기(jobs.py)가 한다. 표준 라이브러리만 사용."""
import re
import time

from . import registry_auth
from .dockerapi import DockerError
from .engine_jobs import _need_space
from .jobs import JobError
from .params import IMAGE_ID_RE, ActionError, image_parts, is_image, only

MASK_RE = re.compile(r"""(\b\w+)=("[^"]*"|'[^']*'|\S+)""")


def _ref(p, key="image"):
    v = p.get(key)
    if not (is_image(v) or isinstance(v, str) and IMAGE_ID_RE.fullmatch(v)):
        raise ActionError("invalid_param", key)
    return v


def _get(ctx, ref):
    try:
        return ctx.docker.image(ref)
    except DockerError as e:
        if e.status == 404:
            raise ActionError("image_not_found", ref) from None
        raise


def _tags(img):
    return [t for t in img.get("RepoTags") or [] if t != "<none>:<none>"]


def image_list(ctx, p):
    only(p, [])
    used = {}
    for c in ctx.docker.containers(all=True):
        used.setdefault(c.get("ImageID"), []).append((c.get("Names") or ["?"])[0].lstrip("/"))
    rows = [{"id": i["Id"], "tags": sorted(_tags(i)), "size": i.get("Size"), "created": i.get("Created"),
             "used_by": sorted(used.get(i["Id"], []))} for i in ctx.docker.images()]
    return {"data": rows, "commands": ["docker images"]}


def image_inspect(ctx, p):
    only(p, ["image"])
    ref = _ref(p)
    img = _get(ctx, ref)
    # 만든 명령에는 ENV·ARG 값이 들어 있을 수 있어 값은 가린다
    layers = [{"command": MASK_RE.sub(r"\1=***", h.get("CreatedBy") or "")[:300], "size": h.get("Size")}
              for h in ctx.docker.image_history(img["Id"])]
    return {"data": {"id": img["Id"], "tags": sorted(_tags(img)), "size": img.get("Size"), "created": img.get("Created"),
                     "platform": f"{img.get('Os')}/{img.get('Architecture')}", "layers": layers},
            "commands": [f"docker image inspect {ref}", f"docker history {ref}"]}


def image_hints(ctx, p):
    """만들기의 기본값: 이미지가 여는 포트와 데이터를 두는 폴더. 이 서버에 없는 이미지면 found 가 False"""
    only(p, ["image"])
    try:
        cfg = ctx.docker.image(_ref(p)).get("Config") or {}
    except DockerError as e:
        if e.status != 404:
            raise
        return {"data": {"found": False, "ports": [], "volumes": []}, "commands": []}
    ports = [k.split("/") for k in cfg.get("ExposedPorts") or {}]
    return {"data": {"found": True, "ports": sorted(int(a) for a, proto in ports if proto == "tcp" and a.isdigit()), "volumes": sorted(cfg.get("Volumes") or {})}, "commands": []}


def image_check_update(ctx, p):
    """저장소의 같은 태그가 지금 것과 다른가. 내려받지는 않는다."""
    only(p, ["image"])
    ref = p.get("image")
    if not is_image(ref):
        raise ActionError("invalid_param", "image")
    repo, tag, digest = image_parts(ref)
    mine = {d.rsplit("@", 1)[-1] for d in _get(ctx, ref).get("RepoDigests") or []}
    if digest or not mine:   # 고정한 버전이거나 이 서버에서 만든 것
        return {"data": {"update": None}, "commands": []}
    try:
        latest = (ctx.docker.distribution(f"{repo}:{tag}", registry_auth.header(ctx.host, repo)).get("Descriptor") or {}).get("digest")
    except DockerError as e:
        if e.status:
            raise ActionError(registry_auth.why(e.message, "registry_error"), e.message[:300]) from None
        raise
    return {"data": {"update": latest not in mine if latest else None}, "commands": [f"docker buildx imagetools inspect {repo}:{tag}"]}


def image_tag(ctx, p):
    only(p, ["image", "tag"])
    ref, new = _ref(p), p.get("tag")
    if not is_image(new) or "@" in new:
        raise ActionError("invalid_param", "tag")
    img = _get(ctx, ref)
    repo, tag, _ = image_parts(new)
    try:
        if ctx.docker.image(f"{repo}:{tag}")["Id"] != img["Id"]:   # 다른 이미지의 이름을 빼앗지 않는다
            raise ActionError("image_tag_exists", f"{repo}:{tag}")
    except DockerError as e:
        if e.status != 404:
            raise
    ctx.docker.image_tag(img["Id"], repo, tag)
    return {"data": {"name": f"{repo}:{tag}"}, "commands": [f"docker tag {ref} {repo}:{tag}"]}


def image_remove(ctx, p):
    only(p, ["image", "confirm"])
    ref = _ref(p)
    if p.get("confirm") != ref:
        raise ActionError("invalid_param", "confirm")
    from .stack_update import held   # stack_jobs 를 거쳐 서로 부른다
    if held(ctx, _get(ctx, ref)["Id"]):
        raise ActionError("image_in_use", "docker_stack.upgrade")
    try:
        ctx.docker.image_delete(ref)
    except DockerError as e:
        code = {404: "image_not_found", 409: "image_in_use"}.get(e.status)
        if code:
            raise ActionError(code, e.message[:300]) from None
        raise
    return {"data": {"name": ref}, "commands": [f"docker rmi {ref}"]}


ACTIONS = {
    "docker_image.list": ("call", image_list, (), True),
    "docker_image.inspect": ("call", image_inspect, ("image",), True),
    "docker_image.hints": ("call", image_hints, ("image",), True),
    "docker_image.check_update": ("call", image_check_update, ("image",), True),
    "docker_image.tag": ("call", image_tag, ("image", "tag"), False),
    "docker_image.remove": ("call", image_remove, ("image",), False),
}


# ---------------- 받기 (실행기 안에서) ----------------
def pull(host, params, p):
    repo, tag, digest = image_parts(params["image"])
    ref = f"{repo}@{digest}" if digest else f"{repo}:{tag}"
    _need_space(host)
    p.step("pull")
    p.log(f"$ docker pull {ref}")
    size, last = {}, 0
    try:
        for ev in host.docker.pull(f"{repo}@{digest}" if digest else repo, "" if digest else tag, registry_auth.header(host, repo)):
            if ev.get("error"):
                raise JobError(registry_auth.why(str(ev["error"]), "pull_failed"), str(ev["error"])[:1000])
            layer, status, d = ev.get("id"), ev.get("status") or "", ev.get("progressDetail") or {}
            if d.get("total") and status == "Downloading":
                size[layer] = (d.get("current", 0), d["total"])
            elif status in ("Download complete", "Pull complete") and layer in size:
                size[layer] = (size[layer][1],) * 2
            if not d:   # 진행 막대는 percent 로만 보내고 기록에는 단계만 남긴다
                p.log(f"{layer}: {status}" if layer else status)
            if size and time.monotonic() - last > 1:
                last = time.monotonic()
                p.percent(min(99, 100 * sum(c for c, _ in size.values()) // sum(t for _, t in size.values())))
    except DockerError as e:
        raise JobError(registry_auth.why(e.message, "pull_failed"), e.message[:1000]) from None
    p.percent(100)
    return {"image": ref}


SPEC = {"docker_image.pull": {"image": is_image}}
JOBS = {"docker_image.pull": pull}
