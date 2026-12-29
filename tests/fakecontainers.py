"""상태가 바뀌는 가짜 도커: 컨테이너 시작·중지·삭제·생성, 이미지. 실제 시스템을 바꾸지 않는다."""
import hashlib
import json
import re

from fakedocker import FakeDocker

SECRET = "s3cr3t-value-123"


def cid(name):
    return hashlib.sha256(name.encode()).hexdigest()


class StatefulDocker(FakeDocker):
    stateful = True

    def __init__(self, path, **kw):
        super().__init__(path, **kw)
        self.containers = {}
        self.fail = {}       # 이름 → (코드, 문구): 바꾸는 요청이 실패한다
        self.volumes = {}
        self.created = []
        self.updated = []
        self.images = {}
        self.registry = {}   # 이름 → digest
        self.pull_lines = [{"status": "Pulling from library/nginx", "id": "1.27"},
                           {"status": "Downloading", "id": "aa", "progressDetail": {"current": 50, "total": 100}},
                           {"status": "Pull complete", "id": "aa"}, {"status": "Status: Downloaded newer image"}]
        self.image("nginx:1.27")

    def image(self, ref, digest="sha256:" + "1" * 64):
        iid = "sha256:" + cid("img" + ref)
        self.images[iid] = {"Id": iid, "RepoTags": [ref], "RepoDigests": [f"{ref.rsplit(':', 1)[0]}@{digest}"], "Size": 1000, "Created": 1}
        self.registry[ref] = digest
        return iid

    def add(self, name, status="running", image="nginx:1.27", host=None, labels=None, mounts=None, ports=None):
        c = {"Id": cid(name), "Name": "/" + name, "Created": "2026-01-01T00:00:00Z", "Path": "/entry", "Args": ["--password=" + SECRET],
             "Image": "sha256:" + cid("img" + image),
             "Config": {"Tty": False, "Image": image, "Env": ["DB_PASSWORD=" + SECRET, "TZ=UTC"], "Labels": labels or {}},
             "HostConfig": {"NetworkMode": "bridge", "RestartPolicy": {"Name": "no"}, **(host or {})},
             "Mounts": mounts or [], "State": {"Status": status, "Running": status in ("running", "paused"), "ExitCode": 0},
             "NetworkSettings": {"Networks": {"bridge": {"IPAddress": "172.17.0.2"}}, "Ports": {}}, "_ports": ports or []}
        self.containers[c["Id"]] = c
        return c["Id"]

    def find(self, ref):
        return next((c for c in self.containers.values() if c["Name"] == "/" + ref or c["Id"].startswith(ref)), None)

    def _set(self, c, status):
        c["State"].update(Status=status, Running=status in ("running", "paused"))
        return 204, None

    def handle(self, method, path, query, body):
        if path == "/containers/json":
            return 200, [{"Id": c["Id"], "Names": [c["Name"]], "Image": c["Config"]["Image"], "ImageID": c["Image"], "Created": 1,
                          "State": c["State"]["Status"], "Status": c.get("_status", "Up"), "Labels": c["Config"]["Labels"],
                          "Ports": c["_ports"]} for c in self.containers.values()]
        if path == "/containers/create":
            if body["Image"] not in [t for i in self.images.values() for t in i["RepoTags"]]:
                return 404, {"message": "No such image"}
            if self.find(query["name"]):
                return 409, {"message": "Conflict"}
            self.created.append(body)
            return 201, {"Id": self.add(query["name"], "created", body["Image"], labels=body["Labels"]), "Warnings": []}
        m = re.match(r"^/containers/([^/]+)(?:/(\w+))?$", path)
        if m and m.group(2) != "logs":
            return self._container(method, m.group(1), m.group(2), query, body)
        m = re.match(r"^/volumes/([^/]+)$", path)
        if m:
            v = self.volumes.get(m.group(1))
            return (200, v) if v else (404, {"message": "no such volume"})
        return self._image(method, path, query)

    def _container(self, method, ref, op, query, body):
        c = self.find(ref)
        if not c:
            return 404, {"message": f"No such container: {ref}"}
        if op == "json":
            return 200, {k: v for k, v in c.items() if not k.startswith("_")}
        name = c["Name"][1:]
        if name in self.fail:
            return self.fail[name][0], {"message": self.fail[name][1]}
        if method == "DELETE":
            del self.containers[c["Id"]]
            return 204, None
        if op == "rename":
            c["Name"] = "/" + query["name"]
            return 204, None
        if op == "update":
            self.updated.append(body)
            return 200, {"Warnings": []}
        now = c["State"]["Status"]
        if op == "start" and now == "running" or op == "stop" and now == "exited":
            return 304, None
        return self._set(c, {"start": "running", "restart": "running", "unpause": "running", "pause": "paused"}.get(op, "exited"))

    def _image(self, method, path, query):
        if path == "/images/json":
            return 200, list(self.images.values())
        if path == "/images/create":
            ref = f"{query['fromImage']}:{query['tag']}"
            if not any("error" in x for x in self.pull_lines):
                self.image(ref)
            return 200, "".join(json.dumps(x) + "\r\n" for x in self.pull_lines).encode()
        m = re.match(r"^/distribution/(.+)/json$", path)
        if m:
            d = self.registry.get(m.group(1))
            return (200, {"Descriptor": {"digest": d}}) if d else (403, {"message": "denied"})
        m = re.match(r"^/images/(.+?)(?:/(json|history|tag))?$", path)
        if not m:
            return None
        img = next((i for i in self.images.values() if m.group(1) in (i["Id"], *i["RepoTags"])), None)
        if not img:
            return 404, {"message": "No such image"}
        if m.group(2) == "json":
            return 200, {**img, "Architecture": "amd64", "Os": "linux", "Created": "2026-01-01T00:00:00Z"}
        if m.group(2) == "history":
            return 200, [{"CreatedBy": f"ENV TOKEN={SECRET}", "Size": 5, "Created": 1}]
        if m.group(2) == "tag":
            img["RepoTags"].append(f"{query['repo']}:{query['tag']}")
            return 201, None
        if any(c["Image"] == img["Id"] for c in self.containers.values()):
            return 409, {"message": "conflict: image is being used"}
        del self.images[img["Id"]]
        return 200, []
