"""19-2단계: DAC 밖의 컨테이너 가져오기. 거부와 실패부터. 글은 실제 `docker compose config` 로 펼치고, 복사는 실제 cp 로 임시 폴더 안에서 한다."""
import contextlib
import json
import os
import unittest

import _path  # noqa: F401
from broker import job, schedule as ticker, server
from dac.engine import stack_import as si, stack_jobs as sj
from fakecontainers import cid
from test_update import UpdateBase

PW = "Hunter2-s3cr3t"
P, S, N = "com.docker.compose.project", "com.docker.compose.service", "com.docker.compose."


class Base(UpdateBase):
    def setUp(self):
        super().setUp()
        add = self.fake.add_volume

        def made(name, labels=None, options=None):   # 진짜 폴더를 가진 볼륨
            add(name, labels, options)
            m = f"/var/lib/docker/volumes/{name}/_data"
            self.fake.volumes[name]["Mountpoint"] = m
            os.makedirs(self.host.path(m), exist_ok=True)
        self.fake.add_volume = made

    def out(self, name, image="nginx:1.29", project=None, service=None, env=(), vols=(), nets=None, ports=(), restart="always", labels=None, status="running", hc=None, cfg=None, img=None, mounts=()):
        """DAC 밖에서 만든 컨테이너. 이미지에는 기본 설정이 있다."""
        iid = self.tag(image) or self.fake.image(image)
        self.fake.images[iid]["Config"] = {"Env": ["PATH=/bin"], "Cmd": ["run"], **(img or {})}
        for v, _to in vols:
            if v not in self.fake.volumes:
                self.fake.add_volume(v, {P: project, N + "volume": v[len(project) + 1:]} if project and v.startswith(project + "_") else None)
        i = self.fake.add(name, status, image, host={"RestartPolicy": {"Name": restart, "MaximumRetryCount": 0}, "NetworkMode": next(iter(nets), "bridge") if nets else "bridge",
                                                     "PortBindings": {f"{b}/tcp": [{"HostIp": ip, "HostPort": str(a)}] for ip, a, b in ports}, **(hc or {})},
                          labels={**({P: project, S: service} if project else {}), **(labels or {})}, mounts=[{"Type": "volume", "Name": v, "Destination": to, "RW": True} for v, to in vols] + list(mounts),
                          ports=[{"IP": ip or "0.0.0.0", "PublicPort": a, "PrivatePort": b, "Type": "tcp"} for ip, a, b in ports])
        c = self.fake.containers[i]
        c["Config"].update({"Env": ["PATH=/bin", *env], "Cmd": ["run"], "Hostname": i[:12], **(cfg or {})})
        c["NetworkSettings"]["Networks"] = {n: {"Aliases": [service or name, i[:12]]} for n in nets or ["bridge"]}
        return i

    def write(self, vol, name, text):
        with open(self.host.path(f"/var/lib/docker/volumes/{vol}/_data/{name}"), "w") as f:
            f.write(text)

    def content(self, vol):
        d = self.host.path(f"/var/lib/docker/volumes/{vol}/_data")
        return {n: open(os.path.join(d, n)).read() for n in os.listdir(d)}

    def web_db(self):
        """웹과 DB, 네트워크 둘"""
        for n, internal in (("old_front", False), ("old_back", True)):
            self.fake.network(n, labels={P: "old", N + "network": n[4:]})
            self.fake.networks[n]["Internal"] = internal
        self.out("old-web-1", project="old", service="web", env=[f"DATABASE_URL=postgres://app:{PW}@db/app", "PRICE=5$ and $HOME"], nets=["old_front", "old_back"], ports=[("0.0.0.0", 18080, 80), ("::", 18080, 80)],
                 labels={N + "depends_on": "db:service_healthy:true"}, restart="unless-stopped", cfg={"Cmd": ["serve", "--api-key=" + PW, "--token", PW]})
        self.out("the-db", "postgres:17", project="old", service="db", env=["POSTGRES_PASSWORD=" + PW], vols=[("old_data", "/var/lib/postgresql/data")], nets=["old_back"],
                 cfg={"Healthcheck": {"Test": ["CMD-SHELL", "pg_isready"], "Interval": 5 * 10 ** 9, "Retries": 3}}, hc={"Memory": 268435456, "MemorySwap": 536870912, "ShmSize": 134217728})
        self.write("old_data", "a", "처음")

    def preview(self, name="mine", exposure="lan", **kw):
        return self.call("docker_import.preview", name=name, exposure=exposure, **({"project": "old"} if not kw else kw))

    def bring(self, name="mine", exposure="lan", ids=None, **kw):
        kw = {"project": None, "container": None, **(kw or {"project": "old"})}
        if ids is None:
            ids = [c["id"] for c in self.preview(name, exposure, **{k: v for k, v in kw.items() if v})["data"]["containers"]]
        return self.job("docker_import.run", name=name, exposure=exposure, ids=ids, **kw)

    def originals(self):
        """{이름: (상태, 재시작 정책)}. DAC 것이 아닌 컨테이너"""
        return {c["Name"][1:]: (c["State"]["Status"], c["HostConfig"]["RestartPolicy"]["Name"]) for c in self.fake.containers.values() if "_svc" not in c}

    RUNNING = {"old-web-1": ("running", "unless-stopped"), "the-db": ("running", "always")}

    def untouched(self, name="mine"):
        self.assertEqual(self.originals(), self.RUNNING)
        self.assertEqual((sj.load_meta(self.host, name), os.path.exists(os.path.join(self.host.path(sj.STACKS), name)), [v for v in self.fake.volumes if v.startswith(name + "_")], si.pending(self.host)), (None, False, [], []))
        self.assertFalse([c for c in self.fake.containers.values() if "_svc" in c])
        self.assertEqual(self.content("old_data"), {"a": "처음"})


