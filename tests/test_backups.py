"""5-2단계: 백업·복원·업데이트·Compose 작성·문제 해결. 복사는 실제 tar 로 임시 폴더 안에서 한다."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest

import _path  # noqa: F401
from dac.core import i18n
from dac.engine import stack_backup as sb, stack_care, stack_jobs as sj
from test_stacks import Base, ComposeHost
from test_uploads import make

TOKEN = "ab" * 16
PORTS = 'services:\n  web:\n    image: "x:1"\n'


class DataHost(ComposeHost):
    """up·create 때 볼륨과 컨테이너를 만들고, tar 는 진짜로 실행한다."""

    def output(self, cmd, **kw):
        rc, out, err = super().output(cmd, **kw) if "PORT" in kw["env"] else (0, json.dumps({"name": cmd[cmd.index("-p") + 1], "services": {"web": {"image": "x:1", "ports": [{"target": 80, "published": "18080"}], **self.extra}},
                                                                                                "volumes": {"data": {"name": cmd[cmd.index("-p") + 1] + "_data"}}}), "")
        return rc, out, err

    def run(self, cmd, log=None, timeout=60, env=None):
        if cmd[0] == "/usr/bin/tar":
            self.calls.append(cmd)
            if "tar" in self.fail:
                return 2, "tar: disk error"
            r = subprocess.run(cmd, capture_output=True, text=True, check=False)
            return r.returncode, r.stdout + r.stderr
        rc, out = super().run(cmd, log, timeout, env)
        if rc or "compose" not in cmd:
            return rc, out
        name, op = cmd[cmd.index("-p") + 1], cmd[cmd.index("-f") + 2]
        mine = [c for c in self.fake.containers.values() if c["Config"]["Labels"].get(sj.PROJECT) == name]
        if op in ("up", "create"):
            full = f"{name}_data"
            if full not in self.fake.volumes:
                self.fake.add_volume(full, labels={"dac.managed": "true"})
                self.fake.volumes[full]["Mountpoint"] = f"/var/lib/docker/volumes/{full}/_data"
                os.makedirs(self.path(self.fake.volumes[full]["Mountpoint"]))
            if not mine:
                self.fake.add(name + "-web-1", labels={sj.PROJECT: name}, status="created")
            if op == "up":
                self._state(name, "running")
        elif op == "stop":
            self._state(name, "exited")
        elif op == "down":
            for c in mine:
                del self.fake.containers[c["Id"]]
            if "--volumes" in cmd:
                self.fake.volumes.pop(f"{name}_data", None)
                shutil.rmtree(self.path(f"/var/lib/docker/volumes/{name}_data"), ignore_errors=True)
        return rc, out

    def _state(self, name, s):
        for c in self.fake.containers.values():
            if c["Config"]["Labels"].get(sj.PROJECT) == name:
                c["State"].update(Status=s, Running=s == "running")


class Base2(Base):
    def setUp(self):
        super().setUp()
        h = DataHost(self.host.root + "2", self.host.docker)
        h.fake = self.fake
        self.host = self.srv.host = h
        self.data = h.path("/var/lib/docker/volumes/my-db_data/_data")

    def put(self, name, text):
        with open(os.path.join(self.data, name), "w") as f:
            f.write(text)

    def tree(self):
        out = {}
        for root, _d, files in os.walk(self.data):
            for f in files:
                p = os.path.join(root, f)
                out[os.path.relpath(p, self.data)] = (os.readlink(p) if os.path.islink(p) else open(p).read(), oct(os.lstat(p).st_mode))
        return out

    def ready(self, **kw):
        j = self.create(**kw)
        self.assertEqual(j["state"], "success", j)

    def backup(self):
        j = self.job("docker_backup.create", name="my-db")
        self.assertEqual(j["state"], "success", j)
        return j["result"]["id"]

    def restore(self, bid, confirm="my-db"):
        return self.job("docker_backup.restore", name="my-db", id=bid, confirm=confirm)

    def list(self):
        return self.call("docker_backup.list")["data"]

    def state(self):
        return [s["state"] for s in self.call("docker_stack.list")["data"]]

    def upload(self, files, token=TOKEN):
        d = self.host.path(sj.UPLOADS)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, token + ".zip"), "wb") as f:
            f.write(make(files).getvalue())
        return {"upload": token, "entry": None, "port": None}


class BackupDeny(Base2):
    def test_bad_values(self):
        for p in ({"name": "../a", "id": "20260101-000000-abcd", "confirm": "../a"}, {"name": "a", "id": "../../x", "confirm": "a"}, {"name": "a", "id": None, "confirm": "a"}):
            self.assertEqual(self.call("docker_backup.restore", **p)["code"], "invalid_param")
        self.assertEqual(self.call("docker_backup.remove", name="a", id="..")["code"], "invalid_param")
        self.assertEqual(self.job("docker_backup.remove", name="a", id="20260101-000000-abcd")["code"], "backup_not_found")

    def test_confirm_and_missing(self):
        self.ready()
        b = self.backup()
        self.assertEqual(self.restore(b, "x")["code"], "invalid_param")
        self.assertEqual(self.restore("20260101-000000-abcd")["code"], "backup_not_found")

    def test_changed_backup_is_refused(self):
        self.ready()
        self.put("a", "1")
        b = self.backup()
        with open(sb._dir(self.host, "my-db", b, "vol-data.tar.gz"), "ab") as f:
            f.write(b"x")
        self.put("a", "2")
        self.assertEqual(self.restore(b)["code"], "backup_broken")
        self.assertEqual((self.tree()["a"][0], self.state()), ("2", ["running"]))

    def test_volume_used_by_others(self):
        self.ready()
        self.fake.add("other", mounts=[{"Type": "volume", "Name": "my-db_data", "Destination": "/x"}])
        self.assertEqual(self.job("docker_backup.create", name="my-db")["code"], "volume_busy")
        self.assertEqual(self.state(), ["running"])

    def test_strange_volumes(self):
        self.ready()
        v = self.fake.volumes["my-db_data"]
        for change in ({"Options": {"device": "/etc", "o": "bind"}}, {"Labels": {}}, {"Driver": "nfs"}, {"Mountpoint": "/etc"}):
            old = dict(v)
            v.update(change)
            self.assertEqual(self.job("docker_backup.create", name="my-db")["code"], "data_left", change)
            v.clear()
            v.update(old)
        shutil.rmtree(self.data)
        os.symlink("/etc", self.data)
        self.assertEqual(self.job("docker_backup.create", name="my-db")["code"], "data_left")
        self.assertEqual(self.list(), [])

    def test_failed_copy_restarts_service(self):
        self.ready()
        self.host.fail = {"tar": 1}
        self.assertEqual(self.job("docker_backup.create", name="my-db")["code"], "backup_failed")
        self.assertEqual((self.state(), self.list()), (["running"], []))

    def test_restore_stops_if_name_or_port_is_taken(self):
        self.ready()
        b = self.backup()
        self.job("docker_stack.remove", name="my-db", confirm="my-db", with_data=True)
        i = self.fake.add("x", ports=[{"PublicPort": 15432, "PrivatePort": 1, "Type": "tcp"}])
        self.assertEqual(self.restore(b)["code"], "port_in_use")
        del self.fake.containers[i]
        self.fake.add_volume("my-db_data")
        self.assertEqual(self.restore(b)["code"], "data_left")


class Backup(Base2):
    def test_data_is_the_same_after_restore(self):
        """완료 기준: 백업한 DB 를 복원하면 데이터가 같다."""
        self.ready()
        self.put("a", "처음")
        os.mkdir(self.data + "/sub")
        self.put("sub/b", "x" * 100000)
        os.chmod(self.data + "/sub/b", 0o640)
        os.symlink("/etc/passwd", self.data + "/link")
        before, pw = self.tree(), self.password()
        b = self.backup()
        self.assertEqual(self.state(), ["running"])
        self.put("a", "나중")
        self.put("new", "1")
        j = self.restore(b)
        self.assertEqual(j["state"], "success", j)
        self.assertEqual((self.tree(), self.password(), self.state()), (before, pw, ["running"]))
        auto = [x for x in self.list() if x["reason"] == "before_restore"]
        self.assertEqual(self.restore(auto[0]["id"])["state"], "success")   # 복원도 되돌릴 수 있다
        self.assertEqual(self.tree()["a"][0], "나중")

    def test_restore_deleted_service(self):
        self.ready()
        self.put("a", "1")
        pw, b = self.password(), self.backup()
        self.job("docker_stack.remove", name="my-db", confirm="my-db", with_data=True)
        self.assertEqual((self.state(), os.path.exists(self.data)), ([], False))
        j = self.restore(b)
        self.assertEqual(j["state"], "success", j)
        self.assertEqual((self.tree()["a"][0], self.password(), self.state()), ("1", pw, ["running"]))

    def test_stopped_stays_stopped_and_modes(self):
        self.ready()
        self.job("docker_stack.stop", name="my-db")
        b = self.backup()
        self.assertEqual(self.state(), ["stopped"])
        d = sb._dir(self.host, "my-db", b)
        self.assertEqual(oct(os.stat(d).st_mode)[-3:], "700")
        self.assertEqual({oct(os.stat(os.path.join(d, f)).st_mode)[-3:] for f in os.listdir(d)}, {"600"})

    def test_keep_only_recent_auto(self):
        self.ready()
        self.backup()
        for _ in range(sb.KEEP_AUTO + 2):
            self.assertEqual(self.job("docker_stack.update", name="my-db", source=None)["state"], "success")
        r = [x["reason"] for x in self.list()]
        self.assertEqual((r.count("manual"), r.count("before_update")), (1, sb.KEEP_AUTO))

    def test_failed_restore_goes_back(self):
        self.ready()
        self.put("a", "1")
        b = self.backup()
        self.put("a", "2")
        real, n = self.host.run, []

        def run(cmd, *a, **k):
            if "up" in cmd:
                n.append(1)
                if len(n) == 1:
                    return 1, "unhealthy"
            return real(cmd, *a, **k)
        self.host.run = run
        j = self.restore(b)
        self.assertEqual((j["code"], j["detail"].split(":")[0]), ("restore_undone", "up_failed"))
        self.assertEqual((self.tree()["a"][0], self.state()), ("2", ["running"]))


class Update(Base2):
    def test_failed_update_goes_back(self):
        src = self.upload({"index.html": "처음"})
        self.ready(name="my-db", template="site", port=18080, source=src)
        page = os.path.join(self.host.path(sj.STACKS), "my-db", "site", "index.html")
        self.assertFalse(os.path.exists(os.path.join(self.host.path(sj.UPLOADS), TOKEN + ".zip")))
        self.put("a", "1")
        src = self.upload({"index.html": "두 번째"})
        real, n = self.host.run, []

        def run(cmd, *a, **k):
            if "up" in cmd:
                n.append(1)
                if len(n) == 1:
                    self.put("a", "새 버전이 바꾼 데이터")
                    return 1, "unhealthy"
            return real(cmd, *a, **k)
        self.host.run = run
        j = self.job("docker_stack.update", name="my-db", source=src)
        self.assertEqual(j["code"], "update_undone", j)
        self.assertEqual((open(page).read(), self.tree()["a"][0], self.state()), ("처음", "1", ["running"]))
        j = self.job("docker_stack.update", name="my-db", source=src)
        self.assertEqual((j["state"], open(page).read()), ("success", "두 번째"), j)
        self.job("docker_stack.update", name="my-db", source=None)
        self.assertEqual(open(page).read(), "두 번째")   # 템플릿만 업데이트해도 내 파일은 그대로

    def test_update_available(self):
        self.ready()
        self.assertFalse(self.call("docker_stack.list")["data"][0]["update"])
        sj._save_meta(self.host, sj.load_meta(self.host, "my-db"), release="old")
        self.assertTrue(self.call("docker_stack.list")["data"][0]["update"])
        pw = self.password()
        self.assertEqual(self.job("docker_stack.update", name="my-db", source=None)["state"], "success")
        self.assertEqual((self.call("docker_stack.list")["data"][0]["update"], self.password()), (False, pw))

    def test_app_upload(self):
        src = {**self.upload({"requirements.txt": "", "web.py": "x"}), "entry": "web.py", "port": 5000}
        for bad in ({"entry": None}, {"entry": "nope.py"}, {"port": None}):
            self.assertEqual(self.create(template="app-python", port=18080, source={**src, **bad})["code"], "invalid_param", bad)
        self.assertEqual(self.create(template="app-node", port=18080, source=src)["code"], "upload_bad")
        self.ready(template="app-python", port=18080, source=src)
        d = os.path.join(self.host.path(sj.STACKS), "my-db")
        self.assertIn('CMD ["python", "-u", "web.py"]', open(d + "/app/Dockerfile").read())
        self.assertIn("http://app:5000;", open(d + "/nginx.conf").read())
        self.assertEqual(sorted(os.listdir(d + "/app/src")), ["requirements.txt", "web.py"])

    def test_upload_file_is_not_trusted(self):
        src = self.upload({"index.html": ""})
        p = os.path.join(self.host.path(sj.UPLOADS), TOKEN + ".zip")
        os.rename(p, p + ".real")
        os.symlink(p + ".real", p)
        self.assertNotEqual(self.create(template="site", source=src)["state"], "success")
        os.unlink(p)
        os.link(p + ".real", p)
        self.assertEqual(self.create(template="site", source=src)["code"], "upload_missing")
        os.unlink(p)
        self.assertEqual(self.create(template="site", source=src)["code"], "upload_missing")
        os.mkfifo(p)
        self.assertEqual(self.create(template="site", source=src)["code"], "upload_missing")
        os.unlink(p)
        src = self.upload({"index.html": "", "../../x": ""})
        self.assertEqual((lambda j: (j["code"], j["detail"]))(self.create(template="site", source=src)), ("upload_bad", "bad_path"))
        self.assertEqual(self.state(), [])


class Compose(Base2):
    def make(self, **kw):
        return self.job("docker_stack.compose", **{"name": "mine", "text": PORTS + "# s3cr3t", "exposure": "local", "create": True, **kw})

    def test_denied(self):
        self.host.extra = {"privileged": True}
        j = self.make()
        self.assertEqual((j["code"], j["detail"]), ("policy_denied", "web: privileged"))
        self.assertFalse(os.path.exists(os.path.join(self.host.path(sj.STACKS), "mine")))
        self.assertEqual(self.composed(), [])
        self.host.extra = {"ports": [{"target": 80, "published": "18080", "host_ip": "0.0.0.0"}]}
        self.assertEqual(self.make()["detail"], "web: port_scope")
        self.host.extra = {"env_file": [{"path": "/var/lib/dac/admins.json", "required": True}]}
        self.assertEqual(self.make()["detail"], "web: file_outside")
        self.assertEqual(self.call("docker_stack.compose", name="a", text="x" * 70000, exposure="local", create=True)["code"], "invalid_param")
        self.host.extra = {}
        self.ready()
        self.assertEqual(self.make(name="my-db", create=False)["code"], "invalid_param")   # 템플릿으로 만든 것은 고치지 않는다
        self.assertEqual(self.make(name="my-db")["code"], "stack_exists")

    def test_label_file(self):
        for t in ("label_file: /x", '"label_file": /x', '"label\\x5ffile": /x', '"label\\u005Ffile": /x', '"label_\\\n   file": /x', '"\\U0000006cabel_file": /x', "{a: {label_file: [x]}}"):
            with self.subTest(t):
                j = self.make(text=PORTS + "    " + t)
                self.assertEqual((j["code"], j["detail"]), ("policy_denied", "-: file_outside"))
        self.assertEqual((self.host.rendered, os.path.exists(os.path.join(self.host.path(sj.STACKS), "mine"))), ([], False))

    def test_create_and_edit(self):
        j = self.make()
        self.assertEqual(j["state"], "success", j)
        self.assertEqual(sj.load_cfg(self.host, "mine")["services"]["web"]["ports"][0]["host_ip"], "127.0.0.1")
        self.assertIn("--no-env-resolution", self.host.rendered[-1][0] if self.host.rendered else ["--no-env-resolution"])
        self.assertNotIn("s3cr3t", json.dumps([self.journal.entries, j]))
        self.assertEqual(self.call("docker_stack.source", name="mine")["data"]["text"], PORTS + "# s3cr3t")
        s = self.call("docker_stack.list")["data"][0]
        self.assertEqual((s["kind"], s["address"], s["has_data"], s["update"]), ("custom", "127.0.0.1:18080", True, False))
        self.host.extra = {"pid": "host"}
        self.assertEqual(self.make(create=False, text="bad")["code"], "policy_denied")
        self.assertEqual((self.call("docker_stack.source", name="mine")["data"]["text"], self.state()), (PORTS + "# s3cr3t", ["running"]))
        self.host.extra = {}
        self.assertEqual(self.make(create=False, text=PORTS)["state"], "success")
        self.assertEqual([b["reason"] for b in self.list()], ["before_update"])


class Care(Base2):
    def problems(self):
        return [(x["name"], x["code"], x["fix"]) for x in self.call("docker_stack.diagnose")["data"]["problems"] if x["name"]]

    def test_causes(self):
        self.ready(exposure="lan")
        c = next(iter(self.fake.containers.values()))
        self.assertEqual(self.problems(), [])
        self.job("docker_stack.stop", name="my-db")
        self.assertEqual(self.problems(), [("my-db", "stopped", "start")])
        c["State"]["ExitCode"] = 1
        self.assertEqual(self.problems(), [("my-db", "crashed", "start")])
        c["State"]["OOMKilled"] = True
        self.assertEqual(self.problems(), [("my-db", "oom", "restart")])
        self.assertEqual(self.job("docker_stack.start", name="my-db")["state"], "success")
        c["State"].update(OOMKilled=False, ExitCode=0)
        c["_status"] = "Up (unhealthy)"
        self.assertEqual(self.problems(), [("my-db", "unhealthy", "restart")])
        c["_status"] = "Up"
        sj._save_meta(self.host, sj.load_meta(self.host, "my-db"), ip="192.168.0.99")
        self.assertEqual(self.problems(), [("my-db", "address_changed", "restart")])
        self.assertEqual(self.job("docker_stack.restart", name="my-db")["state"], "success")
        self.assertEqual((self.problems(), sj.load_meta(self.host, "my-db")["ip"]), ([], "192.168.0.10"))

    def test_log(self):
        self.ready()
        d = self.call("docker_stack.log", name="my-db")["data"]
        self.assertEqual((d[0]["container"], "err line 1" in d[0]["lines"]), ("my-db-web-1", True))
        self.assertEqual(self.call("docker_stack.log", name="nope")["code"], "stack_not_found")

    def test_texts(self):
        for lang in i18n.LANGS:
            keys = [f"problems.{c}.{k}" for c in stack_care.PROBLEMS for k in ("title", "body")]
            keys += [f"backup.reason.{r}" for r in ("manual", "before_update", "before_restore", "scheduled")]
            self.assertEqual([k for k in keys if k not in i18n.CATALOGS[lang]], [])


DataBase = Base2   # test_schedule.py 가 쓴다
del Base2, Base   # 불러온 바탕 클래스가 다시 실행되지 않게

if __name__ == "__main__":
    unittest.main()
