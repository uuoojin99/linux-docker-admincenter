"""18단계: 업데이트와 새 버전 확인. 거부와 실패부터. 글은 실제 `docker compose config` 로 펼치고, 복사는 실제 tar 로 임시 폴더 안에서 한다."""
import json
import os
import subprocess
import time
import unittest
from unittest import mock

import _path  # noqa: F401
from broker import schedule as ticker, server
from dac.core import i18n
from dac.engine import image_actions, jobkinds, problems, schedule as sc, stack_backup as sb, stack_jobs as sj, stack_update as su, updates
from dac.engine.dockerapi import DockerError
from dac.engine.jobs import JobError
from fakecontainers import cid
from test_editor import RealHost
from test_stacks import Base as StackBase

TEXT = """services:
  web:
    image: nginx:1.29
    ports: ["127.0.0.1:18080:80"]
  db:
    image: postgres:17
    environment: {POSTGRES_PASSWORD: Hunter2-s3cr3t}
    volumes: ["data:/var/lib/postgresql/data"]
volumes: {data: {}}
"""


class ImageHost(RealHost):
    """compose 처럼 이미지 ID 가 달라졌으면 컨테이너를 다시 만들고, 볼륨에는 진짜 파일을 둔다."""

    def __init__(self, *a):
        super().__init__(*a)
        self.bad, self.crash, self.made, self.on_up = set(), {}, 0, None

    def run(self, cmd, log=None, timeout=60, env=None):
        if cmd[0] in ("/usr/bin/tar", "/usr/bin/cp"):
            if os.path.basename(cmd[0]) in self.fail:
                return 2, "tar: disk error"
            r = subprocess.run(cmd, capture_output=True, text=True, check=False)
            return r.returncode, r.stdout + r.stderr
        if "compose" not in cmd:
            return super().run(cmd, log, timeout, env)
        self.calls.append(cmd)
        name, op, args = cmd[cmd.index("-p") + 1], cmd[cmd.index("-f") + 2], cmd[cmd.index("-f") + 3:]
        if self.fail.get(op):
            return 1, f"{op} failed"
        fake = self.fake
        mine = {c["_svc"]: c for c in fake.containers.values() if c["Config"]["Labels"].get(sj.PROJECT) == name}
        if op == "config":
            return super().run(cmd, log, timeout, env)
        with open(cmd[cmd.index("-f") + 1]) as f:
            cfg = json.load(f)
        have = lambda ref: next((i["Id"] for i in fake.images.values() if ref in i["RepoTags"]), None)   # noqa: E731
        if op == "pull":
            names = [a for a in args if a in cfg["services"]] or cfg["services"]
            for n in names:
                ref = cfg["services"][n].get("image")
                if ref and "build" not in cfg["services"][n] and ("missing" not in args or not have(ref)):
                    fake.pull(ref)
        elif op == "build":
            for n, s in cfg["services"].items():
                if "build" in s:
                    self.made += 1
                    ref = f"{name}-{n}:latest"
                    fake.release(ref, f"build{self.made}")
                    fake.pull(ref)
        elif op == "stop":
            for c in mine.values():
                c["State"].update(Status="exited", Running=False)
        elif op == "down":
            for c in mine.values():
                del fake.containers[c["Id"]]
        elif op in ("up", "create"):
            for key in cfg.get("volumes") or {}:
                full = f"{name}_{key}"
                if full not in fake.volumes:
                    fake.add_volume(full, labels={"dac.managed": "true"})
                    fake.volumes[full]["Mountpoint"] = f"/var/lib/docker/volumes/{full}/_data"
                    os.makedirs(self.path(fake.volumes[full]["Mountpoint"]), exist_ok=True)
            only = [a for a in args if a in cfg["services"]]
            ran = []
            for n, s in cfg["services"].items():
                if only and n not in only:
                    continue
                ref = s.get("image") or f"{name}-{n}:latest"
                iid, c = have(ref), mine.get(n)
                if iid is None:
                    return 1, f"No such image: {ref}"
                if c and ("--no-recreate" in args or c["_cfg"] == s and c["Image"] == iid):
                    if op == "up":
                        c["State"].update(Status="running", Running=True)
                else:
                    if c:
                        del fake.containers[c["Id"]]
                    self.made += 1
                    i = fake.add(f"{name}-{n}-{self.made}", "running" if op == "up" else "created", image=ref, labels={sj.PROJECT: name, "com.docker.compose.service": n, "dac.managed": "true"},
                                 mounts=[{"Type": "volume", "Name": f"{name}_{m['source']}", "Destination": m["target"], "RW": not m.get("read_only")} for m in s.get("volumes") or [] if m["type"] == "volume" and m.get("source")],
                                 ports=[{"IP": x["host_ip"], "PublicPort": int(x["published"]), "PrivatePort": x["target"], "Type": x["protocol"]} for x in s.get("ports", [])])
                    c = fake.containers[i]
                    c.update(_svc=n, _cfg=s, Image=iid)
                ran.append(c)
            if op == "up":
                hit = [c for c in ran if c["Image"] in self.bad]
                if self.on_up:
                    self.on_up(hit)
                if hit and self.how == "wait":
                    return 1, "container is unhealthy"
                for c in hit:   # 켜지는 듯하다가 곧 꺼진다
                    c["State"].update(Status="exited", ExitCode=1)
        return 0, ""

    how = "wait"


