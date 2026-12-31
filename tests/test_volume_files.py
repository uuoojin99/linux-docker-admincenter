"""19-1: 볼륨의 파일 보기·올리기·받기. 거부부터. 볼륨은 임시 폴더 안의 진짜 폴더다."""
import base64
import io
import json
import os
import stat
import tarfile
import threading
import time
import unittest
import zipfile
from unittest import mock

import _path  # noqa: F401
from broker import job
from dac.engine import jobkinds, stack_jobs as sj, transfer, volume_files as vf
from dac.engine.jobs import JobError, Store
from test_update import UpdateBase

SECRET = "Hunter2-file-body"
WEB = """services:
  web:
    image: nginx:1.29
    volumes: ["html:/usr/share/nginx/html"]
volumes: {html: {}}
"""
DB = """services:
  db:
    image: registry.example.com:5000/postgres:17
    volumes: ["data:/var/lib/postgresql/data"]
volumes: {data: {}}
"""


def zipped(entries):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data, mode in entries:
            i = zipfile.ZipInfo(name)
            i.external_attr = mode << 16
            i.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(i, data)
    return b.getvalue()


def tarred(entries):
    b = io.BytesIO()
    with tarfile.open(fileobj=b, mode="w:gz") as t:
        for name, data, kw in entries:
            m = tarfile.TarInfo(name)
            m.size = len(data)
            for k, v in kw.items():
                setattr(m, k, v)
            t.addfile(m, io.BytesIO(data))
    return b.getvalue()


class Base(UpdateBase):
    def setUp(self):
        super().setUp()
        for im in ("nginx:1.29", "registry.example.com:5000/postgres:17"):
            self.fake.pull(im)
        self.shop(WEB, "site")
        self.root = self.host.path("/var/lib/docker/volumes/site_html/_data")
        self.write("index.html", "처음")
        self.out = self.host.path("/outside")
        os.mkdir(self.out)
        with open(self.out + "/passwd", "w") as f:
            f.write(SECRET)

    def write(self, rel, data):
        p = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(data)

    def text(self, rel):
        with open(os.path.join(self.root, rel), encoding="utf-8") as f:
            return f.read()

    def tree(self):
        return sorted(os.path.relpath(os.path.join(d, x), self.root) for d, ds, fs in os.walk(self.root) for x in ds + fs)

    def ask(self, action, **p):
        """기다려서 답하는 작업: 실행기를 옆에서 돌린다."""
        stop = threading.Event()

        def work():
            while not stop.is_set():
                job.Runner(self.store, self.host, self.journal).drain()
                time.sleep(0.01)
        th = threading.Thread(target=work)
        th.start()
        try:
            return self.call(action, **{"name": "site", "volume": "html", "path": "", **p})
        finally:
            stop.set()
            th.join()

    def begin(self, fs, path="", unpack=False, **kw):
        return self.call("docker_volume.begin", **{"name": "site", "volume": "html", "path": path, "unpack": unpack, "files": [{"path": n, "size": len(d)} for n, d in fs], **kw})

    def send(self, tid, n, data, offset=0):
        return self.call("docker_transfer.part", id=tid, file=n, offset=offset, data=base64.b64encode(data).decode())

    def put(self, *files, path="", unpack=False, replace=False, name="site", volume="html"):
        r = self.begin(files, path, unpack, name=name, volume=volume)
        self.assertTrue(r["ok"], r)
        self.tid = r["data"]["id"]
        for n, (_name, d) in enumerate(files):
            if d:
                self.assertTrue(self.send(self.tid, n, d)["ok"])
        return self.job("docker_volume.upload", name=name, volume=volume, path=path, id=self.tid, replace=replace)

    def left(self):
        d = self.host.path(transfer.DIR)
        return os.listdir(d) if os.path.isdir(d) else []


