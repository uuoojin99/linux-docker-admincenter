"""2단계: 도커 설치·업그레이드·설정·제거 작업. 거부와 되돌리기부터. 실제 명령은 실행하지 않는다."""
import json
import os
import subprocess
import tempfile
import time
import unittest

import _path  # noqa: F401
from broker import job
from broker.server import Journal
from dac.engine import policy, registry_auth, engine_jobs as ej
from dac.engine import hostinfo, jobkinds
from dac.engine.jobs import JobError, Store
from fakehost import V1, V2, V3, FakeHost

PKGS = {p: V2 for p in hostinfo.PACKAGES}


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = t.name
        self.n = 0

    def host(self, **kw):
        self.n += 1
        return FakeHost(os.path.join(self.dir, f"root{self.n}"), **kw)

    def store(self):
        return Store(os.path.join(self.dir, "jobs"))

    def run_job(self, host, kind, **params):
        ej.validate(kind, params)
        steps = []
        return ej.JOBS[kind](host, params, ej.Progress(steps.append, lambda s: None)), steps

    def assertJobError(self, code, host, kind, **params):
        with self.assertRaises(JobError) as e:
            self.run_job(host, kind, **params)
        self.assertEqual(e.exception.code, code)

    def changed(self, host):
        return [c for c in host.calls if not (c[0].endswith("dpkg-query") or "madison" in c)]


class DenyValues(Base):
    def test_bad_params(self):
        bad = [("docker_engine.install", {"version": v, "remove_conflicts": []}) for v in
               ("latest", "5:29; rm -rf /", "--allow-downgrades", V2 + "\n", 5, "", ["x"])]
        bad += [("docker_engine.install", {"version": None, "remove_conflicts": c}) for c in
                (None, "docker.io", ["openssh-server"], ["docker.io", 5], ["docker.io", "docker.io"])]
        bad += [("docker_engine.install", {"version": None}), ("docker_engine.install", {"version": None, "remove_conflicts": [], "x": 1}),
                ("docker_engine.upgrade", {}), ("docker_engine.upgrade", {"version": None}),
                ("docker_engine.remove", {}), ("docker_engine.remove", {"confirm": "yes"}), ("docker_engine.start", {"x": 1})]
        good = {"live_restore": True, "log_max_size": "10m", "log_max_file": 3}
        for k, vals in {"live_restore": (1, "true", None), "log_max_size": ("0m", "10", "10m\n", "99999m", 10, "-1m"),
                        "log_max_file": (0, 101, "3", True)}.items():
            bad += [("docker_engine.configure", {**good, k: v}) for v in vals]
        bad += [("docker_engine.configure", {**good, "hosts": ["tcp://0.0.0.0:2375"]}), ("docker_engine.configure", {})]
        for kind, p in bad:
            with self.subTest(kind=kind, p=p), self.assertRaises(JobError) as e:
                ej.validate(kind, p)
            self.assertEqual(e.exception.code, "invalid_param")
        with self.assertRaises(JobError):
            ej.validate("shell.run", {})


class DenyInstall(Base):
    def test_unsupported_os_changes_nothing(self):
        for kw in ({"codename": "focal"}, {"os_id": "debian"}):
            h = self.host(**kw)
            self.assertJobError("os_unsupported", h, "docker_engine.install", version=None, remove_conflicts=[])
            self.assertEqual(self.changed(h), [])

    def test_conflicts_must_match_what_user_saw(self):
        h = self.host(conflicts=["docker.io", "runc"])
        self.assertJobError("conflicts_changed", h, "docker_engine.install", version=None, remove_conflicts=["docker.io"])
        self.assertEqual(self.changed(h), [])

    def test_already_installed_and_low_disk(self):
        self.assertJobError("already_installed", self.host(installed=PKGS), "docker_engine.install", version=None, remove_conflicts=[])
        h = self.host()
        h.free = 10 ** 9
        self.assertJobError("disk_low", h, "docker_engine.install", version=None, remove_conflicts=[])
        self.assertEqual(self.changed(h), [])

    def test_unknown_or_old_version(self):
        for v in ("5:29.99.0-1~ubuntu.22.04~jammy", "5:24.0.9-1~ubuntu.22.04~jammy"):
            self.assertJobError("version_unavailable", self.host(), "docker_engine.install", version=v, remove_conflicts=[])

    def test_foreign_docker_source_is_not_overwritten(self):
        h = self.host()
        with open(h.path("/etc/apt/sources.list.d/x.list"), "w") as f:
            f.write("deb http://mirror.example/docker.com jammy stable\n")
        self.run_job(h, "docker_engine.install", version=None, remove_conflicts=[])
        self.assertTrue(os.path.exists(h.path("/etc/apt/sources.list.d/docker.sources")))
        h = self.host()
        with open(h.path("/etc/apt/sources.list.d/d.list"), "w") as f:
            f.write("deb [trusted=yes] https://download.docker.com/linux/ubuntu jammy stable\n")
        self.assertJobError("source_untrusted", h, "docker_engine.install", version=None, remove_conflicts=[])

    def test_apt_failure_is_reported(self):
        h = self.host()
        h.fail = {"install": 100}
        self.assertJobError("apt_failed", h, "docker_engine.install", version=None, remove_conflicts=[])


