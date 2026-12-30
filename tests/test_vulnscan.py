"""8-2: 이미지 취약점 검사. 거부와 실패부터. 검사기는 실행하지 않고 부른 명령만 확인한다."""
import hashlib
import io
import json
import os
import tarfile
import tempfile
import time
import unittest
from unittest import mock

import _path  # noqa: F401
from dac.core import i18n
from dac.engine import hostinfo, vulnscan as vs
from fakecontainers import cid
from test_stacks import Base as StackBase, ComposeHost

IMG = "sha256:" + cid("imgnginx:1.27")
JOB = "docker_security.scan_images"


def row(vid="CVE-1", level="High", pkg="ssl", ver="1", state="fixed", fixes=("2",), url="https://x/1"):
    return json.dumps([vid, level, pkg, ver, state, list(fixes) if fixes is not None else None, url])


def packed(kind=tarfile.REGTYPE, name="grype"):
    b = io.BytesIO()
    with tarfile.open(fileobj=b, mode="w:gz") as t:
        for n, k in (("README.md", tarfile.REGTYPE), (name, kind)):
            i = tarfile.TarInfo(n)
            i.type, i.linkname = k, "/etc/passwd" if k == tarfile.SYMTYPE else ""
            i.size = 4 if k == tarfile.REGTYPE else 0
            t.addfile(i, io.BytesIO(b"tool") if i.size else None)
    return b.getvalue()


class ScanHost(ComposeHost):
    def __init__(self, *a):
        super().__init__(*a)
        self.built, self.valid, self.update_ok = time.time(), False, True
        self.lines, self.scan_rc, self.fetched, self.tool, self.saved = [row()], 0, [], packed(), None

    def fetch(self, url, path, sha256, limit):
        self.fetched.append((url, sha256))
        if self.tool is None:
            raise ValueError("checksum")
        with open(path, "wb") as f:
            f.write(self.tool)

    def run(self, cmd, log=None, timeout=60, env=None):
        if not cmd[0].endswith("systemd-run"):
            return super().run(cmd, log, timeout, env)
        self.calls.append(cmd)
        if "status" in cmd:
            return (0, "경고\n" + json.dumps({"valid": True, "built": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.built))})) if self.valid else (1, "no db")
        if "update" in cmd:
            if self.update_ok:
                self.valid, self.built = True, time.time()
            return (0, "") if self.update_ok else (1, "dial tcp: no route")
        with open(self.path(vs.HOME + "/work/image.tar"), "rb") as f:
            self.saved = f.read()
        for ln in self.lines:
            log(ln)
        return self.scan_rc, "boom" if self.scan_rc else ""


class Base(StackBase):
    def setUp(self):
        super().setUp()
        self.host = self.srv.host = ScanHost(os.path.join(self.dir, "root2"), self.host.docker)
        self.exports, old = {}, self.fake.handle

        def handle(m, path, q, b):
            if path.startswith("/images/") and path.endswith("/get"):
                return self.exports.get(path[8:-4], (200, b"TAR"))
            return old(m, path, q, b)
        self.fake.handle = handle
        self.fake.add("web")

    def ran(self, word):
        return [c for c in self.host.calls if word in c]

    def scan(self, image=None):
        return self.job(JOB, image=image)

    def listed(self):
        r = self.call("docker_security.images")
        self.assertTrue(r["ok"], r)
        return r["data"]