class Deny(Base):
    def test_bad_places(self):
        bad = ("..", "../x", "a/../../x", "/etc", "a//b", "./a", "a/.", "a\\b", "a\nb", "a\0", "x" * 201, "/".join("a" * 21), "a/", "\ud800")
        for v in bad:
            with self.subTest(v=v[:20]):
                for kind in ("docker_volume.files", "docker_volume.fetch"):
                    self.assertEqual(self.call(kind, name="site", volume="html", path=v)["code"], "invalid_param")
                self.assertEqual(self.begin([("a", b"x")], path=v)["code"], "file_bad_path")
                self.assertEqual(self.begin([(v, b"x")])["code"], "file_bad_path")
                with self.assertRaises(JobError):   # 실행기도 다시 검사한다
                    jobkinds.validate("docker_volume.upload", {"name": "site", "volume": "html", "path": v, "id": "0" * 32, "replace": False})
        for v in ("", "../site_html", "a/b", None):
            self.assertEqual(self.call("docker_volume.files", name="site", volume=v, path="")["code"], "invalid_param")
        self.assertEqual(self.store.ids(), self.store.ids()[-1:])   # 만들 때의 작업뿐

    def test_not_our_volume(self):
        self.assertEqual(self.ask("docker_volume.files", volume="nope")["code"], "volume_not_found")
        self.assertEqual(self.ask("docker_volume.files", name="other")["code"], "stack_not_found")
        v = self.fake.volumes["site_html"]
        for change in ({"Labels": {}}, {"Options": {"type": "none", "o": "bind", "device": "/etc"}}, {"Driver": "nfs"}, {"Mountpoint": "/outside"}):
            with self.subTest(change=change), mock.patch.dict(v, change):
                self.assertEqual(self.ask("docker_volume.files")["code"], "data_left")
                self.assertEqual(self.put(("a", b"x"))["code"], "data_left")
        self.assertEqual(os.listdir(self.out), ["passwd"])

    def test_links_lead_nowhere(self):
        os.symlink(self.out, self.root + "/dir")
        os.symlink(self.out + "/passwd", self.root + "/file")
        os.symlink("index.html", self.root + "/inner")
        for p in ("file", "inner", "dir/passwd"):
            self.assertEqual(self.ask("docker_volume.fetch", path=p)["code"], "file_unsafe", p)
        self.assertEqual(self.ask("docker_volume.files", path="dir")["code"], "file_unsafe")
        for path, name in (("dir", "new"), ("", "dir/new"), ("", "file"), ("", "inner")):
            j = self.put((name, b"x"), path=path, replace=True)
            self.assertEqual(j["code"], "file_unsafe", (path, name))
        self.assertEqual(os.listdir(self.out), ["passwd"])
        with open(self.out + "/passwd") as f:
            self.assertEqual(f.read(), SECRET)
        self.assertEqual(self.text("index.html"), "처음")
        self.assertEqual({r["name"]: r["kind"] for r in self.ask("docker_volume.files")["data"]["rows"]}, {"dir": "link", "file": "link", "inner": "link", "index.html": "file"})

    def test_folder_swapped_for_a_link_while_working(self):
        """검사한 뒤 컨테이너가 폴더를 밖을 가리키는 링크로 바꾼다."""
        for when in ("_copy", "_lstat"):
            os.makedirs(self.root + "/sub", exist_ok=True)
            real, hit = getattr(vf, when), []

            def swap(*a, real=real, hit=hit):
                out = real(*a)
                if not hit:
                    hit.append(1)
                    os.rename(self.root + "/sub", self.root + "/moved")
                    os.symlink(self.out, self.root + "/sub")
                return out
            with self.subTest(when=when), mock.patch.object(vf, when, swap):
                self.assertEqual(self.put(("sub/a", b"x"), ("sub/b", b"y"))["code"], "file_unsafe")
            self.assertTrue(hit)
            self.assertEqual(os.listdir(self.out), ["passwd"])
            os.unlink(self.root + "/sub")
            os.system(f"rm -r '{self.root}/moved'")

    def test_special_files(self):
        os.mkfifo(self.root + "/pipe")
        self.assertEqual(self.ask("docker_volume.fetch", path="pipe")["code"], "file_unsafe")   # 멈추지 않는다
        self.assertEqual(self.put(("pipe", b"x"), replace=True)["code"], "file_unsafe")
        self.assertEqual(self.put(("index.html/x", b"x"))["code"], "file_unsafe")
        os.mkdir(self.root + "/d")
        self.assertEqual(self.put(("d", b"x"), replace=True)["code"], "file_is_dir")
        self.assertEqual(self.tree(), ["d", "index.html", "pipe"])

    def test_limits(self):
        f = lambda n, size: {"path": n, "size": size}   # noqa: E731
        for files, unpack, code in (([f("a", vf.FILE_MAX + 1)], False, "file_too_big"), ([f(str(i), vf.FILE_MAX) for i in range(6)], False, "files_too_big"),
                                    ([f(str(i), 0) for i in range(vf.COUNT_MAX + 1)], False, "files_too_many"), ([f("a.zip", 1), f("b.zip", 1)], True, "files_too_many"),
                                    ([f("a.zip", vf.TOTAL_MAX + 1)], True, "file_too_big"), ([f("a", -1)], False, "invalid_param"), ([f("a", True)], False, "invalid_param"), ([], False, "invalid_param"),
                                    ([f("a", 1), f("a", 1)], False, "invalid_param"), ([{"path": "a"}], False, "invalid_param")):
            self.assertEqual(self.begin([], files=files, unpack=unpack)["code"], code, files[:2])
        self.host.free = 2 ** 30
        self.assertEqual(self.begin([("a", b"x")])["code"], "files_disk_low")
        self.host.free = 2 ** 40
        with mock.patch.object(vf.sb, "SPARE", 2 ** 62), mock.patch.object(self.host, "free_bytes", lambda: 2 ** 63):   # 볼륨이 있는 디스크도 본다
            self.assertEqual(self.put(("a", b"x"))["code"], "files_disk_low")
        self.assertEqual((self.tree(), self.left()), (["index.html"], []))
        with open(self.root + "/big", "wb") as h:
            h.truncate(vf.FILE_MAX + 1)
        self.assertEqual(self.ask("docker_volume.fetch", path="big")["code"], "file_too_big")

    def test_parts(self):
        tid = self.begin([("a", b"12345"), ("b", b"")])["data"]["id"]
        good = {"id": tid, "file": 0, "offset": 0, "data": "MTI="}
        for change in ({"file": 2}, {"file": -1}, {"offset": 1}, {"offset": 6}, {"data": "?"}, {"data": None}, {"data": base64.b64encode(b"123456").decode()}, {"id": "../x"}, {"id": 5}, {"x": 1}):
            self.assertEqual(self.call("docker_transfer.part", **{**good, **change})["code"], "invalid_param", change)
        self.assertEqual(self.call("docker_transfer.part", **{**good, "id": "0" * 32})["code"], "transfer_not_found")
        self.assertEqual(self.call("docker_transfer.read", id=tid, offset=0)["code"], "transfer_not_found")   # 올리는 것을 받을 수 없다
        self.assertTrue(self.call("docker_transfer.part", **good)["ok"])
        self.assertEqual(self.call("docker_transfer.part", **good)["code"], "invalid_param")   # 같은 조각을 두 번
        self.assertEqual(self.job("docker_volume.upload", name="site", volume="html", path="", id=tid, replace=False)["code"], "transfer_incomplete")
        self.assertEqual(self.tree(), ["index.html"])

    def test_cannot_change_the_place_afterwards(self):
        r = self.begin([("a", b"x")])
        self.send(r["data"]["id"], 0, b"x")
        for change in ({"path": "sub"}, {"volume": "other"}):
            self.assertEqual(self.job("docker_volume.upload", **{"name": "site", "volume": "html", "path": "", "id": r["data"]["id"], "replace": False, **change})["code"], "invalid_param")
        self.assertEqual(self.job("docker_volume.upload", name="site", volume="html", path="", id="f" * 32, replace=False)["code"], "transfer_not_found")

    def test_too_many_open(self):
        for _ in range(transfer.OPEN):
            self.assertTrue(self.begin([("a", b"x")])["ok"])
        self.assertEqual(self.begin([("a", b"x")])["code"], "transfer_busy")
        self.assertEqual(transfer.purge(self.host, time.time() + transfer.TTL + 5), 0)
        self.assertTrue(self.begin([("a", b"x")])["ok"])

    def test_running_database(self):
        self.shop(DB, "pg")
        files = [("a", b"x")]
        r = self.begin(files, name="pg", volume="data")
        self.assertEqual((r["code"], "pg-db" in r["detail"]), ("volume_db_running", True))
        self.assertTrue(self.job("docker_stack.stop", name="pg")["state"] == "success")
        r = self.begin(files, name="pg", volume="data")
        self.send(r["data"]["id"], 0, b"x")
        self.job("docker_stack.start", name="pg")   # 올리는 사이에 켬
        self.assertEqual(self.job("docker_volume.upload", name="pg", volume="data", path="", id=r["data"]["id"], replace=False)["code"], "volume_db_running")
        self.assertEqual(self.call("docker_volume.folders", name="pg")["data"][0]["databases"][0][:5], "pg-db")

    def test_bad_archives(self):
        ok = ("ok.txt", b"x", 0o100644)
        t = lambda *e: tarred([("ok.txt", b"x", {}), *e])   # noqa: E731
        for name, data, code in (
                ("dotdot", zipped([ok, ("../x", b"x", 0)]), "file_bad_path"), ("abs", zipped([ok, ("/etc/x", b"x", 0)]), "file_bad_path"),
                ("link", zipped([ok, ("l", b"/etc/passwd", 0o120777)]), "file_unsafe"), ("setuid", zipped([ok, ("s", b"x", 0o104755)]), "file_unsafe"),
                ("setgid", zipped([ok, ("s", b"x", 0o102755)]), "file_unsafe"), ("device", zipped([ok, ("d", b"", 0o020666)]), "file_unsafe"),
                ("twice", zipped([ok]) and self._twice(), "file_bad_path"),
                ("tar dotdot", t(("a/../../x", b"x", {})), "file_bad_path"), ("tar abs", t(("/etc/x", b"x", {})), "file_bad_path"),
                ("tar link", t(("l", b"", {"type": tarfile.SYMTYPE, "linkname": "/etc"})), "file_unsafe"), ("tar hard", t(("h", b"", {"type": tarfile.LNKTYPE, "linkname": "ok.txt"})), "file_unsafe"),
                ("tar dev", t(("d", b"", {"type": tarfile.CHRTYPE})), "file_unsafe"), ("tar fifo", t(("p", b"", {"type": tarfile.FIFOTYPE})), "file_unsafe"),
                ("tar setuid", t(("s", b"x", {"mode": 0o4755})), "file_unsafe"),
                ("bomb", zipped([ok, ("z", b"\0" * (vf.FILE_MAX + 1), 0)]), "file_too_big"), ("tar bomb", t(("z", b"\0" * (vf.FILE_MAX + 1), {})), "file_too_big"),
                ("many", zipped([(f"{i}", b"", 0) for i in range(vf.COUNT_MAX + 1)]), "files_too_many"), ("tar many", tarred([(f"{i}", b"", {}) for i in range(vf.COUNT_MAX + 1)]), "files_too_many"),
                ("huge list", zipped([(f"{i}", b"", 0) for i in range(vf.COUNT_MAX * 2 + 1)]), "files_too_many"),
                ("text", b"hello", "archive_unreadable"), ("cut", zipped([ok])[:-30], "archive_unreadable"), ("tar cut", t()[:-20], "archive_unreadable"), ("PK", b"PK", "archive_unreadable")):
            with self.subTest(name=name):
                j = self.put(("a.zip", data), path="new", unpack=True, replace=True)
                self.assertEqual(j["code"], code, j)
                self.assertEqual((self.tree(), self.left()), (["index.html"], []))   # 풀다 만 것이 남지 않는다

    def _twice(self):
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z, mock.patch("warnings.warn"):
            z.writestr("a", "1")
            z.writestr("a", "2")
        return b.getvalue()

    def test_total_after_unpacking(self):
        with mock.patch.object(vf, "TOTAL_MAX", 3 * 2 ** 20), mock.patch.object(vf, "FILE_MAX", 2 ** 21):
            for data in (zipped([(str(i), b"\0" * 2 ** 20, 0) for i in range(4)]), tarred([(str(i), b"\0" * 2 ** 20, {}) for i in range(4)])):
                self.assertEqual(self.put(("a", data), unpack=True)["code"], "files_too_big")
        self.assertEqual(self.tree(), ["index.html"])

    def test_encrypted_zip(self):
        data = bytearray(zipped([("a", b"x", 0)]))
        data[6] |= 1
        data[data.rfind(b"PK\1\2") + 8] |= 1
        self.assertEqual(self.put(("a.zip", bytes(data)), unpack=True)["code"], "archive_unreadable")