class DenyUpgrade(Base):
    def test_no_downgrade_or_same(self):
        for v in (V1, V2):
            h = self.host(installed=PKGS)
            self.assertJobError("not_newer", h, "docker_engine.upgrade", version=v)
            self.assertEqual(self.changed(h), [])
        self.assertJobError("not_installed", self.host(), "docker_engine.upgrade", version=V3)


class ConfigRollback(Base):
    GOOD = {"live_restore": True, "log_max_size": "10m", "log_max_file": 3}

    def with_config(self, cfg):
        h = self.host(installed=PKGS)
        os.makedirs(h.path("/etc/docker"))
        self.text = json.dumps(cfg)
        with open(h.path("/etc/docker/daemon.json"), "w") as f:
            f.write(self.text)
        return h

    def read(self, h):
        with open(h.path("/etc/docker/daemon.json")) as f:
            return f.read()

    def test_invalid_config_never_applied(self):
        h = self.with_config({"x": "bad"})
        self.assertJobError("config_rejected", h, "docker_engine.configure", **self.GOOD)
        self.assertEqual(self.read(h), self.text)
        self.assertFalse([c for c in h.calls if "restart" in c])

    def test_docker_not_starting_rolls_back(self):
        h = self.with_config({"dns": ["1.1.1.1"]})
        h.containers = {"a": "running"}
        h.bad_when = lambda cfg: "log-opts" in cfg
        self.assertJobError("config_rolled_back", h, "docker_engine.configure", **self.GOOD)
        self.assertEqual(self.read(h), self.text)
        self.assertTrue(h.up)
        self.assertEqual(h.containers, {"a": "running"})

    def test_file_mode_is_not_widened(self):
        for broken in (False, True):
            h = self.with_config({"dns": ["1.1.1.1"]})
            path = h.path("/etc/docker/daemon.json")
            os.chmod(path, 0o600)
            h.bad_when = lambda cfg: broken and "log-opts" in cfg
            try:
                self.run_job(h, "docker_engine.configure", **self.GOOD)
            except JobError as e:
                self.assertTrue(broken, e.code)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            with open(path + ".dac-backup") as f:
                self.assertEqual(f.read(), self.text)
            self.assertEqual(os.stat(path + ".dac-backup").st_mode & 0o777, 0o600)

    def test_rolls_back_to_no_file(self):
        h = self.host(installed=PKGS)
        h.bad_when = lambda cfg: bool(cfg)
        self.assertJobError("config_rolled_back", h, "docker_engine.configure", **self.GOOD)
        self.assertFalse(os.path.exists(h.path("/etc/docker/daemon.json")))

    def test_rollback_failure_is_said(self):
        h = self.with_config({})
        h.bad_when = lambda cfg: True
        self.assertJobError("config_rollback_failed", h, "docker_engine.configure", **self.GOOD)

    def test_broken_file_and_other_log_driver_untouched(self):
        h = self.with_config({})
        with open(h.path("/etc/docker/daemon.json"), "w") as f:
            f.write("{broken")
        self.assertJobError("config_unreadable", h, "docker_engine.configure", **self.GOOD)
        self.assertEqual(self.read(h), "{broken")
        h = self.with_config({"log-driver": "journald"})
        self.assertJobError("config_log_driver", h, "docker_engine.configure", **self.GOOD)