class Deny(Base):
    def blocked(self, code, svc="x", **kw):
        self.out("x", **kw)
        p = self.preview(container=cid("x"))
        self.assertIn((svc, code), {(b["service"], b["code"]) for b in p["data"]["blocked"]}, p)
        before = self.originals()
        j = self.bring(container=cid("x"))
        self.assertEqual((j["code"], self.originals(), si.pending(self.host)), ("import_blocked", before, []), j)
        del self.fake.containers[cid("x")]

    def test_bad_values(self):
        ok = {"project": "old", "container": None, "name": "mine", "exposure": "local", "ids": ["a" * 12]}
        for k, v in (("project", "../x"), ("project", 1), ("container", "web"), ("name", "../x"), ("name", None), ("exposure", "all"), ("ids", []), ("ids", ["x"]), ("ids", "a" * 12)):
            self.assertEqual(self.call("docker_import.run", **{**ok, k: v})["code"], "invalid_param", (k, v))
        self.assertEqual(self.call("docker_import.run", **ok, x=1)["code"], "invalid_param")
        self.assertEqual(self.call("docker_import.recover")["code"], "unknown_action")   # 웹은 요청할 수 없다
        for kw in ({"project": "old", "container": "a" * 12}, {"project": "../x"}, {"container": "web"}, {"project": None}):
            self.assertEqual(self.preview(**kw)["code"], "invalid_param", kw)
        self.assertEqual(self.job("docker_import.run", **{**ok, "container": "a" * 12})["code"], "invalid_param")
        self.assertEqual(self.job("docker_import.run", **ok)["code"], "stack_not_found")

    def test_forbidden_settings(self):
        bind = lambda s, rw=True: [{"Type": "bind", "Source": s, "Destination": "/x", "RW": rw}]   # noqa: E731
        for code, kw in (("privileged", {"hc": {"Privileged": True}}), ("host_network", {"hc": {"NetworkMode": "host"}}), ("host_pid", {"hc": {"PidMode": "host"}}), ("host_ipc", {"hc": {"IpcMode": "host"}}),
                         ("devices", {"hc": {"Devices": [{"PathOnHost": "/dev/sda", "PathInContainer": "/dev/sda"}]}}), ("gpu", {"hc": {"DeviceRequests": [{"Count": -1}]}}), ("capability", {"hc": {"CapAdd": ["SYS_ADMIN"]}}),
                         ("security_opt", {"hc": {"SecurityOpt": ["seccomp=unconfined"]}}), ("outside_namespace", {"hc": {"PidMode": "container:abc"}}),
                         ("docker_socket", {"mounts": bind("/var/run/docker.sock")}), ("folder", {"mounts": bind("/srv/www", False)}), ("folder", {"mounts": bind("/etc/localtime")}),
                         ("mount_type", {"mounts": [{"Type": "image", "Destination": "/x"}]}), ("auto_remove", {"hc": {"AutoRemove": True}}), ("swarm", {"labels": {"com.docker.swarm.service.id": "a"}}),
                         ("runtime", {"hc": {"Runtime": "nvidia"}}), ("image_unnamed", {"cfg": {"Image": "sha256:" + "a" * 64}})):
            with self.subTest(code):
                self.blocked(code, **kw)

    def test_volumes_that_cannot_be_copied(self):
        self.fake.volumes["nfs"] = {"Name": "nfs", "Driver": "local", "Options": {"type": "nfs", "device": ":/x"}, "Mountpoint": "/x/nfs/_data"}
        self.blocked("volume_driver", vols=[("nfs", "/d")])
        self.out("other", vols=[("shared", "/d")])   # 멈추지 않을 컨테이너가 쓰고 있다
        self.blocked("volume_busy", svc=None, vols=[("shared", "/d")])
        # 볼륨의 폴더가 도커의 것이 아니면 복사하지 않는다
        self.web_db()
        for bad in ("/etc", "/var/lib/docker/volumes/other/_data"):
            os.makedirs(self.host.path(bad), exist_ok=True)
            self.fake.volumes["old_data"]["Mountpoint"], was = bad, self.fake.volumes["old_data"]["Mountpoint"]
            self.assertEqual(self.bring()["code"], "import_blocked")
            self.fake.volumes["old_data"]["Mountpoint"] = was
        del self.fake.containers[cid("other")]
        self.untouched()

    def test_dac_stacks_and_used_names(self):
        self.shop("services: {web: {image: 'nginx:1.29'}}", name="taken")
        self.assertEqual([b["code"] for b in self.preview(project="taken")["data"]["blocked"]], ["already"])
        self.web_db()
        self.assertEqual(self.bring("taken")["code"], "stack_exists")
        self.assertEqual(self.bring("old")["code"], "stack_exists")   # 원래와 같은 이름
        self.fake.add_volume("mine_data")
        self.assertEqual(self.bring()["code"], "data_left")
        self.assertEqual({k: v for k, v in self.originals().items() if k in self.RUNNING}, self.RUNNING)

    def test_changed_since_the_preview(self):
        self.web_db()
        self.assertEqual(self.bring(ids=[cid("old-web-1")[:12]])["code"], "import_changed")
        self.assertEqual(self.bring(ids=[cid("old-web-1")[:12], "a" * 12])["code"], "import_changed")
        self.untouched()

    def test_nothing_stops_when_a_check_fails(self):
        self.web_db()
        os.unlink(self.host.path("/proc/net/route"))   # 같은 네트워크의 주소를 모른다
        self.assertEqual(self.bring()["code"], "import_blocked")
        self.host.free = 1
        self.assertEqual(self.bring(exposure="local")["code"], "disk_low")
        self.untouched()

    def test_view_only_node(self):
        self.web_db()
        self.srv.allowed_uids, self.srv.node_uid = {os.getuid()}, os.getuid()
        os.makedirs(self.host.path("/etc/dac"))
        open(self.host.path(server.NODE_READONLY), "w").close()
        self.assertTrue(self.preview()["ok"])
        self.assertEqual(self.call("docker_import.run", project="old", container=None, name="mine", exposure="local", ids=["a" * 12])["code"], "node_readonly")