class Deny(Base):
    def test_bad_values(self):
        for v in ("nginx", "../x", IMG[:-1], IMG + "\n", "-o", ["x"], 5, ""):
            self.assertEqual(self.call(JOB, image=v)["code"], "invalid_param", v)
            self.assertEqual(self.call("docker_security.result", image=v)["code"], "invalid_param", v)
        for p in ({}, {"image": None, "url": "http://x"}, {"image": None, "version": "1"}):
            self.assertEqual(self.call(JOB, **p)["code"], "invalid_param")
        self.assertEqual(self.call("docker_security.clear", all=True)["code"], "invalid_param")
        self.assertEqual((self.store.ids(), self.host.calls), ([], []))

    def test_wrong_tool_is_never_run(self):
        for bad in (None, b"not a tar", packed(tarfile.SYMTYPE), packed(name="other")):
            self.host.tool = bad
            j = self.scan()
            self.assertEqual((j["state"], j["code"]), ("failed", "vuln_tool_failed"))
            self.assertEqual(self.host.calls, [])
            self.assertEqual(os.listdir(self.host.path(vs.HOME + "/work")), [])
            self.assertFalse([n for n in os.listdir(self.host.path(vs.HOME)) if n.startswith("grype")])

    def test_fetch_checks_content(self):
        with tempfile.TemporaryDirectory() as d:
            path, h, good = os.path.join(d, "x"), hostinfo.Host(d), hashlib.sha256(b"tool").hexdigest()
            for body, sha, limit, ok in ((b"tool", good, 10, True), (b"evil", good, 10, False), (b"tool", good, 3, False)):
                with mock.patch("urllib.request.OpenerDirector.open", return_value=io.BytesIO(body)):
                    if ok:
                        h.fetch("https://x/y", path, sha, limit)
                    else:
                        self.assertRaises(ValueError, h.fetch, "https://x/y", path, sha, limit)
                self.assertEqual(os.path.exists(path), ok)
                if ok:
                    os.unlink(path)
        with self.assertRaises(ValueError):
            hostinfo._HttpsOnly().redirect_request(None, None, 302, "", {}, "http://x/y")

    def test_scanner_is_confined(self):
        self.scan()
        for c in self.host.calls:
            props = [c[i + 1] for i, x in enumerate(c) if x == "-p"]
            for want in ("User=dac-scan", "NoNewPrivileges=yes", "CapabilityBoundingSet=", "ProtectSystem=strict", "PrivateTmp=yes"):
                self.assertIn(want, props)
            self.assertTrue(any(x.startswith("InaccessiblePaths=") and "/run/docker.sock" in x and "/var/lib/dac" in x for x in props))
            online = "update" in c
            self.assertEqual("PrivateNetwork=yes" in props, not online)   # 이미지를 읽을 때는 네트워크가 없다
            self.assertEqual(any(x.startswith("ReadWritePaths") for x in props), online)
            self.assertFalse(online and any("docker-archive" in x for x in c))

    def test_disk_low(self):
        self.host.free = 7 * vs.GB
        self.assertEqual(self.scan()["code"], "vuln_disk_low")
        self.assertEqual(self.ran("update"), [])
        self.host.valid, self.host.built = True, time.time() - 4 * 86400   # 쓸 수 있는 자료가 있으면 그것으로 검사한다
        self.assertEqual(self.scan()["state"], "success")
        self.assertEqual(self.ran("update"), [])
        self.host.free = 1
        self.assertEqual(self.scan()["code"], "disk_low")

    def test_db_failure(self):
        self.host.update_ok = False
        j = self.scan()
        self.assertEqual((j["code"], j["detail"]), ("vuln_db_failed", "dial tcp: no route"))

    def test_image_too_large_or_gone(self):
        self.exports[IMG] = (200, b"x" * 5000)
        with mock.patch.object(vs, "GB", 0):   # 한도 = 이미지 크기(1000)의 3배
            self.assertEqual(self.scan()["code"], "docker_error")
        self.exports[IMG] = (404, {"message": "gone"})
        self.assertEqual(self.scan()["code"], "image_not_found")
        self.assertNotIn("image.tar", os.listdir(self.host.path(vs.HOME + "/work")))

    def test_bad_output(self):
        for lines in (["[1]"], ["[broken"], [row()] * 6):
            self.host.lines = lines
            with mock.patch.object(vs, "MAX_ROWS", 5):
                self.assertEqual(self.scan()["code"], "vuln_scan_failed")
        self.assertEqual(self.listed()["images"][0]["result"]["error"], "vuln_scan_failed")
        self.assertEqual(self.call("docker_security.result", image=IMG)["code"], "scan_not_found")


