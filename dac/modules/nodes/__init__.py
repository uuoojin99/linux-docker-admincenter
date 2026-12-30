"""노드: 다른 서버의 DAC 를 SSH 로 연결한다. 목록과 키는 dac/core/nodes.py 에 있다."""
from flask import Blueprint, render_template

from dac import VERSION
from dac.core import audit, context, nodes, ops
from dac.core.target import LOCAL_TARGET, BrokerError

bp = Blueprint("nodes", __name__)
REPO = "https://github.com/uuoojin99/linux-docker-admincenter.git"


def _logged(action, target, params, fn):
    rec = dict(host=LOCAL_TARGET.name, target=target, params=params, **context.who())
    try:
        res = fn()
    except BrokerError as exc:
        audit.record(action, "denied" if exc.code in ops.DENIED else "failure", message=exc.code, **rec)
        raise
    audit.record(action, "success", **rec)
    return res


@bp.get("/nodes")
def page():
    return render_template("modules/nodes.html", active_module="nodes")


@bp.get("/api/nodes")
def api_list():
    return ops.done(nodes=nodes.load(), version=VERSION,
                    install=f"git clone -b main {REPO} dac-node && sudo sh dac-node/deploy/install.sh --node '{nodes.public_key()}'",
                    update="cd dac-node && git pull && sudo sh deploy/install.sh")


@bp.get("/api/nodes/<name>")
def api_status(name: str):
    """연결 상태. 노드마다 따로 부른다."""
    t = nodes.get(name)
    if t is None:
        raise BrokerError("server_not_found")
    return ops.done(**t.info(), view=t.view())


@bp.post("/api/nodes/scan")
def api_scan():
    d = ops.json_body()
    return ops.done(fingerprint=nodes.scan(d.get("host"), d.get("port")))


@bp.post("/api/nodes")
def api_add():
    d = ops.json_body()
    v = {k: d.get(k) for k in ("name", "host", "port", "fingerprint")}
    return ops.done(**_logged("docker_node.add", str(v["name"])[:64], {k: str(x)[:253] for k, x in v.items()}, lambda: nodes.add(v["name"], v["host"], v["port"], v["fingerprint"])))


@bp.post("/api/nodes/remove")
def api_remove():
    d = ops.json_body()
    name = str(d.get("name"))[:64]
    if d.get("confirm") != name:
        return ops.bad("common.confirm_mismatch")
    _logged("docker_node.remove", name, {}, lambda: nodes.remove(name))
    return ops.done(name=name)
