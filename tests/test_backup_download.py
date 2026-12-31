"""19-5단계: 백업 내려받기. 거부와 비밀번호 확인부터. 백업은 실제 tar 로 임시 폴더 안에 만든다."""
import base64
import io
import json
import os
import tarfile
import time
import unittest
from unittest import mock

import test_web
from dac.core import download, lockout
from dac.engine import stack_backup as sb, transfer
from test_update import UpdateBase


class Base(UpdateBase):
    def setUp(self):
        super().setUp()
        self.shop()
        j = self.job("docker_backup.create", name="shop")
        self.assertEqual(j["state"], "success", j)
        self.bid = j["result"]["id"]
        self.dir = sb._dir(self.host, "shop", self.bid)

    def fetch(self, name="shop", bid=None):
        return self.call("docker_backup.fetch", name=name, id=bid or self.bid)

    def read(self, d):
        out, chunks = b"", 0
        while len(out) < d["size"]:
            r = self.call("docker_transfer.read", id=d["id"], offset=len(out))
            self.assertTrue(r["ok"], r)
            out += base64.b64decode(r["data"]["data"])
            chunks += 1
        return out, chunks


class Deny(Base):
    def test_bad_values(self):
        for name, bid in (("../shop", None), ("shop", "../x"), ("shop", "20260101-000000-abcd/.."), ("other", None), ("shop", "20260101-000000-abcd")):
            r = self.fetch(name, bid)
            self.assertIn(r["code"], ("invalid_param", "backup_not_found"), (name, bid))
        self.assertEqual(self.call("docker_backup.fetch", name="shop", id=self.bid, x=1)["code"], "invalid_param")

    def test_broken_record_cannot_point_elsewhere(self):
        path = os.path.join(self.dir, "info.json")
        with open(path) as f:
            info = json.load(f)
        for bad in ("../../x", "/etc/shadow", "vol-../a.tar.gz", "x"):
            with open(path, "w") as f:
                json.dump({**info, "sums": {**info["sums"], bad: "0"}}, f)
            self.assertEqual(self.fetch()["code"], "backup_broken", bad)
        with open(path, "w") as f:
            json.dump(info, f)
        os.unlink(os.path.join(self.dir, "meta.json"))
        self.assertEqual(self.fetch()["code"], "backup_broken")

    def test_changed_or_deleted_while_reading(self):
        d = self.fetch()["data"]
        with open(os.path.join(self.dir, "compose.json"), "a") as f:
            f.write("x")
        self.assertEqual(self.call("docker_transfer.read", id=d["id"], offset=0)["code"], "transfer_changed")
        self.job("docker_backup.remove", name="shop", id=self.bid)
        self.assertEqual(self.call("docker_transfer.read", id=d["id"], offset=0)["code"], "transfer_changed")


class Read(Base):
    def test_the_file_is_an_ordinary_tar(self):
        with open(os.path.join(self.dir, "vol-data.tar.gz"), "ab") as f:   # 조각 경계를 여러 번 지나게 키운다
            f.write(os.urandom(3 * transfer.CHUNK + 777))
        d = self.fetch()["data"]
        raw, chunks = self.read(d)
        self.assertEqual((len(raw), chunks > 3, d["file"]), (d["size"], True, f"dac-shop-{self.bid}.tar"))
        with tarfile.open(fileobj=io.BytesIO(raw)) as t:
            got = {m.name: t.extractfile(m).read() for m in t.getmembers()}
        want = {}
        for n in os.listdir(self.dir):
            with open(os.path.join(self.dir, n), "rb") as f:
                want[f"shop-{self.bid}/{n}"] = f.read()
        self.assertEqual(got, want)
        self.assertEqual(self.call("docker_transfer.read", id=d["id"], offset=0)["code"], "transfer_not_found")   # 한 번만

    def test_any_offset_and_long_names(self):
        base = os.path.join(self.dir, "x")
        os.mkdir(base)
        files = []
        for n, size in (("a", 0), ("b" * 150, 1), ("c", 512), ("d", 513), ("e", 5000)):
            with open(os.path.join(base, n), "wb") as f:
                f.write(os.urandom(size))
            files.append({"name": n, "size": size})
        meta = {"size": transfer.bundle(files, "f", 5), "bundle": {"base": f"{sb.BACKUPS}/shop/{self.bid}/x", "folder": "f", "at": 5, "files": files}}
        whole = transfer._tar_bytes(self.host, meta, 0)
        self.assertEqual(len(whole), meta["size"])
        for at in (*range(0, meta["size"], 97), meta["size"]):
            self.assertEqual(transfer._tar_bytes(self.host, meta, at), whole[at:], at)
        with tarfile.open(fileobj=io.BytesIO(whole)) as t:
            self.assertEqual([m.name for m in t], [f"f/{f['name']}" for f in files])

    def test_nothing_is_copied_and_long_downloads_stay_open(self):
        with open(os.path.join(self.dir, "vol-data.tar.gz"), "ab") as f:
            f.write(os.urandom(2 * transfer.CHUNK))
        d = self.fetch()["data"]
        p = transfer.path(self.host, d["id"])
        self.assertEqual(os.listdir(p), ["meta.json"])
        os.utime(p, (1, 1))
        self.call("docker_transfer.read", id=d["id"], offset=5)
        self.assertGreater(os.stat(p).st_mtime, time.time() - 60)

    def test_cancel_gives_the_place_back(self):
        ids = [self.fetch()["data"]["id"] for _ in range(transfer.OPEN)]
        self.assertEqual(self.fetch()["code"], "transfer_busy")
        self.assertTrue(self.call("docker_transfer.cancel", id=ids[0])["ok"])
        self.assertTrue(self.fetch()["ok"])
        self.assertEqual(self.call("docker_transfer.cancel", id="../x")["code"], "invalid_param")


