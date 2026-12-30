"""9-1: 예약 백업. 거부와 실패부터. 시계는 가짜로 돌리고, 복사는 실제 tar 로 임시 폴더 안에서 한다."""
import json
import os
import time
from unittest import main, mock

import _path  # noqa: F401
from test_backups import DataBase
from broker import job, schedule as ticker
from dac.core import i18n
from dac.engine import jobkinds, metrics, schedule as sc, stack_backup as sb, stack_jobs as sj
from dac.engine.jobs import JobError

HOUR, DAY = 3600, 86400


def at(d, h, m=0):
    """2027년 1월 d일. 1월 4일이 월요일이다."""
    return time.mktime((2027, 1, d, h, m, 0, 0, 0, -1))


class Base(DataBase):
    def setUp(self):
        super().setUp()
        self.now = at(1, 12)
        clock = mock.patch("time.time", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.ready()
        self.put("a", "1")

    def set(self, **kw):
        return self.call("docker_backup.schedule", **{"name": "my-db", "every": "day", "weekday": None, "hour": 3, "keep": 2, **kw})

    def tick(self, when=None):
        """10분마다 하는 확인 한 번. 할 일이 있었으면 끝난 작업을, 없었으면 None."""
        self.now = when or self.now
        jid = ticker.tick(self.host, self.store)
        if jid:
            job.Runner(self.store, self.host, self.journal).drain()
            return self.store.get(jid)
        return None

    def made(self):
        return [b for b in self.list() if b["reason"] == "scheduled"]

    def info(self):
        return self.call("docker_backup.schedules")["data"][0]

    def problems(self):
        return {p["code"] for p in self.call("docker_stack.diagnose")["data"]["problems"] if p["code"].startswith("backup")}


class Deny(Base):
    def test_bad_values(self):
        for k, vs in {"name": ("../a", "", None, "a\n", "A"), "every": ("hour", None, ["day"]), "hour": (-1, 24, "3", True, None, 3.5), "keep": (0, 31, "2", None), "weekday": (0, "x")}.items():
            for v in vs:
                self.assertEqual(self.set(**{k: v})["code"], "invalid_param", (k, v))
        for v in (None, 7, -1, "1", True):
            self.assertEqual(self.set(every="week", weekday=v)["code"], "invalid_param", v)
        self.assertEqual(self.set(extra=1)["code"], "invalid_param")
        self.assertEqual(self.set(name="other")["code"], "stack_not_found")
        self.assertEqual(self.call("docker_backup.unschedule", name="../x")["code"], "invalid_param")
        self.assertEqual(self.call("docker_backup.schedules")["data"], [])

    def test_web_cannot_start_the_internal_job(self):
        self.assertEqual(self.call("docker_backup.scheduled")["code"], "unknown_action")
        self.assertNotIn(sc.KIND, jobkinds.SPEC)
        self.assertRaises(JobError, jobkinds.validate, sc.KIND, {"name": "my-db"})


class When(Base):
    def test_slots(self):
        day, week = {"every": "day", "weekday": None, "hour": 3}, {"every": "week", "weekday": 6, "hour": 23}
        for s, now, last, nxt in ((day, at(5, 3), at(5, 3), at(6, 3)), (day, at(5, 2, 59), at(4, 3), at(5, 3)), (day, at(1, 1), at(0, 3), at(1, 3)),
                                  (week, at(10, 23), at(10, 23), at(17, 23)), (week, at(10, 22), at(3, 23), at(10, 23)), (week, at(11, 0), at(10, 23), at(17, 23))):
            self.assertEqual((sc._slot(s, now), sc._slot(s, now, 1)), (last, nxt))

    def test_once_per_slot(self):
        self.assertEqual(self.set()["data"]["next"], at(2, 3))
        self.assertIsNone(self.tick())            # 켜자마자 지난 예약을 하지 않는다
        self.assertIsNone(self.tick(at(2, 2, 50)))
        self.assertEqual(self.tick(at(2, 3))["state"], "success")
        for t in (at(2, 3, 10), at(2, 4), at(3, 2, 50)):
            self.assertIsNone(self.tick(t))
        self.assertEqual((len(self.made()), self.state(), self.info()["warning"], self.info()["next"]), (1, ["running"], None, at(3, 3)))

    def test_missed_while_off_runs_once(self):
        self.set()
        self.assertEqual(self.tick(at(9, 14, 20))["state"], "success")   # 일주일 꺼져 있었다
        self.assertIsNone(self.tick(at(9, 14, 30)))
        self.assertEqual(len(self.made()), 1)
        self.assertEqual(self.tick(at(10, 3))["state"], "success")

    def test_weekly(self):
        self.set(every="week", weekday=0)
        self.assertIsNone(self.tick(at(4, 2)))
        self.assertIsNotNone(self.tick(at(4, 3)))
        self.assertIsNone(self.tick(at(10, 3)))
        self.assertIsNotNone(self.tick(at(11, 3)))

    def test_waits_for_other_job(self):
        self.set()
        self.now = at(2, 3)
        busy = self.call("docker_backup.create", name="my-db")["data"]["job"]
        before = self.store.ids()
        self.assertIn(busy, before)
        self.assertIsNone(self.tick())
        self.assertEqual((self.store.ids(), self.info()["at"]), (before, None))   # 요청도 기록도 남기지 않는다
        job.Runner(self.store, self.host, self.journal).drain()
        self.assertEqual(self.tick(at(2, 3, 10))["state"], "success")

    def test_change_and_off(self):
        self.set()
        self.tick(at(2, 3))
        self.set(hour=9)
        self.assertIsNone(self.tick(at(2, 8)))
        self.assertIsNotNone(self.tick(at(2, 9)))
        self.assertTrue(self.call("docker_backup.unschedule", name="my-db")["ok"])
        self.assertEqual((self.tick(at(5, 9)), self.call("docker_backup.schedules")["data"], len(self.made())), (None, [], 2))


class Keep(Base):
    def test_only_old_scheduled_are_deleted(self):
        for _ in range(2):
            self.backup()
        self.set(keep=2)
        for d in range(2, 7):
            self.tick(at(d, 3))
        r = [b["reason"] for b in self.list()]
        self.assertEqual((r.count("manual"), r.count("scheduled")), (2, 2))
        self.assertEqual([time.localtime(b["created"]).tm_mday for b in self.made()], [6, 5])

    def test_updates_do_not_delete_scheduled(self):
        self.set(keep=7)
        for d in range(2, 9):
            self.tick(at(d, 3))
        for _ in range(sb.KEEP_AUTO + 1):
            self.now += 60
            sb.snapshot(self.host, sc_progress(), "my-db", "before_update")
        self.assertEqual(len(self.made()), 7)

    def test_failure_deletes_nothing(self):
        self.set(keep=1)
        self.tick(at(2, 3))
        self.host.fail["tar"] = 1
        self.tick(at(3, 3))
        self.assertEqual(len(self.made()), 1)

    def test_restore_from_scheduled(self):
        self.set()
        self.tick(at(2, 3))
        self.put("a", "2")
        self.assertEqual(self.restore(self.made()[0]["id"])["state"], "success")
        self.assertEqual(self.tree()["a"][0], "1")


def sc_progress():
    from dac.engine.engine_jobs import Progress
    return Progress(lambda s: None, lambda ln: None)


class Failure(Base):
    def test_warns_retries_three_times_then_waits(self):
        self.set()
        self.host.fail["tar"] = 1
        j = self.tick(at(2, 3))
        self.assertEqual((j["state"], j["code"], j["detail"]), ("failed", "schedule_failed", "my-db"))
        i = self.info()
        self.assertEqual((i["warning"], i["code"], i["detail"]), ("backup_failed", "backup_failed", "tar: disk error"))
        self.assertEqual((self.problems(), sc.warnings(self.host, self.now)), ({"backup_failed"}, {("backup_failed", "my-db")}))
        self.assertEqual(self.state(), ["running"])   # 실패해도 서비스는 다시 켠다
        got = [bool(self.tick(t)) for t in (at(2, 3, 10), at(2, 4), at(2, 4, 10), at(2, 5), at(2, 6), at(2, 12))]
        self.assertEqual(got, [False, True, False, True, False, False])
        del self.host.fail["tar"]
        self.assertEqual(self.tick(at(3, 3))["state"], "success")
        self.assertEqual((self.problems(), self.info()["warning"]), (set(), None))

    def test_manual_backup_clears_warning(self):
        self.set()
        self.host.fail["tar"] = 1
        self.tick(at(2, 3))
        del self.host.fail["tar"]
        self.now += 60
        self.backup()
        self.assertEqual(self.problems(), set())

    def test_backup_made_but_not_started(self):
        self.set()
        self.host.fail["up"] = 1
        self.assertEqual(self.tick(at(2, 3))["state"], "failed")
        self.assertEqual((self.info()["code"], len(self.made())), ("up_failed", 1))
        self.assertIsNone(self.tick(at(2, 4)))   # 백업은 됐으므로 되풀이하지 않는다
        self.assertEqual(self.problems(), {"backup_failed"})

    def test_power_loss_in_the_middle(self):
        self.set()
        with mock.patch.object(sb, "snapshot", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt), mock.patch.object(sb, "_again"):
            self.now = at(2, 3)
            sc.run(self.host, {}, sc_progress())
        self.host._state("my-db", "exited")
        self.assertEqual(self.state(), ["stopped"])
        self.tick(at(2, 3, 20))
        self.assertEqual((self.state(), self.info()["code"], self.problems()), (["running"], "job_interrupted", {"backup_failed"}))
        self.assertIsNone(self.tick(at(2, 3, 30)))
        self.assertEqual(self.tick(at(2, 4))["state"], "success")
        self.assertEqual(self.problems(), set())

    def test_late(self):
        self.set()
        self.now = at(2, 4, 50)
        self.assertEqual(self.problems(), set())
        self.now = at(2, 5, 10)
        self.assertEqual(self.problems(), {"backup_late"})
        os.makedirs(self.host.path("/proc"), exist_ok=True)
        with open(self.host.path("/proc/uptime"), "w") as f:   # 방금 켜졌으면 아직 늦은 것이 아니다
            f.write("300.12 100.0\n")
        self.assertEqual(self.problems(), set())

    def test_stopped_stays_stopped(self):
        self.set()
        self.job("docker_stack.stop", name="my-db")
        self.assertEqual(self.tick(at(2, 3))["state"], "success")
        self.assertEqual(self.state(), ["stopped"])

    def test_one_failure_does_not_stop_others(self):
        self.assertEqual(self.create(name="two", port=15433)["state"], "success")
        self.set()
        self.set(name="two")
        self.fake.add("intruder", mounts=[{"Type": "volume", "Name": "my-db_data"}])
        j = self.tick(at(2, 3))
        self.assertEqual((j["code"], j["detail"]), ("schedule_failed", "my-db"))
        self.assertEqual([b["name"] for b in self.made()], ["two"])

    def test_deleted_service(self):
        """지운 서비스와, 같은 이름으로 새로 만든 다른 서비스에는 이어지지 않는다."""
        self.set()
        self.job("docker_stack.remove", name="my-db", confirm="my-db", with_data=True)
        self.assertEqual((self.tick(at(2, 3)), self.problems(), self.call("docker_backup.schedules")["data"]), (None, set(), []))
        self.ready()
        self.assertIsNone(self.tick(at(3, 3)))
        self.assertEqual(self.call("docker_backup.schedules")["data"], [])

    def test_broken_files(self):
        self.set()
        with open(sc._path(self.host, "my-db", "state"), "w") as f:
            f.write("{")
        self.assertEqual(self.tick(at(2, 3))["state"], "success")
        with open(sc._path(self.host, "my-db"), "w") as f:
            f.write("")
        self.assertIsNone(self.tick(at(3, 3)))

    def test_files_are_private(self):
        self.set()
        d = self.host.path(sc.SCHEDULES)
        self.assertEqual((os.stat(d).st_mode & 0o777, os.stat(sc._path(self.host, "my-db")).st_mode & 0o777), (0o700, 0o600))
        with open(sc._path(self.host, "my-db")) as f:
            self.assertEqual(json.load(f)["stack"], sj.load_meta(self.host, "my-db")["created"])


class Texts(Base):
    def test_texts(self):
        for lang in i18n.LANGS:
            keys = [f"backup.auto.week{d}" for d in range(7)] + [f"alert.{c}.{k}" for c in metrics.ALERTS for k in ("title", "body")]
            keys += [f"job.error.{c}" for c in ("schedule_failed", "stack_not_ready", "docker_error", "internal_error", "job_interrupted", "disk_low", "volume_busy", "data_left", "down_failed", "up_failed", "backup_failed")]
            self.assertEqual([k for k in keys if k not in i18n.CATALOGS[lang]], [])


if __name__ == "__main__":
    main()