@unittest.skipUnless(os.path.exists(sj.COMPOSE[0]), "docker CLI 없음")
class Base(StackBase):
    def setUp(self):
        super().setUp()
        h = ImageHost(self.host.root + "2", self.host.docker)
        h.fake = self.fake
        self.host = self.srv.host = h
        self.data = h.path("/var/lib/docker/volumes/shop_data/_data/a")

    def shop(self, text=TEXT, name="shop"):
        j = self.job("docker_stack.compose", name=name, text=text, exposure="local", create=True, secrets={}, version=None, backup=False)
        self.assertEqual(j["state"], "success", (j, self.store.log(j["id"], 0)))
        if name == "shop" and "volumes: {data" in text:
            self.put("처음")
        self.host.calls.clear()

    def put(self, text):
        with open(self.data, "w") as f:
            f.write(text)

    def read(self):
        with open(self.data) as f:
            return f.read()

    def using(self, name="shop"):
        return {c["_svc"]: c["Image"] for c in self.fake.containers.values() if c["Config"]["Labels"].get(sj.PROJECT) == name}

    def ids(self):
        return {c["_svc"]: c["Id"] for c in self.fake.containers.values() if "_svc" in c}

    def states(self):
        return {c["State"]["Status"] for c in self.fake.containers.values() if "_svc" in c}

    def tag(self, ref):
        return next((i["Id"] for i in self.fake.images.values() if ref in i["RepoTags"]), None)

    def ops(self):
        return [c[0] for c in self.composed()]

    def update(self, name="shop"):
        return self.job("docker_stack.upgrade", name=name)

    def box(self, svc="web"):
        return next(c for c in self.call("docker_container.overview")["data"]["containers"] if c["service"] == svc)


class Deny(Base):
    def test_bad_values(self):
        for v in ("../x", "", None, "A", "a\n", 1):
            self.assertEqual(self.call("docker_stack.upgrade", name=v)["code"], "invalid_param", v)
        self.assertEqual(self.call("docker_stack.upgrade", name="a", force=True)["code"], "invalid_param")
        self.assertEqual(self.call("docker_stack.upgrade")["code"], "invalid_param")
        for v in ("true", 1, None):
            self.assertEqual(self.call("docker_image.update_check", enabled=v)["code"], "invalid_param", v)
        self.assertEqual(self.call("docker_image.update_check", enabled=True, x=1)["code"], "invalid_param")

    def test_unknown_outside_and_not_ready(self):
        self.fake.add("other-web-1", labels={sj.PROJECT: "other"})   # DAC 밖에서 만든 compose 묶음
        for n in ("nope", "other"):
            self.assertEqual(self.update(n)["code"], "stack_not_found")
        self.shop()
        for st in ("failed", "creating"):
            sj._save_meta(self.host, sj.load_meta(self.host, "shop"), status=st)
            self.assertEqual(self.update()["code"], "stack_not_ready")
        self.assertEqual(self.ops(), [])

    def test_nothing_that_can_be_updated(self):
        self.shop("services: {a: {build: {context: ., dockerfile_inline: 'FROM a'}}}", name="own")
        self.assertEqual((self.update("own")["code"], self.ops()), ("nothing_to_update", []))

    def test_view_only_nodes_refuse(self):
        self.shop()
        self.srv.allowed_uids, self.srv.node_uid = {os.getuid()}, os.getuid()
        os.makedirs(self.host.path("/etc/dac"))
        open(self.host.path(server.NODE_READONLY), "w").close()
        self.assertEqual(self.call("docker_stack.upgrade", name="shop")["code"], "node_readonly")
        self.assertEqual(self.call("docker_image.update_check", enabled=False)["code"], "node_readonly")
        self.assertTrue(self.call("docker_image.update_status")["data"]["enabled"])