class Web(Base):
    def setUp(self):
        super().setUp()
        test_web.auth.set_password("admin", test_web.PW)
        lockout.reset()
        env = mock.patch.dict(os.environ, {"DAC_BROKER_SOCK": self.srv.server_address})
        env.start()
        self.addCleanup(env.stop)
        self.app = test_web.create_app({"TESTING": True})
        self.c = self.app.test_client()
        self.c.post("/login", base_url=test_web.LOCAL, data={"username": "admin", "password": test_web.PW, "csrf_token": test_web.token(self.c.get("/login", base_url=test_web.LOCAL).get_data(as_text=True))})
        self.csrf = test_web.token(self.c.get("/", base_url=test_web.LOCAL).get_data(as_text=True))

    def ask(self, **body):
        return self.c.post("/api/backups/fetch", base_url=test_web.LOCAL, json={"name": "shop", "id": self.bid, **body}, headers={"X-CSRF-Token": self.csrf})

    def test_password_is_asked_again(self):
        self.assertEqual(self.app.test_client().post("/api/backups/fetch", base_url=test_web.LOCAL, json={}).status_code, 400)   # 위조 방지 토큰이 없다
        self.assertEqual(self.app.test_client().get(f"/api/transfer/{'0' * 32}", base_url=test_web.LOCAL).status_code, 401)
        for body in ({}, {"my_password": ""}, {"my_password": "wrong-password"}, {"my_password": None}, {"my_password": 1}):
            self.assertEqual(self.ask(**body).status_code, 400, body)
        self.assertEqual(self.call("docker_transfer.read", id="0" * 32, offset=0)["code"], "transfer_not_found")
        lockout.reset()
        for _ in range(12):
            r = self.ask(my_password="wrong-password")
        self.assertEqual(r.status_code, 429)   # 비밀번호를 맞혀 볼 수 없다
        self.assertEqual(self.ask(my_password=test_web.PW).status_code, 429)

    def test_download_and_audit(self):
        r = self.ask(my_password=test_web.PW)
        self.assertEqual(r.status_code, 200, r.get_json())
        d = r.get_json()["data"]
        f = self.c.get(f"/api/transfer/{d['id']}", base_url=test_web.LOCAL)
        self.assertEqual((len(f.data), f.headers["Content-Length"]), (d["size"], str(d["size"])))
        with open(os.path.join(os.environ["DAC_HOME"], "audit.jsonl")) as fh:
            rec = [e for e in map(json.loads, fh) if e["action"] == "docker_backup.fetch"]
        self.assertEqual((rec[-1]["target"], rec[-1]["params"], rec[-1]["result"], rec[-1]["user"]), ("shop", {"backup": self.bid}, "success", "admin"))
        self.assertNotIn(test_web.PW, json.dumps(rec))

    def test_giving_up_frees_the_place(self):
        with open(os.path.join(self.dir, "vol-data.tar.gz"), "ab") as f:
            f.write(os.urandom(3 * transfer.CHUNK))
        for _ in range(download.MAX + 2):
            d = self.ask(my_password=test_web.PW).get_json()["data"]
            r = self.c.get(f"/api/transfer/{d['id']}", base_url=test_web.LOCAL, buffered=False)
            next(iter(r.response))
            r.close()
            self.assertEqual(self.call("docker_transfer.read", id=d["id"], offset=0)["code"], "transfer_not_found")


del UpdateBase
if __name__ == "__main__":
    unittest.main()