class Fail(Base):
    def setUp(self):
        super().setUp()
        self.web_db()

    def test_every_step_puts_the_originals_back(self):
        for what in ("cp", "pull", "up"):
            with self.subTest(what):
                self.host.fail = {what: 1}
                j = self.bring()
                self.assertEqual((j["state"], j["code"]), ("failed", "import_undone"), j)
                self.assertNotIn(PW, json.dumps(j))
                self.host.fail = {}
                self.untouched()

    def test_new_one_is_not_healthy(self):
        self.host.bad = {self.tag("postgres:17")}
        for self.host.how in ("wait", "later"):
            self.assertEqual(self.bring()["code"], "import_undone")
            self.untouched()

    def test_stopped_ones_stay_stopped(self):
        self.fake.containers[cid("old-web-1")]["State"].update(Status="exited", Running=False)
        self.host.fail = {"up": 1}
        self.assertEqual(self.bring()["code"], "import_undone")
        self.assertEqual(self.originals(), {**self.RUNNING, "old-web-1": ("exited", "unless-stopped")})

    def test_original_does_not_start_again(self):
        up = self.fake._container
        self.fake._container = lambda m, ref, op, q, b: (500, {"message": "port is already allocated"}) if op == "start" else up(m, ref, op, q, b)
        self.host.fail = {"up": 1}
        j = self.bring()
        self.assertEqual(j["code"], "import_stuck")
        self.assertIn("the-db: port is already allocated", j["detail"])
        self.assertEqual({v[1] for v in self.originals().values()}, {"always", "unless-stopped"})   # 정책은 돌아왔다

    def test_server_turned_off_in_the_middle(self):
        """다시 켜진 뒤 예약 확인이 원래 것을 되돌린다."""
        class Off(BaseException):
            pass

        def off(*_a, **_k):
            raise Off
        run, self.host.run = self.host.run, off
        clean, sj._cleanup = sj._cleanup, lambda *_a: contextlib.nullcontext()   # 꺼진 서버는 뒷정리를 하지 못한다
        pl = si.plan(self.host, "old", None, "mine", "lan")
        ids = [c["id"][:12] for c in pl["containers"]]
        self.assertTrue(self.call("docker_import.run", project="old", container=None, name="mine", exposure="lan", ids=ids)["ok"])
        try:
            with self.assertRaises(Off):
                job.Runner(self.store, self.host, self.journal).drain()
        finally:
            sj._cleanup, self.host.run = clean, run
        self.assertEqual({v for v in self.originals().values()}, {("exited", "no")})
        self.assertEqual((si.pending(self.host), oct(os.stat(si._record(self.host, "mine")).st_mode)[-3:]), (["mine"], "600"))
        for d in self.store.ids():
            self.store.update(d, state="failed")
        self.assertIsNotNone(ticker.tick(self.host, self.store))
        job.Runner(self.store, self.host, self.journal).drain()
        self.untouched()
        self.assertIsNone(ticker.tick(self.host, self.store))

    def test_turned_off_after_it_was_done(self):
        self.assertEqual(self.bring()["state"], "success")
        si._write(si._record(self.host, "mine"), json.dumps({"name": "mine", "token": "x", "volumes": ["mine_data"], "containers": []}), 0o600)
        ticker.tick(self.host, self.store)
        job.Runner(self.store, self.host, self.journal).drain()
        self.assertEqual((si.pending(self.host), sj.load_meta(self.host, "mine")["status"], self.content("mine_data")), ([], "ready", {"a": "처음"}))