class Scan(Base):
    def test_first_and_second_time(self):
        d = self.listed()
        self.assertEqual((d["images"][0]["result"], d["db"]), (None, None))
        self.host.lines = ["", row(), row(pkg="ssl-libs"), row("CVE-2", "Critical", state="wont-fix", fixes=None), row("CVE-3", "Negligible"), row("CVE-4", "Low", url="javascript:alert(1)")]
        j = self.scan()
        self.assertEqual((j["state"], j["result"]), ("success", {"scanned": 1, "failed": 0}))
        self.assertEqual(self.host.saved, b"TAR")
        self.assertEqual(self.host.fetched, [(vs.URL.format(v=vs.VERSION, arch=vs.TOOL[os.uname().machine][0]), vs.TOOL[os.uname().machine][1])])
        self.assertEqual((os.listdir(self.host.path(vs.HOME + "/work"))), ["grype.tmpl"])
        d = self.listed()
        r = d["images"][0]["result"]
        self.assertEqual((d["images"][0]["used_by"], d["images"][0]["names"]), (["web"], ["nginx:1.27"]))
        self.assertEqual((r["counts"], r["fixable"]), ({"critical": 1, "high": 1, "medium": 0, "low": 1}, {"critical": 0, "high": 1, "medium": 0, "low": 1}))
        self.assertNotIn("items", r)
        self.assertAlmostEqual(d["db"]["built"], time.time(), delta=5)
        items = self.call("docker_security.result", image=IMG)["data"]["items"]
        self.assertEqual([(v["id"], v["fix"], len(v["packages"]), v["url"]) for v in items], [("CVE-1", True, 2, "https://x/1"), ("CVE-4", True, 1, None), ("CVE-2", False, 1, "https://x/1")])
        self.scan(IMG)
        self.assertEqual((len(self.host.fetched), len(self.ran("update"))), (1, 1))   # 다시 받지 않는다
        self.host.built -= 4 * 86400
        self.scan(IMG)
        self.assertEqual(len(self.ran("update")), 2)

    def test_one_failure_does_not_stop_others(self):
        other = self.fake.image("redis:8")
        self.fake.add("cache", image="redis:8")
        self.exports[other] = (500, {"message": "x"})
        j = self.scan()
        self.assertEqual((j["state"], j["result"]), ("success", {"scanned": 1, "failed": 1}))
        self.assertEqual({r["used_by"][0]: r["result"].get("error") for r in self.listed()["images"]}, {"web": None, "cache": "docker_error"})

    def test_nothing_to_scan(self):
        self.fake.containers.clear()
        self.assertEqual(self.scan()["code"], "vuln_no_images")
        self.assertEqual(self.listed()["images"], [])

    def test_clear_and_forget(self):
        self.scan()
        old = self.host.path(f"{vs.RESULTS}/{'a' * 64}.json")
        with open(old, "w") as f:
            f.write("{}")
        self.scan()
        self.assertFalse(os.path.exists(old))
        self.assertEqual(self.job("docker_security.clear")["state"], "success")
        self.assertFalse(os.path.exists(self.host.path(vs.HOME)))
        d = self.listed()
        self.assertEqual((d["db"], d["images"][0]["result"]["counts"]["high"]), (None, 1))

    def test_many_are_cut(self):
        r = vs.summarize([row(f"CVE-{i}") for i in range(vs.KEEP_ITEMS + 5)])
        self.assertEqual((r["counts"]["high"], len(r["items"]), r["hidden"]), (vs.KEEP_ITEMS + 5, vs.KEEP_ITEMS, 5))
        self.assertEqual(vs.summarize([row(level="Low"), row(level="Critical")])["counts"], {"critical": 1, "high": 0, "medium": 0, "low": 0})

    def test_text(self):
        for lang in i18n.LANGS:
            keys = [f"vuln.level.{x}" for x in vs.LEVELS] + ["broker.scan_not_found"] + [f"job.error.{c}" for c in ("vuln_account_missing", "vuln_arch", "vuln_tool_failed", "vuln_db_failed", "vuln_disk_low", "vuln_scan_failed", "vuln_no_images", "image_not_found", "docker_error", "disk_low")]
            self.assertEqual([k for k in keys if k not in i18n.CATALOGS[lang]], [])


del StackBase

if __name__ == "__main__":
    unittest.main()