class Fail(Base):
    def setUp(self):
        super().setUp()
        self.shop()
        self.old = self.using()
        self.fake.release("postgres:17", 2)
        self.host.bad = {"sha256:" + cid("img" + "postgres:17" + self.fake.registry["postgres:17"])}
        self.host.on_up = lambda hit: hit and self.put("새 버전이 바꾼 데이터")

    def test_download_fails_before_anything_stops(self):
        ids = self.ids()
        self.host.fail = {"pull": 1}
        self.assertEqual(self.update()["code"], "pull_failed")
        self.assertEqual((self.ids(), self.states(), self.ops()), (ids, {"running"}, ["pull"]))

    def test_disk_low(self):
        self.host.free = 1
        self.assertEqual((self.update()["code"], self.ops()), ("disk_low", []))

    def test_backup_fails(self):
        self.host.fail = {"tar": 1}
        self.assertEqual(self.update()["code"], "backup_failed")
        self.assertEqual((self.using(), self.states(), self.read()), (self.old, {"running"}, "처음"))

    def back(self, code="up_failed"):
        j = self.update()
        self.assertEqual((j["code"], j["detail"].split(":")[0]), ("update_undone", code), j)
        self.assertEqual((self.using(), self.states(), self.read()), (self.old, {"running"}, "처음"))
        self.assertEqual(self.tag("postgres:17"), self.old["db"])
        self.assertEqual(sj.load_meta(self.host, "shop")["status"], "ready")

    def test_unhealthy_goes_back(self):
        """완료 기준: 실패하는 업데이트에서 이전 이미지와 데이터로 돌아온다."""
        self.back()
        self.back()   # 다시 눌러도 같다

    def test_dies_soon_goes_back(self):
        self.host.how = "soon"
        self.back()

    def test_already_downloaded_goes_back(self):
        self.fake.pull("postgres:17")
        self.back()

    def test_stopped_one_stays_stopped(self):
        self.job("docker_stack.stop", name="shop")
        self.assertEqual(self.update()["code"], "update_undone")
        self.assertEqual((self.using(), self.states(), self.read()), (self.old, {"exited"}, "처음"))

    def test_going_back_fails_too(self):
        real = self.host.run
        self.host.run = lambda cmd, *a, **k: (1, "boom") if "up" in cmd else real(cmd, *a, **k)
        self.assertEqual(self.update()["code"], "undo_failed")
        self.assertEqual([b["reason"] for b in self.call("docker_backup.list")["data"]], ["before_update"])   # 백업은 남아 있다
        self.host.run = real
        j = self.job("docker_backup.restore", name="shop", id=self.call("docker_backup.list")["data"][0]["id"], confirm="shop")
        self.assertEqual((j["state"], self.using(), self.read()), ("success", self.old, "처음"), j)

    def test_old_image_is_kept_until_the_end(self):
        got = []

        def during(hit):
            if hit:
                self.assertNotIn(self.old["db"], self.using().values())   # 이제 쓰는 컨테이너가 없다
                for i in (self.old["db"], self.old["web"]):
                    got.append(self.call("docker_image.remove", image=i, confirm=i)["code"])
        self.host.on_up = during
        self.assertEqual(self.update()["code"], "update_undone")
        self.assertEqual((got, self.using()), (["image_in_use"] * 2, self.old))
        self.host.on_up, self.host.bad = None, set()
        self.assertEqual(self.update()["state"], "success")
        self.assertTrue(self.call("docker_image.remove", image=self.old["db"], confirm=self.old["db"])["ok"])

    def test_a_crash_does_not_hold_images_forever(self):
        spare = self.fake.image("spare:1")
        with su.hold(self.host, [spare]):
            with self.store.running_lock():
                self.assertEqual(self.call("docker_image.remove", image=spare, confirm=spare)["code"], "image_in_use")
            self.assertTrue(self.call("docker_image.remove", image=spare, confirm=spare)["ok"])   # 일하는 실행기가 없다