class Bring(Base):
    def test_web_and_db(self):
        self.web_db()
        p = self.preview()["data"]
        self.assertEqual((p["blocked"], [(d["service"], d["code"], d["detail"]) for d in p["dropped"]]), ([], [("db", "name", "the-db → mine-db-1")]))
        self.assertNotIn(PW, json.dumps(p))
        for part in ("DATABASE_URL: \"***\"", "PRICE: \"5$$ and $$HOME\"", "192.168.0.10:18080:80", "condition: service_healthy", "internal: true", "shm_size: 128m"):
            self.assertIn(part, p["text"])
        ids = {n: c["Image"] for n, c in ((c["Name"], c) for c in self.fake.containers.values())}
        self.fake.release("postgres:17", 2)
        self.fake.pull("postgres:17")   # 이 서버에 더 새 이미지가 있어도 쓰던 이미지로 켠다
        newer = self.tag("postgres:17")
        j = self.bring()
        self.assertEqual(j["state"], "success", (j, self.store.log(j["id"], 0)))
        self.assertNotIn(PW, json.dumps([j, self.store.log(j["id"], 0)]))
        self.assertEqual(self.originals(), {"old-web-1": ("exited", "no"), "the-db": ("exited", "no")})   # 지우지 않고 멈춰만 둔다
        self.assertEqual((self.content("mine_data"), self.content("old_data")), ({"a": "처음"},) * 2)
        self.assertEqual((self.using("mine")["db"], self.tag("postgres:17")), (ids["/the-db"], newer))
        self.assertEqual({k: v["restart"] for k, v in ((c["name"], c) for c in j["result"]["containers"])}, {"old-web-1": "unless-stopped", "the-db": "always"})
        cfg = sj.load_cfg(self.host, "mine")["services"]
        self.assertEqual((cfg["web"]["environment"]["DATABASE_URL"], cfg["web"]["environment"]["PRICE"], cfg["web"]["command"][1:]), (f"postgres://app:{PW}@db/app", "5$$ and $$HOME", ["--api-key=" + PW, "--token", PW]))
        self.assertEqual((sorted(cfg["web"]["networks"]), cfg["db"]["networks"], cfg["db"]["healthcheck"]["interval"]), (["back", "front"], {"back": {"aliases": ["the-db"]}}, "5s"))
        with open(os.path.join(self.host.path(sj.STACKS), "mine", "compose.yaml")) as f:
            self.assertNotIn(PW, f.read())
        self.assertEqual((si.pending(self.host), self.host.calls and [c for c in self.host.calls if PW in " ".join(c)]), ([], []))
        # 가져온 것은 바로 편집할 수 있다. 가린 값은 그대로 이어진다
        s = self.call("docker_stack.source", name="mine")["data"]
        j = self.job("docker_stack.compose", name="mine", text=s["text"].replace("shm_size: 128m", "shm_size: 256m"), exposure="lan", create=False, secrets={}, version=None, backup=False)
        self.assertEqual(j["state"], "success", j)
        self.assertEqual(sj.load_cfg(self.host, "mine")["services"]["web"]["command"][1:], ["--api-key=" + PW, "--token", PW])
        h = self.call("docker_stack.history", name="mine")["data"]
        self.assertIn("import", [x["kind"] for x in h])

    def test_single_db(self):
        vol = "c" * 64   # 이름 없는 볼륨
        self.out("my.db", "mysql:8", env=["MYSQL_ROOT_PASSWORD=" + PW], vols=[(vol, "/var/lib/mysql")], ports=[("127.0.0.1", 13306, 3306)])
        self.write(vol, "ibdata", "표")
        p = self.preview(container=cid("my.db")[:12], exposure="local")["data"]
        self.assertEqual((p["volumes"], p["ports"], p["wide"], p["blocked"]), ([{"name": vol, "key": "mysql"}], [{"published": "13306", "local": True}], False, []))
        j = self.bring(container=cid("my.db"), exposure="local")
        self.assertEqual(j["state"], "success", (j, self.store.log(j["id"], 0)))
        self.assertEqual((self.content("mine_mysql"), self.originals(), list(sj.load_cfg(self.host, "mine")["services"])), ({"ibdata": "표"}, {"my.db": ("exited", "no")}, ["my.db"]))

    def test_two_networks_and_outsiders(self):
        """compose 로 만들지 않은 컨테이너가 직접 만든 네트워크 둘을 쓴다. 남는 컨테이너와는 끊긴다고 알린다."""
        self.fake.network("front")
        self.fake.network("back")
        self.out("app", nets=["front", "back"], hc={"Links": ["/x:/app/x"], "BlkioWeight": 10})
        self.out("else", nets=["back"])
        p = self.preview(container=cid("app"))["data"]
        self.assertEqual({(d["code"], d["detail"]) for d in p["dropped"]}, {("network_shared", "back: else"), ("links", "x"), ("setting", "BlkioWeight"), ("name", "app → mine-app-1")})
        j = self.bring(container=cid("app"))
        self.assertEqual((j["state"], sorted(sj.load_cfg(self.host, "mine")["networks"])), ("success", ["back", "front"]), j)

    def test_one_of_a_stack_means_the_whole_stack(self):
        self.web_db()
        self.assertEqual(len(self.preview(container=cid("the-db"))["data"]["containers"]), 2)

    def test_random_ports_and_clock(self):
        self.out("x", ports=[("", "", 80)] and (), hc={"PublishAllPorts": True}, mounts=[{"Type": "bind", "Source": "/etc/localtime", "Destination": "/etc/localtime", "RW": False}])
        self.fake.containers[cid("x")]["NetworkSettings"]["Ports"] = {"80/tcp": [{"HostIp": "0.0.0.0", "HostPort": "32768"}, {"HostIp": "::", "HostPort": "32768"}], "81/tcp": None}
        p = self.preview(container=cid("x"), exposure="local")["data"]
        self.assertEqual((p["blocked"], p["ports"], p["wide"], [d["code"] for d in p["dropped"]]), ([], [{"published": "32768", "local": True}], True, ["clock", "name"]))



del UpdateBase
if __name__ == "__main__":
    unittest.main()
