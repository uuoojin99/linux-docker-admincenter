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
        self.networks = {}
        self.cache = 500
        for n, sub in (("bridge", "172.17.0.0/16"), ("host", None), ("none", None)):
            self.network(n, sub, driver={"none": "null"}.get(n, n))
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

    def release(self, ref, n):
        """저장소에 같은 태그의 새 이미지가 올라왔다. 아직 받지 않았다."""
        self.registry[ref] = "sha256:" + cid(f"digest{ref}{n}")

    def pull(self, ref):
        """저장소의 것을 받아 이름표를 옮긴다. 이미 있으면 그대로다."""
        digest = self.registry.get(ref) or "sha256:" + "1" * 64
        iid = "sha256:" + (cid("img" + ref) if digest == "sha256:" + "1" * 64 else cid("img" + ref + digest))
        for i in self.images.values():
            if ref in i["RepoTags"]:
                i["RepoTags"].remove(ref)
        self.images.setdefault(iid, {"Id": iid, "RepoTags": [], "RepoDigests": [f"{ref.rsplit(':', 1)[0]}@{digest}"], "Size": 1000, "Created": 1})["RepoTags"].append(ref)
        self.registry[ref] = digest
        return iid

    def shown_image(self, c):
        """이름표가 다른 이미지로 옮겨 갔으면 docker ps 는 이름 대신 ID 를 보인다."""
        ref = c["Config"]["Image"]
        return c["Image"] if any(ref in i["RepoTags"] and i["Id"] != c["Image"] for i in self.images.values()) else ref

    def add(self, name, status="running", image="nginx:1.27", host=None, labels=None, mounts=None, ports=None):
        c = {"Id": cid(name), "Name": "/" + name, "Created": "2026-01-01T00:00:00Z", "Path": "/entry", "Args": ["--password=" + SECRET],
             "Image": "sha256:" + cid("img" + image),
             "Config": {"Tty": False, "Image": image, "Env": ["DB_PASSWORD=" + SECRET, "TZ=UTC"], "Labels": labels or {}},
             "HostConfig": {"NetworkMode": "bridge", "RestartPolicy": {"Name": "no"}, **(host or {})},
             "Mounts": mounts or [], "State": {"Status": status, "Running": status in ("running", "paused"), "ExitCode": 0},
             "NetworkSettings": {"Networks": {"bridge": {"IPAddress": "172.17.0.2"}}, "Ports": {}}, "_ports": ports or []}
        self.containers[c["Id"]] = c
        return c["Id"]

    def network(self, name, subnet=None, driver="bridge", labels=None):
        self.networks[name] = {"Name": name, "Id": cid("net" + name), "Driver": driver, "Internal": False, "Labels": labels or {},
                               "IPAM": {"Config": [{"Subnet": subnet}] if subnet else []}}

    def add_volume(self, name, labels=None, options=None):
        self.volumes[name] = {"Name": name, "Driver": "local", "Labels": labels, "Options": options, "CreatedAt": "2026-01-01T00:00:00Z"}

    def _net_vol(self, method, path, query, body):
        if path == "/system/df":
            return 200, {"LayersSize": 1000 * len(self.images), "Images": [{**i, "SharedSize": 100} for i in self.images.values()],
                         "Containers": [{"Id": c["Id"], "SizeRw": 7} for c in self.containers.values()],
                         "Volumes": [{**v, "UsageData": {"Size": 42, "RefCount": 0}} for v in self.volumes.values()],
                         "BuildCache": [{"ID": "x", "Size": self.cache, "InUse": False, "Shared": False}] if self.cache else []}
        if path == "/build/prune":
            got, self.cache = self.cache, 0
            return 200, {"SpaceReclaimed": got}
        if path == "/networks":
            return 200, list(self.networks.values())
        if path == "/volumes":
            return 200, {"Volumes": list(self.volumes.values()) or None}
        if path == "/networks/create":
            self.network(body["Name"], ((body.get("IPAM") or {}).get("Config") or [{}])[0].get("Subnet"), labels=body["Labels"])
            self.networks[body["Name"]]["Internal"] = body["Internal"]
            return 201, {"Id": cid("net" + body["Name"])}
        if path == "/volumes/create":
            self.add_volume(body["Name"], body["Labels"])
            return 201, self.volumes[body["Name"]]
        m = re.match(r"^/(networks|volumes)/([^/]+)(?:/(connect|disconnect))?$", path)
        if not m:
            return None
        kind, ref, op = m.groups()
        store = getattr(self, kind)
        key = next((k for k, v in store.items() if ref in (k, v.get("Id"))), None)
        if key is None:
            return 404, {"message": f"no such {kind}"}
        if op:
            nets = self.find(body["Container"])["NetworkSettings"]["Networks"]
            if op == "connect":
                nets[key] = {"IPAddress": "10.0.0.2"}
            else:
                del nets[key]
            return 200, None
        if method == "DELETE":
            del store[key]
            return 204, None
        return 200, store[key]

    def find(self, ref):
        return next((c for c in self.containers.values() if c["Name"] == "/" + ref or c["Id"].startswith(ref)), None)

    def _set(self, c, status):
        c["State"].update(Status=status, Running=status in ("running", "paused"))
        return 204, None

    def handle(self, method, path, query, body):
        if path == "/containers/json":
            return 200, [{"Id": c["Id"], "Names": [c["Name"]], "Image": self.shown_image(c), "ImageID": c["Image"], "Created": 1,
                          "State": c["State"]["Status"], "Status": c.get("_status", "Up"), "Labels": c["Config"]["Labels"],
                          "Ports": c["_ports"], "Mounts": c["Mounts"], "HostConfig": {"NetworkMode": c["HostConfig"].get("NetworkMode")}, "NetworkSettings": c["NetworkSettings"]} for c in self.containers.values()]
        if path == "/containers/create":
            if body["Image"] not in [t for i in self.images.values() for t in i["RepoTags"]]:
                return 404, {"message": "No such image"}
            if self.find(query["name"]):
                return 409, {"message": "Conflict"}
            self.created.append(body)
            return 201, {"Id": self.add(query["name"], "created", body["Image"], labels=body["Labels"]), "Warnings": []}
        m = re.match(r"^/containers/([^/]+)/stats$", path)
        if m:
            self.ticks = getattr(self, "ticks", 0) + 1
            return 200, {"cpu_stats": {"cpu_usage": {"total_usage": 10 * self.ticks}, "system_cpu_usage": 100 * self.ticks}, "memory_stats": {"usage": 100, "stats": {"inactive_file": 30}}}
        if path == "/events":
            return 200, {"Type": "container", "Action": "die", "timeNano": 1_800_000_000_000_000_000, "Actor": {"Attributes": {"name": "db", "exitCode": "1", "env": SECRET}}}
        m = re.match(r"^/containers/([^/]+)(?:/(\w+))?$", path)
        if m and m.group(2) != "logs":
            return self._container(method, m.group(1), m.group(2), query, body)
        r = self._net_vol(method, path, query, body)
        if r:
            return r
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
            c["HostConfig"].update(body)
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
            tag = f"{query['repo']}:{query['tag']}"
            for i in self.images.values():   # 이름표는 한 이미지에만 붙는다
                if i is not img and tag in i["RepoTags"]:
                    i["RepoTags"].remove(tag)
            img["RepoTags"].append(tag)
            return 201, None
        if any(c["Image"] == img["Id"] for c in self.containers.values()):
            return 409, {"message": "conflict: image is being used"}
        del self.images[img["Id"]]
        return 200, []