class Works(Base):
    def test_only_the_changed_one_is_recreated(self):
        self.shop()
        old, ids = self.using(), self.ids()
        self.fake.release("postgres:17", 2)
        j = self.update()
        self.assertEqual((j["state"], j["result"]), ("success", {"name": "shop", "applied": "updated", "updated": ["db"]}), j)
        self.assertEqual(self.ids()["web"], ids["web"])
        self.assertEqual(self.using(), {"web": old["web"], "db": self.tag("postgres:17")})
        self.assertNotEqual(self.using()["db"], old["db"])
        self.assertEqual((self.states(), self.read(), self.ops()), ({"running"}, "처음", ["pull", "stop", "up"]))
        self.assertEqual([b["reason"] for b in self.call("docker_backup.list")["data"]], ["before_update"])

    def test_nothing_new_touches_nothing(self):
        self.shop()
        ids = self.ids()
        self.assertEqual(self.update()["result"], {"name": "shop", "applied": "none", "updated": []})
        self.assertEqual((self.ids(), self.ops(), self.call("docker_backup.list")["data"]), (ids, ["pull"], []))

    def test_stopped_one_is_updated_and_stopped_again(self):
        self.shop()
        self.fake.release("postgres:17", 2)
        self.job("docker_stack.stop", name="shop")
        self.assertEqual(self.update()["result"]["updated"], ["db"])
        self.assertEqual((self.using()["db"], self.states()), (self.tag("postgres:17"), {"exited"}))

    def test_old_backup_brings_its_image(self):
        self.shop()
        old = self.using()
        bid = self.job("docker_backup.create", name="shop")["result"]["id"]
        self.fake.release("postgres:17", 2)
        self.update()
        self.put("나중")
        self.assertEqual(self.job("docker_backup.restore", name="shop", id=bid, confirm="shop")["state"], "success")
        self.assertEqual((self.using(), self.read()), (old, "처음"))


