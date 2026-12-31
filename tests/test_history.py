"""18단계: 변경 이력과 그래프의 표시. 비밀값과 거부부터."""
import json
import os
import time
import unittest

import _path  # noqa: F401
from broker import job
from dac.engine import metrics as mt, stack_jobs as sj
from test_editor import PW, SHOP
from test_update import UpdateBase


class Base(UpdateBase):
    def setUp(self):
        super().setUp()
        self.shop(SHOP.replace("nginx:1.30", "nginx:1.29"))
        self.text = self.source()["text"]

    def source(self):
        return self.call("docker_stack.source", name="shop")["data"]

    def save(self, text, user="kim", **kw):
        p = {"name": "shop", "text": text, "exposure": "local", "create": False, "secrets": {}, "version": None, "backup": False, **kw}
        jid = self.store.submit("docker_stack.compose", p, {"user": user})
        job.Runner(self.store, self.host, self.journal).drain()
        return self.store.get(jid)

    def ok(self, *a, **kw):
        j = self.save(*a, **kw)
        self.assertEqual(j["state"], "success", (j, self.store.log(j["id"], 0)))

    def history(self):
        return self.call("docker_stack.history", name="shop")["data"]


class Deny(Base):
    def test_bad_values(self):
        for p in ({"name": "../x"}, {"name": None}, {}, {"name": "shop", "x": 1}):
            self.assertEqual(self.call("docker_stack.history", **p)["code"], "invalid_param", p)
        self.assertEqual(self.call("docker_stack.history", name="nope")["code"], "stack_not_found")

    def test_ids_of_others(self):
        self.shop("services: {a: {image: 'nginx:1.29'}}", name="two")
        self.ok(self.text.replace("Asia/Seoul", "UTC"))
        vid = self.history()[0]["id"]
        self.assertTrue(self.call("docker_stack.version", name="shop", id=vid)["ok"])
        self.assertEqual(self.call("docker_stack.version", name="two", id=vid)["code"], "version_not_found")
        for bad in ("20260101-000000-abcd", "../meta", vid + ".note"):
            self.assertFalse(self.call("docker_stack.version", name="shop", id=bad)["ok"], bad)
        self.assertEqual(self.save(self.text, version="20260101-000000-abcd")["code"], "version_not_found")

    def test_failed_ones_cannot_be_loaded(self):
        self.host.fail = {"up": 1}
        self.save(self.text.replace("Asia/Seoul", "UTC"))
        h = self.history()[0]
        self.assertFalse(h["revert"])
        self.assertEqual(self.call("docker_stack.version", name="shop", id=h["id"])["code"], "version_not_found")

    def test_secrets_are_nowhere(self):
        new = "N3w-$ecret-9"
        self.ok(self.text, secrets={"web": {"DB_PASSWORD": new}})
        self.assertEqual([(h["lines"], h["secrets"]) for h in self.history()], [([], ["web.DB_PASSWORD"])])   # 비밀값만 바뀌면 이름만
        self.ok(self.source()["text"] + f"# 옛 비밀번호는 {PW} 였다\n")
        self.ok(self.source()["text"].replace("      TZ: Asia/Seoul\n", f"      TZ: Asia/Seoul\n      API_TOKEN: {new.replace('$', '$$')}x\n"))
        self.ok(self.source()["text"].replace("TZ: Asia/Seoul", 'TZ: "***"'), secrets={"web": {"TZ": "Private/Zone"}})
        self.host.fail = {"up": 1}
        jobs = [self.save(self.source()["text"].replace("nginx:1.29", "nginx:1.29\n    labels: {a: '" + PW + "'}"))]
        out = json.dumps([self.history(), [self.store.log(j["id"], 0) for j in jobs], jobs, self.journal.entries], ensure_ascii=False)
        for x in (PW, new, "ecret-9", "Private/Zone"):
            self.assertNotIn(x, out)
        for root, _d, files in os.walk(sj._state(self.host, "shop", "versions")):
            self.assertEqual({oct(os.stat(os.path.join(root, f)).st_mode)[-3:] for f in files}, {"600"})