class DenyQueue(Base):
    def runner(self, host=None):
        return job.Runner(self.store(), host or self.host(), Journal(stream=None))

    def test_only_one_job_at_a_time(self):
        s = self.store()
        s.submit("docker_engine.start", {}, {})
        with self.assertRaises(JobError) as e:
            s.submit("docker_engine.start", {}, {})
        self.assertEqual(e.exception.code, "job_busy")

    def test_runner_validates_again(self):
        r = self.runner()
        for kind, params in (("shell.run", {}), ("docker_engine.remove", {"confirm": "no"})):
            jid = r.store.submit(kind, params, {})
            self.assertEqual(r.drain(), 1)
            j = r.store.get(jid)
            self.assertEqual((j["state"], j["code"]), ("failed", "invalid_param"))
            self.assertEqual(r.journal.entries[-1]["result"], "denied")
        self.assertEqual(self.changed(r.host), [])

    def test_garbage_and_old_requests_are_dropped(self):
        r = self.runner()
        for name in ("x.json", "../y", "link.json"):
            try:
                with open(os.path.join(r.store.queue, os.path.basename(name)), "w") as f:
                    f.write("nope")
            except OSError:
                pass
        jid = r.store.submit("docker_engine.start", {}, {}, now=time.time() - 3600)
        r.drain()
        self.assertEqual(os.listdir(r.store.queue), [])    # 비우지 않으면 systemd 가 끝없이 다시 실행한다
        self.assertEqual(r.store.get(jid)["code"], "job_expired")
        self.assertEqual(self.changed(r.host), [])

    def test_bad_ids(self):
        s = self.store()
        for jid in ("../../etc", "", None, 5, "x" * 40, "20260101-000000-abcdef\n"):
            with self.assertRaises(JobError):
                s.get(jid)

    def test_interrupted_job_does_not_block(self):
        s = self.store()
        jid = s.submit("docker_engine.start", {}, {})
        os.unlink(os.path.join(s.queue, jid + ".json"))
        s.update(jid, state="running")          # 실행 중에 서버가 꺼진 것과 같다 (잠금을 쥔 프로세스 없음)
        self.assertEqual(s.get(jid)["state"], "interrupted")
        s.submit("docker_engine.start", {}, {})

    def test_files_are_private(self):
        s = self.store()
        jid = s.submit("docker_engine.start", {}, {})
        for p in (s.base, s.queue, os.path.join(s.base, jid)):
            self.assertEqual(os.stat(p).st_mode & 0o777, 0o700)

    def test_crash_is_recorded(self):
        r = self.runner()
        r.host.run = None
        jid = r.store.submit("docker_engine.start", {}, {})
        r.drain()
        self.assertEqual(r.store.get(jid)["code"], "internal_error")


class Texts(unittest.TestCase):
    def test_every_code_step_kind_has_text(self):
        import re
        from dac.core import i18n
        src = ""
        for f in ("dac/engine/engine_jobs.py", "dac/engine/image_actions.py", "dac/engine/stack_jobs.py", "dac/engine/compose_text.py", "dac/engine/stack_backup.py", "dac/engine/jobs.py", "dac/engine/stack_update.py", "dac/engine/volume_files.py", "dac/engine/transfer.py", "dac/engine/stack_import.py", "broker/job.py"):
            with open(os.path.join(_path.ROOT, f), encoding="utf-8") as fh:
                src += fh.read()
        codes = set(re.findall(r'JobError\("(\w+)"', src)) | set(re.findall(r'\], "(\w+)"(?!:)', src)) | {"internal_error", "job_interrupted"}
        keys = [f"job.error.{c}" for c in codes - {"job_busy", "job_not_found", "versions", "update", "upload", "download", "stop"}]
        keys += [f"job.step.{s}" for s in re.findall(r'p\.step\("(\w+)"\)', src)] + [f"job.kind.{k}" for k in jobkinds.JOBS]
        with open(os.path.join(_path.ROOT, "dac/engine/stack_import.py"), encoding="utf-8") as fh:
            src = fh.read()
        shared = set(policy.VIOLATIONS) | {"no_lan", "stack_exists"}   # 다른 문구를 함께 쓴다
        keys += [f"import.block.{c}" for c in set(re.findall(r'block\("(\w+)"', src)) - shared]
        keys += [f"import.drop.{c}" for c in re.findall(r'drop\("(\w+)"', src)] + [f"import.drop.{c}" for c in ("network_option", "network_shared", "links")] + [f"import.note.{c}" for c in re.findall(r'notes\.add\("(\w+)"', src)] + ["job.error." + c for c, _p in registry_auth.WHY] + ["import.block.already", "import.block.volume_busy", "import.block.folder"]
        self.assertGreater(len(keys), 25)
        for lang in i18n.LANGS:
            self.assertEqual([k for k in keys if k not in i18n.CATALOGS[lang]], [])
        self.assertEqual(set(ej.JOBS), set(ej.SPEC))

    def test_records_have_readable_names(self):
        """기록 화면은 docker_container.start 대신 '컨테이너 시작'을 보인다. 새 작업을 더하면 여기서 걸린다."""
        import glob
        import re
        from dac.core import i18n
        from dac.engine import actions
        src = ""
        for f in glob.glob(os.path.join(_path.ROOT, "dac", "**", "*.py"), recursive=True):
            with open(f, encoding="utf-8") as fh:
                src += fh.read()
        want = {k for k, a in actions.REGISTRY.items() if a.quiet is not True} | set(jobkinds.JOBS) | set(re.findall(r'(?:record|check_me)\((?:d, |body, )?"([a-z_]+\.[a-z_]+)"', src))
        self.assertIn("auth.login", want)
        for lang in i18n.LANGS:
            self.assertEqual(sorted(k for k in want if f"audit.action.{k}" not in i18n.CATALOGS[lang]), [])

    def test_group_word_is_one(self):
        """묶음을 '서비스'라고 부르지 않는다. 서비스는 편집기와 Compose 이야기에만 쓴다."""
        from dac.core import i18n
        self.assertEqual([k for k, v in i18n.CATALOGS["ko"].items() if "서비스" in str(v) and not k.startswith(("ed.", "import.block.")) and k != "job.error.compose_invalid"], [])