class SameImage(Base):
    """새 이미지를 이미 받아 두었어도, 업데이트가 아닌 것은 이미지를 바꾸지 않는다."""

    def setUp(self):
        super().setUp()
        self.shop()
        self.old = self.using()
        for ref in ("nginx:1.29", "postgres:17"):
            self.fake.release(ref, 2)
            self.fake.pull(ref)
        self.new = {"web": self.tag("nginx:1.29"), "db": self.tag("postgres:17")}
        self.assertFalse(set(self.old.values()) & set(self.new.values()))

    def same(self, j):
        self.assertEqual((j["state"], self.using(), self.states()), ("success", self.old, {"running"}), j)
        self.assertEqual({"web": self.tag("nginx:1.29"), "db": self.tag("postgres:17")}, self.new)   # 받아 둔 것도 그대로 남는다

    def test_restart_and_start(self):
        """완료 기준: 재시작만 했을 때 이미지 ID 가 같다."""
        ids = self.ids()
        self.same(self.job("docker_stack.restart", name="shop"))
        self.job("docker_stack.stop", name="shop")
        self.same(self.job("docker_stack.start", name="shop"))
        self.assertEqual(self.ids(), ids)

    def test_backups(self):
        self.same(self.job("docker_backup.create", name="shop"))
        now = time.time()
        self.call("docker_backup.schedule", name="shop", every="day", weekday=None, hour=3, keep=2)
        with mock.patch("time.time", lambda: now + 86400):
            jid = ticker.tick(self.host, self.store)
            from broker import job
            job.Runner(self.store, self.host, self.journal).drain()
            self.same(self.store.get(jid))
        self.assertIsNone(sc._load(sc._path(self.host, "shop", "state"))["code"])

    def test_failed_backup_brings_the_same_back(self):
        self.host.fail = {"tar": 1}
        self.assertEqual(self.job("docker_backup.create", name="shop")["code"], "backup_failed")
        self.assertEqual((self.using(), self.states()), (self.old, {"running"}))

    def test_editing_something_else(self):
        text = self.call("docker_stack.source", name="shop")["data"]["text"]
        edit = lambda t, **kw: self.job("docker_stack.compose", **{"name": "shop", "text": t, "exposure": "local", "create": False, "secrets": {}, "version": None, "backup": False, **kw})   # noqa: E731
        self.same(edit(text.replace("18080", "18081")))
        self.same(edit(text, backup=True))

    def test_server_address_changes(self):
        self.job("docker_stack.compose", name="shop", text=self.call("docker_stack.source", name="shop")["data"]["text"].replace("127.0.0.1", "192.168.0.10"), exposure="lan", create=False, secrets={}, version=None, backup=False)
        path = self.host.path("/proc/net/fib_trie")
        with open(path) as f:
            t = f.read()
        with open(path, "w") as f:
            f.write(t.replace("192.168.0.10", "192.168.0.77"))
        self.same(self.job("docker_stack.restart", name="shop"))
        self.assertEqual({p["IP"] for c in self.fake.containers.values() for p in c["_ports"]}, {"192.168.0.77"})

    def test_two_versions_in_one_stack(self):
        """예전 DAC 에서 하나만 다시 만들어 같은 태그의 다른 이미지를 쓰는 묶음"""
        self.shop("services: {a: {image: 'nginx:1.29'}, b: {image: 'nginx:1.29'}}", name="two")
        b = next(c for c in self.fake.containers.values() if c["Name"].startswith("/two-b"))
        b["Image"] = self.old["web"]
        before = self.using("two")
        self.assertEqual(len(set(before.values())), 2)
        self.assertEqual(self.job("docker_stack.restart", name="two")["state"], "success")
        self.assertEqual(self.using("two"), before)

    def test_image_that_is_gone(self):
        """이전 이미지를 밖에서 지워 이름표를 돌려놓을 수 없어도 컨테이너를 바꾸지 않는다."""
        del self.fake.images[self.old["db"]]
        self.same(self.job("docker_stack.restart", name="shop"))


