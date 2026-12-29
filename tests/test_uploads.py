"""올린 파일 검사: 거부되어야 하는 것부터."""
import io
import os
import stat
import struct
import tempfile
import unittest
import zipfile
from unittest import mock

import _path  # noqa: F401
from dac.core import i18n
from dac.engine import uploads
from dac.engine.uploads import Upload, UploadError


def make(files, compress=zipfile.ZIP_DEFLATED):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", compress) as z:
        for k, v in files.items():
            z.writestr(k, v)
    b.seek(0)
    return b


class Reject(unittest.TestCase):
    def assertBad(self, code, b):
        with self.assertRaises(UploadError) as c:
            Upload(b).extract(os.path.join(self.dir, "x"))
        self.assertEqual(c.exception.code, code)

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = t.name

    def test_paths(self):
        for n in ("../x", "a/../../x", "/etc/x", "a\\..\\x", "C:/x", "a//x", "./x", "a\nb", "a/./b", "x" * 300):
            with self.subTest(n):
                self.assertBad("bad_path", make({"index.html": "", n: "x"}))
        self.assertEqual(os.listdir(self.dir), [])

    def test_links_and_devices(self):
        for mode in (stat.S_IFLNK, stat.S_IFCHR, stat.S_IFIFO):
            i = zipfile.ZipInfo("link")
            i.external_attr = (mode | 0o777) << 16
            self.assertBad("symlink", make({"index.html": "", i: "/etc/passwd"}))

    def test_duplicates_and_conflicts(self):
        with self.assertWarns(UserWarning):
            b = io.BytesIO()
            with zipfile.ZipFile(b, "w") as z:
                z.writestr("index.html", "1")
                z.writestr("index.html", "2")
        self.assertBad("bad_path", b)
        self.assertBad("bad_path", make({"index.html": "", "a": "", "a/b": ""}))

    def test_limits(self):
        with mock.patch.object(uploads, "MAX_TOTAL", 1000):
            self.assertBad("too_big", make({"index.html": "0" * 1001}))
        with mock.patch.object(uploads, "MAX_ZIP", 10):
            self.assertBad("too_big", make({"index.html": ""}))
        with mock.patch.object(uploads, "MAX_FILES", 2):
            self.assertBad("too_many", make({"index.html": "", "a": "", "b": ""}))

    def test_lying_size(self):
        """머리말에는 작다고 쓰고 실제로는 큰 파일도 막는다."""
        raw = make({"index.html": "0" * 5000}).getvalue()
        for sig, off in ((b"PK\x01\x02", 24), (b"PK\x03\x04", 22)):
            p = raw.index(sig) + off
            raw = raw[:p] + struct.pack("<L", 10) + raw[p + 4:]
        with self.assertRaises(UploadError):
            Upload(io.BytesIO(raw)).extract(os.path.join(self.dir, "x"))
        p = os.path.join(self.dir, "x", "index.html")
        self.assertLessEqual(os.path.getsize(p) if os.path.exists(p) else 0, 10)

    def test_broken(self):
        good = make({"index.html": "hello" * 100}).getvalue()
        self.assertBad("bad_zip", io.BytesIO(b"not a zip"))
        self.assertBad("bad_zip", io.BytesIO(good[:45] + b"\xff" * 10 + good[55:]))
        self.assertBad("empty", make({}))
        self.assertBad("empty", make({"node_modules/a.js": ""}))
        self.assertBad("unknown_kind", make({"readme.txt": ""}))
        self.assertBad("unknown_kind", make({"package.json": "{}"}))
        enc = bytearray(good)
        enc[enc.index(b"PK\x01\x02") + 8] |= 1
        self.assertBad("encrypted", io.BytesIO(bytes(enc)))


class Accept(unittest.TestCase):
    def test_site(self):
        with tempfile.TemporaryDirectory() as d:
            b = make({"내 사이트/index.html": "hi", "내 사이트/img/가.png": "x", "내 사이트/.env": "SECRET=1", "내 사이트/.git/config": "", "__MACOSX/a": "", "내 사이트/.well-known/a": ""})
            u = Upload(b)
            self.assertEqual({k: u.info[k] for k in ("kind", "files", "skipped")}, {"kind": "static", "files": 3, "skipped": 3})
            u.extract(d + "/site")
            self.assertEqual(sorted(os.listdir(d + "/site")), [".well-known", "img", "index.html"])
            self.assertEqual(stat.S_IMODE(os.stat(d + "/site/index.html").st_mode), 0o644)
            self.assertEqual(stat.S_IMODE(os.stat(d + "/site/img").st_mode), 0o755)

    def test_apps(self):
        i = Upload(make({"requirements.txt": "flask", "app.py": "app.run(host='0.0.0.0', port=5000)", "util.py": ""})).info
        self.assertEqual((i["kind"], i["entry"], i["port"], i["entries"]), ("python", "app.py", 5000, ["app.py", "util.py"]))
        i = Upload(make({"requirements.txt": "", "run_it.py": "port = 1234"})).info
        self.assertEqual((i["entry"], i["port"]), (None, None))   # 모르면 묻는다
        i = Upload(make({"package.json": '{"scripts": {"start": "node x"}}', "server.js": "a.listen(3000); b.listen(4000)", "index.html": ""})).info
        self.assertEqual((i["kind"], i["start"], i["entry"], i["port"]), ("node", True, "server.js", None))

    def test_war(self):
        for files in ({"WEB-INF/web.xml": "<x/>", "META-INF/MANIFEST.MF": "", "index.html": ""}, {"WEB-INF/classes/A.class": ""}, {"my/WEB-INF/web.xml": ""}):
            u = Upload(make(files))
            self.assertEqual((u.info["kind"], any(k[0] == "WEB-INF" for k in u.items)), ("java", True))

    def test_war_replaces_example(self):
        """올린 .war 가 예제 대신 들어가고, 실행 설정은 우리 것이 그대로 남는다."""
        from dac.engine import catalog, stack_jobs as sj
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as t:
            host = SimpleNamespace(path=lambda p: t + p)
            os.makedirs(t + sj.STACKS)
            tpl, up = catalog.load("app-java"), Upload(make({"WEB-INF/web.xml": "<x/>", "hello.jsp": "hi", "Dockerfile": "FROM evil"}))
            meta = {"name": "j", **sj._app_meta(tpl, {"entry": None, "port": None}, up)} if hasattr(sj, "_app_meta") else {"name": "j", "uploaded": True}
            sj.copy_files(host, meta, tpl, up)
            d = sj._stack_dir(host, "j")
            self.assertEqual(sorted(os.listdir(d + "/app/src")), ["Dockerfile", "WEB-INF", "hello.jsp"])
            with open(d + "/app/Dockerfile") as f:
                self.assertIn("FROM tomcat:", f.read())

    def test_texts(self):
        for lang in i18n.LANGS:
            self.assertEqual([c for c in uploads.ERRORS if f"upload.error.{c}" not in i18n.CATALOGS[lang]], [])


if __name__ == "__main__":
    unittest.main()