class Work(Base):
    def test_look_around(self):
        self.write("css/a.css", "x")
        r = self.ask("docker_volume.files")["data"]
        self.assertEqual([(x["name"], x["kind"], x["size"]) for x in r["rows"]], [("css", "dir", None), ("index.html", "file", 6)])
        self.assertEqual([x["name"] for x in self.ask("docker_volume.files", path="css")["data"]["rows"]], ["a.css"])
        self.assertEqual(self.ask("docker_volume.files", path="none")["code"], "file_not_found")
        for i in range(vf.LIST_MAX + 5):
            self.write(f"many/{i:04}", "")
        r = self.ask("docker_volume.files", path="many")["data"]
        self.assertEqual((len(r["rows"]), r["total"]), (vf.LIST_MAX, vf.LIST_MAX + 5))
        self.assertNotIn(self.dir, json.dumps(r))   # 서버의 경로는 보이지 않는다
        self.assertEqual(self.call("docker_volume.folders", name="site")["data"], [{"key": "html", "used": [{"service": "web", "target": "/usr/share/nginx/html", "readonly": False}], "databases": []}])

    def test_strange_names(self):
        with open(os.fsencode(self.root) + b"/bad\xff", "w"):
            pass
        rows = self.ask("docker_volume.files")["data"]["rows"]
        self.assertIn(("bad\ufffd", "other"), [(r["name"], r["kind"]) for r in rows])

    def test_listing_leaves_no_job(self):
        n = len(self.store.ids())
        self.ask("docker_volume.files")
        self.assertEqual(len(self.store.ids()), n)
        self.assertFalse([e for e in self.journal.entries if e["action"] == "docker_volume.files"])

    def test_other_work_waits_for_a_listing(self):
        jid = self.store.submit("docker_volume.files", {"name": "site", "volume": "html", "path": ""}, {})
        threading.Timer(0.3, lambda: job.Runner(Store(self.store.base), self.host, self.journal).drain()).start()
        self.assertTrue(self.call("docker_stack.stop", name="site")["ok"])
        self.assertEqual(self.store.get(jid)["state"], "success")

    def test_get(self):
        big = os.urandom(transfer.CHUNK * 2 + 77)
        with open(self.root + "/한글.bin", "wb") as f:
            f.write(big)
        r = self.ask("docker_volume.fetch", path="한글.bin")["data"]
        self.assertEqual((r["file"], r["size"]), ("한글.bin", len(big)))
        got = b""
        while len(got) < r["size"]:
            got += base64.b64decode(self.call("docker_transfer.read", id=r["id"], offset=len(got))["data"]["data"])
        self.assertEqual(got, big)
        self.assertEqual(self.left(), [])
        e = [x for x in self.journal.entries if x["action"] == "docker_volume.fetch"][-1]
        self.assertEqual((e["result"], e["params"]["path"]), ("success", "한글.bin"))

    def test_put(self):
        os.chmod(self.root, 0o755)
        j = self.put(("a.txt", SECRET.encode()), ("sub/deep/b.txt", "나".encode()), ("empty", b""))
        self.assertEqual((j["state"], j["result"]["files"]), ("success", 3), j)
        self.assertEqual((self.text("a.txt"), self.text("sub/deep/b.txt"), self.text("empty")), (SECRET, "나", ""))
        st = os.stat(self.root + "/sub/deep/b.txt")
        self.assertEqual((stat.S_IMODE(st.st_mode), st.st_uid, stat.S_IMODE(os.stat(self.root + "/sub").st_mode)), (0o644, os.stat(self.root).st_uid, 0o755))
        self.assertEqual(self.left(), [])
        self.assertNotIn(SECRET, json.dumps(self.journal.entries) + self.store.log(j["id"], 0)[0] + json.dumps(j))

    def test_owner_follows_the_folder(self):
        got, real = [], os.fstat

        def owned(fd):
            st = real(fd)
            return os.stat_result([*st[:4], 101, 102, *st[6:]]) if stat.S_ISDIR(st.st_mode) else st
        with mock.patch.object(vf.os, "fchown", lambda fd, u, g: got.append((u, g))), mock.patch.object(vf.os, "fstat", owned):
            self.assertEqual(self.put(("new/a", b"x"))["state"], "success")
        self.assertEqual(got, [(101, 102)] * 2)   # 새 폴더와 파일

    def test_asks_before_replacing(self):
        os.chmod(self.root + "/index.html", 0o755)
        j = self.put(("index.html", b"new"), ("a", b"1"))
        self.assertEqual((j["code"], j["detail"], self.tree(), self.text("index.html")), ("file_exists", "index.html", ["index.html"], "처음"))
        j = self.job("docker_volume.upload", name="site", volume="html", path="", id=self.tid, replace=True)   # 다시 보내지 않는다
        self.assertEqual((j["state"], self.text("index.html"), self.text("a"), self.left()), ("success", "new", "1", []))
        self.assertEqual(stat.S_IMODE(os.stat(self.root + "/index.html").st_mode), 0o755)

    def test_setuid_is_not_kept(self):
        os.chmod(self.root + "/index.html", 0o4755)
        self.put(("index.html", b"new"), replace=True)
        self.assertEqual(stat.S_IMODE(os.stat(self.root + "/index.html").st_mode), 0o755)

    def test_broken_halfway(self):
        real, n = vf._copy, []

        def fail(*a):
            n.append(1)
            if len(n) == 2:
                raise OSError(28, "No space left on device")
            return real(*a)
        with mock.patch.object(vf, "_copy", fail):
            j = self.put(("new/a", b"1"), ("new/b", b"2"))
        self.assertEqual((j["code"], self.tree(), self.left()), ("file_failed", ["index.html"], []))

    def test_archives(self):
        kr = "사진.txt"
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            i = zipfile.ZipInfo("x" * len(kr.encode("cp949")))
            z.writestr(i, "k")
        cp = b.getvalue().replace(b"x" * len(kr.encode("cp949")), kr.encode("cp949"))
        for data, want in ((zipped([("css/", b"", 0o40755), ("css/a.css", b"a", 0o100600), ("i.html", b"i", 0), ("__MACOSX/x", b"", 0)]), ["css", "css/a.css", "i.html"]),
                           (tarred([("./", b"", {"type": tarfile.DIRTYPE}), ("./css/a.css", b"a", {"uid": 0, "mode": 0o777})]), ["css", "css/a.css"]), (cp, [kr])):
            j = self.put(("site.zip", data), path="t", unpack=True)
            self.assertEqual(j["state"], "success", j)
            self.assertEqual(self.tree(), sorted(["index.html", "t", *("t/" + x for x in want)]))
            os.system(f"rm -r '{self.root}/t'")


if __name__ == "__main__":
    unittest.main()