class Kept(Base):
    def test_who_when_what_and_result(self):
        t = time.time()
        self.ok(self.text.replace("Asia/Seoul", "UTC"))
        self.ok(self.source()["text"].replace("128m", "256m"), user="lee")
        live, redo = self.history()
        self.assertEqual((live["by"], live["result"], live["kind"], live["revert"], live["lines"]), ("lee", "live", "edit", True, [["-", "    mem_limit: 128m"], ["+", "    mem_limit: 256m"]]))
        self.assertEqual((redo["by"], redo["result"], redo["lines"]), ("kim", "recreated", [["-", "      TZ: Asia/Seoul"], ["+", "      TZ: UTC"]]))
        self.assertTrue(t <= redo["created"] <= live["created"] <= time.time())

    def test_failures_do_not_push_out_what_can_be_reverted(self):
        for i in range(7):
            self.ok(self.text.replace("Asia/Seoul", f"Z{i}"))
        good = [h["id"] for h in self.history()]
        self.host.fail = {"up": 1}
        for i in range(7):
            self.assertEqual(self.save(self.text.replace("Asia/Seoul", f"F{i}"))["code"], "undo_failed")
        h = self.history()
        self.assertEqual(([x["id"] for x in h if x["revert"]], [x["result"] for x in h if not x["revert"]]), (good, ["undo_failed"] * 5))
        self.assertEqual(len(good), 5)
        self.assertEqual(h, sorted(h, key=lambda x: -x["created"]))

    def test_undone_edit(self):
        n = []
        real = self.host.run

        def run(cmd, *a, **k):
            if "up" in cmd and not n:
                n.append(1)
                return 1, "unhealthy"
            return real(cmd, *a, **k)
        self.host.run = run
        self.assertEqual(self.save(self.text.replace("Asia/Seoul", "UTC"))["code"], "update_undone")
        self.assertEqual([(h["result"], h["lines"][1], h["by"]) for h in self.history()], [("update_undone", ["+", "      TZ: UTC"], "kim")])

    def test_updates(self):
        self.fake.release("nginx:1.29", 2)
        self.assertEqual(self.update()["state"], "success")
        h = self.history()[0]
        self.assertEqual((h["kind"], h["result"], h["images"], h["revert"]), ("update", "updated", {"web": "nginx:1.29"}, False))
        self.fake.release("nginx:1.29", 3)
        self.host.fail = {"up": 1}
        self.assertEqual(self.update()["code"], "undo_failed")
        self.assertEqual([x["result"] for x in self.history()], ["undo_failed", "updated"])

    def test_before_this_version(self):
        """예전 형식에는 누가, 결과, 바뀐 줄이 없다."""
        self.ok(self.text.replace("Asia/Seoul", "UTC"))
        self.ok(self.source()["text"].replace("UTC", "GMT"), secrets={"web": {"DB_PASSWORD": "Other-Secret1"}})
        d = sj._state(self.host, "shop", "versions")
        for f in os.listdir(d):
            with open(os.path.join(d, f)) as fh:
                v = json.load(fh)
            with open(os.path.join(d, f), "w") as fh:
                json.dump({k: v[k] for k in ("id", "created", "text", "cfg")}, fh)
        a, b = self.history()
        self.assertEqual((a["by"], a["result"], a["secrets"], a["lines"]), (None, None, ["web.DB_PASSWORD"], [["-", "      TZ: UTC"], ["+", "      TZ: GMT"]]))
        self.assertEqual(b["lines"], [["-", "      TZ: Asia/Seoul"], ["+", "      TZ: UTC"]])
        self.assertNotIn(PW, json.dumps([a, b]))

    def test_long_changes_are_cut(self):
        self.ok(self.text + "".join(f"# {i} {'x' * 500}\n" for i in range(100)))
        lines = self.history()[0]["lines"]
        self.assertEqual((len(lines), lines[-1][0], max(len(x[1]) for x in lines)), (sj.MAX_LINES + 1, "…", sj.MAX_WIDTH))


class Marks(Base):
    def setUp(self):
        super().setUp()
        self.srv.settings["metrics_db"] = self.dir + "/m.db"
        self.db = mt.Store(self.dir + "/m.db")

    def points(self, name, period="hour"):
        r = self.call("docker_metric.query", name=name, period=period)
        self.assertTrue(r["ok"], r)
        return r["data"]

    def test_limit_restarts_and_changes(self):
        now, web = time.time(), next(c for c in self.fake.containers.values() if c["_svc"] == "web")
        web["HostConfig"]["Memory"], name = 128 << 20, web["Name"][1:]
        for ago, what in ((7200, "start"), (1800, "start"), (1200, "die"), (30, "start")):
            self.db.event(int((now - ago) * 1e9), name, what, None)
        self.db.event(int((now - 900) * 1e9), "other", "start", None)
        sj.note(self.host, "shop", "kim", "update", "updated", images={"web": "nginx:1.29"})
        d = self.points(name)
        self.assertEqual((d["limit"], [m["kind"] for m in d["marks"]]), (128 << 20, ["start", "update"]))   # 업데이트로 다시 켜진 것은 하나로
        self.assertEqual([m["kind"] for m in self.points(name, "day")["marks"]], ["start", "start", "update"])

    def test_server_and_missing(self):
        for n in ("", "@dac", "gone"):
            d = self.points(n)
            self.assertEqual((d["limit"], d["marks"]), (None, []))

    def test_docker_down_still_draws(self):
        self.host.docker.sock = "/nonexistent"
        d = self.points("shop-web-1")
        self.assertEqual((d["limit"], d["marks"]), (None, []))


del Base, UpdateBase
if __name__ == "__main__":
    unittest.main()