# ---------------- 정상 동작 ----------------
class Allow(Base):
    def test_install(self):
        h = self.host(conflicts=["docker.io"])
        res, steps = self.run_job(h, "docker_engine.install", version=None, remove_conflicts=["docker.io"])
        self.assertEqual(res["version"], V3)
        self.assertEqual(steps, ["conflicts", "repo", "packages", "start"])
        self.assertNotIn("docker.io", h.pkgs)
        self.assertEqual(h.held, set(hostinfo.PACKAGES))
        self.assertTrue(h.daemon()["live-restore"])
        with open(h.path("/etc/apt/sources.list.d/docker.sources")) as f:
            src = f.read()
        self.assertIn("Signed-By: /etc/apt/keyrings/docker.asc", src)
        for c in h.calls:
            self.assertTrue(c[0].startswith("/"), c)

    def test_upgrade_restores_running_containers(self):
        h = self.host(installed=PKGS)
        h.containers = {"a": "running", "b": "running", "c": "exited", "d": "running"}
        h.policies = {"b": "always"}
        h.unstartable = {"d"}
        res, _ = self.run_job(h, "docker_engine.upgrade", version=V3)
        self.assertEqual(h.containers["a"], "running")
        self.assertEqual(h.containers["c"], "exited")
        self.assertEqual(res["not_restarted"], ["d"])
        self.assertEqual(h.pkgs["docker-ce"], V3)
        self.assertEqual(h.held, set(hostinfo.PACKAGES))

    def test_configure_keeps_other_keys(self):
        h = self.host(installed=PKGS)
        os.makedirs(h.path("/etc/docker"))
        with open(h.path("/etc/docker/daemon.json"), "w") as f:
            json.dump({"dns": ["1.1.1.1"]}, f)
        self.run_job(h, "docker_engine.configure", live_restore=False, log_max_size="20m", log_max_file=5)
        self.assertEqual(h.daemon(), {"dns": ["1.1.1.1"], "live-restore": False, "log-driver": "json-file",
                                      "log-opts": {"max-size": "20m", "max-file": "5"}})
        self.assertEqual(hostinfo.read_config(h), {"live_restore": False, "log_max_size": "20m", "log_max_file": 5,
                                                   "other_keys": ["dns"]})

    def test_remove_keeps_data(self):
        h = self.host(installed=PKGS)
        self.run_job(h, "docker_engine.remove", confirm="docker")
        self.assertNotIn("docker-ce", h.pkgs)
        self.assertFalse(any("purge" in c or "autoremove" in c for c in h.calls))

    def test_check(self):
        c = hostinfo.check(self.host(installed=PKGS, conflicts=["runc"]))
        self.assertEqual((c["supported"], c["current"], c["versions"], c["conflicts"]), (True, V2, [V3, V2, V1], ["runc"]))

    def test_runner_success_and_log(self):
        r = job.Runner(self.store(), self.host(installed=PKGS), Journal(stream=None))
        jid = r.store.submit("docker_engine.start", {}, {"user": "admin"})
        r.drain()
        j = r.store.get(jid)
        self.assertEqual((j["state"], j["user"]), ("success", "admin"))
        self.assertEqual(r.journal.entries[-1]["user"], "admin")
        self.assertIsInstance(r.store.log(jid, 0)[0], str)

    def test_embedded_key_is_docker_official(self):
        with tempfile.TemporaryDirectory() as d:
            try:
                out = subprocess.run(["gpg", "--homedir", d, "--show-keys", "--with-colons", hostinfo.KEY_FILE],
                                     capture_output=True, text=True).stdout
            except FileNotFoundError:
                self.skipTest("gpg 없음")
        fprs = [ln.split(":")[9] for ln in out.splitlines() if ln.startswith("fpr")]
        self.assertEqual(fprs[0], "9DC858229FC7DD38854AE2D88D81803C0EBFCD88")
        self.assertEqual(sum(ln.startswith("pub") for ln in out.splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