class Check(Base):
    def setUp(self):
        super().setUp()
        self.shop()
        self.asked = []
        real = self.host.docker.distribution

        def ask(ref, _auth=None):
            self.asked.append(ref)
            return real(ref)
        self.host.docker.distribution = ask
        self.addCleanup(lambda: self.host.docker.__dict__.pop("distribution", None))
        self.checker = updates.Checker(self.host, self.host.docker)
        self.now = time.time()

    def tick(self, days=0.0):
        self.asked.clear()
        self.checker.tick(self.now + days * 86400)
        return sorted(self.asked)

    def test_once_a_day_and_once_per_image(self):
        self.fake.add("a", image="nginx:1.29")
        self.fake.add("b", image="nginx:1.29")
        self.assertEqual(self.tick(), ["nginx:1.29", "postgres:17"])
        self.assertEqual((self.tick(0.1), self.tick(0.99)), ([], []))
        self.assertEqual(self.tick(1), ["nginx:1.29", "postgres:17"])

    def test_failure_is_quiet_and_waits_a_day(self):
        self.fake.release("nginx:1.29", 2)
        self.tick()
        self.assertTrue(self.box()["update"])
        del self.fake.registry["nginx:1.29"]
        self.assertEqual((self.tick(1), self.tick(1.5)), (["nginx:1.29", "postgres:17"], []))
        self.assertEqual((self.box()["update"], self.call("docker_image.update_status")["data"]["failed"]), (True, 1))   # 어제 안 것은 남는다
        self.assertEqual(self.tick(2), ["nginx:1.29", "postgres:17"])
        self.assertEqual(self.call("docker_container.overview")["data"]["containers"][0]["problem"], None)

    def test_docker_down_is_quiet(self):
        with mock.patch.object(self.host.docker, "containers", side_effect=DockerError(500, "x")):
            self.checker.safe_tick(self.now)
        self.assertEqual(self.tick(), ["nginx:1.29", "postgres:17"])

    def test_turned_off(self):
        self.fake.release("nginx:1.29", 2)
        self.tick()
        self.assertEqual(self.call("docker_image.update_check", enabled=False)["data"], {"enabled": False})
        self.assertEqual((self.tick(5), self.box()["update"], self.call("docker_container.overview")["data"]["updates"]["enabled"]), ([], None, False))
        self.call("docker_image.update_check", enabled=True)
        self.assertEqual(len(self.tick(5)), 2)
        self.assertEqual(self.journal.entries[-1]["action"], "docker_image.update_check")

    def test_turned_off_in_the_middle(self):
        real = self.host.docker.distribution

        def ask(ref, _auth=None):
            self.call("docker_image.update_check", enabled=False)
            return real(ref)
        self.host.docker.distribution = ask
        self.assertEqual((len(self.tick()), self.call("docker_image.update_status")["data"]["enabled"]), (1, False))

    def test_flag_follows_the_container_not_the_tag(self):
        self.tick()
        self.assertEqual((self.box()["update"], self.box("db")["update"]), (False, False))
        self.fake.release("postgres:17", 2)
        self.tick(1)
        self.assertEqual((self.box()["update"], self.box("db")["update"]), (False, True))
        self.fake.pull("postgres:17")   # 받기만 해서는 바뀌지 않는다
        self.assertEqual((self.box("db")["update"], self.box("db")["image"]), (True, "postgres:17"))   # docker ps 는 ID 를 보여 준다
        self.assertEqual(self.update()["state"], "success")
        self.host.seen = {}
        self.assertEqual(self.box("db")["update"], False)

    def test_what_is_never_asked(self):
        """직접 만든 것, digest 로 고정한 것은 묻지 않는다. 물을 때는 지금 쓰는 태그만 묻는다."""
        self.shop("services: {a: {build: {context: ., dockerfile_inline: 'FROM a'}}}", name="own")
        self.fake.images[self.fake.image("mine:1")]["RepoDigests"] = []
        self.fake.add("m", image="mine:1")
        self.fake.add("d", image="nginx@sha256:" + "a" * 64)
        self.fake.add("i", image="sha256:" + "b" * 64)
        self.fake.registry["postgres:18"] = "sha256:" + "9" * 64   # 더 높은 태그
        self.assertEqual(self.tick(), ["nginx:1.29", "postgres:17"])
        self.assertEqual({c["name"]: c["update"] for c in self.call("docker_container.overview")["data"]["containers"] if c["update"]}, {})

    def test_state_file(self):
        self.tick()
        path = self.host.path(updates.STATE)
        self.assertEqual(oct(os.stat(path).st_mode)[-3:], "600")
        for bad in ("{", "[]", '{"enabled": 1, "images": []}'):
            with open(path, "w") as f:
                f.write(bad)
            self.assertTrue(updates.load(self.host)["enabled"])
        self.assertEqual(len(self.tick()), 2)

    def test_forgets_unused_images(self):
        self.tick()
        self.job("docker_stack.remove", name="shop", confirm="shop", with_data=True)
        self.tick(1)
        self.assertEqual(updates.load(self.host)["images"], {})


class Words(unittest.TestCase):
    def test_registered_and_texts(self):
        self.assertIn("docker_stack.upgrade", jobkinds.SPEC)
        self.assertRaises(JobError, jobkinds.validate, "docker_stack.upgrade", {"name": "a", "x": 1})
        self.assertTrue(callable(problems.judge) and callable(image_actions.image_remove) and callable(sb.undoable))
        for lang in i18n.LANGS:
            self.assertIn("job.error.nothing_to_update", i18n.CATALOGS[lang])


UpdateBase = Base   # test_history.py 가 쓴다
del Base, StackBase, RealHost
if __name__ == "__main__":
    unittest.main()
