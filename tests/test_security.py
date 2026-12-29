"""8단계: 보안 점검. 완료 기준은 일부러 만든 취약한 컨테이너 10종을 모두 찾는 것."""
import json
import os
import unittest

import _path  # noqa: F401
from dac.core import i18n
from dac.engine import policy, security as sec
from fakecontainers import SECRET
from test_stacks import Base as StackBase


def bind(src, rw=True):
    return [{"Type": "bind", "Source": src, "Destination": "/x", "RW": rw}]


# 이름 → (host 설정, mounts, 찾아야 하는 코드)
WEAK = {
    "privileged": ({"Privileged": True}, None, "privileged"),
    "socket": ({}, bind("/var/run/docker.sock"), "docker_socket"),
    "hostpid": ({"PidMode": "host"}, None, "host_pid"),
    "hostnet": ({"NetworkMode": "host"}, None, "host_network"),
    "device": ({"Devices": [{"PathOnHost": "/dev/sda"}]}, None, "devices"),
    "cap": ({"CapAdd": ["SYS_ADMIN"]}, None, "capability"),
    "seccomp": ({"SecurityOpt": ["seccomp=unconfined"]}, None, "security_opt"),
    "etc": ({}, bind("/etc", False), "sensitive_bind"),
    "root": ({}, bind("/"), "sensitive_bind"),
    "db": ({"PortBindings": {"5432/tcp": [{"HostIp": "", "HostPort": "5432"}]}}, None, "db_open"),
    "ipc": ({"IpcMode": "host"}, None, "host_ipc"),
    "apparmor": ({"SecurityOpt": ["apparmor:unconfined"]}, None, "security_opt"),
}
SAFE_INFO = {"SecurityOptions": ["name=apparmor", "name=seccomp,profile=builtin", "name=cgroupns"], "RegistryConfig": {"InsecureRegistryCIDRs": ["::1/128", "127.0.0.0/8"]}}


class Security(StackBase):
    def setUp(self):
        super().setUp()
        self.info = dict(SAFE_INFO)
        old = self.fake.handle
        self.fake.handle = lambda m, path, q, b: (200, self.info) if path == "/info" else old(m, path, q, b)

    def safe(self, name, **kw):
        i = self.fake.add(name, **{"host": {"Memory": 1, "SecurityOpt": ["no-new-privileges:true"]}, **kw})
        self.fake.containers[i]["Config"].update(User="101", Env=["TZ=UTC", "DB_PASSWORD_FILE=/run/secrets/x"], Healthcheck={"Test": ["CMD", "true"]})
        return self.fake.containers[i]

    def scan(self):
        r = self.call("docker_security.scan")
        self.assertTrue(r["ok"], r)
        return r["data"]

    def test_params(self):
        self.assertEqual(self.call("docker_security.scan", container="x")["code"], "invalid_param")

    def test_ten_weak_containers(self):
        for name, (host, mounts, _code) in WEAK.items():
            self.fake.add(name, host=host, mounts=mounts)
        d = self.scan()
        found = {c["name"]: {f["code"]: f["level"] for f in c["findings"]} for c in d["containers"]}
        for name, (_h, _m, code) in WEAK.items():
            self.assertEqual(found[name].get(code), "high", name)
        self.assertGreaterEqual(len(WEAK), 10)
        self.assertEqual((d["score"], d["counts"]["high"] >= 10), (0, True))

    def test_safe_container_is_clean(self):
        """멀쩡한 것을 위험하다고 하지 않는다."""
        self.safe("ok", mounts=[{"Type": "volume", "Name": "d", "Destination": "/d", "RW": True}, *bind("/srv/dac/stacks/ok/site", False)])
        d = self.scan()
        self.assertEqual((d["score"], d["containers"][0]["findings"], d["engine"]), (100, [], []))

    def test_open_db_scope(self):
        for i, (ip, want) in enumerate((("127.0.0.1", False), ("192.168.0.10", False), ("0.0.0.0", True), ("::", True))):
            c = self.safe(f"d{i}")
            c["HostConfig"]["PortBindings"] = {"3306/tcp": [{"HostIp": ip, "HostPort": "1"}]}
            self.assertEqual("db_open" in sec.check(c), want, ip)

    def test_no_secret_values(self):
        self.fake.add("a")
        d = self.scan()
        self.assertNotIn(SECRET, json.dumps(d))
        self.assertEqual([f["detail"] for f in d["containers"][0]["findings"] if f["code"] == "password_env"], [["DB_PASSWORD"]])

    def test_small_things(self):
        c = self.safe("a")
        c["Config"].update(User="0:0", Image="reg.local:5000/app", Healthcheck={"Test": ["NONE"]})
        c["HostConfig"].update(Memory=0, SecurityOpt=None, NetworkMode="container:abc")
        c["Mounts"] = bind("/data")
        self.assertEqual(set(sec.check(c)), {"run_as_root", "image_latest", "no_healthcheck", "no_memory_limit", "no_new_privileges", "outside_namespace", "bind_writable"})
        c["Config"]["Image"] = "x@sha256:" + "a" * 64
        self.assertNotIn("image_latest", sec.check(c))
        self.assertTrue(sec.check({}))   # 비어 있어도 멈추지 않는다

    def test_engine(self):
        self.assertEqual(sec.check_engine(SAFE_INFO, "docker:x:999:\nsudo:x:27:kim\n"), {})
        bad = sec.check_engine({"Warnings": ["WARNING: API is accessible on http://0.0.0.0:2375 without encryption."], "SecurityOptions": ["name=seccomp,profile=unconfined"],
                                "RegistryConfig": {"InsecureRegistryCIDRs": ["10.0.0.0/8", "127.0.0.0/8"], "IndexConfigs": {"docker.io": {"Secure": True}, "r:5000": {"Secure": False}}}}, "docker:x:999:kim,lee")
        self.assertEqual(bad, {"api_open": [], "no_seccomp": [], "no_apparmor": [], "insecure_registry": ["10.0.0.0/8", "r:5000"], "docker_group": ["kim", "lee"]})
        self.assertEqual(set(bad), set(sec.ENGINE_CHECKS))
        os.makedirs(self.host.path("/etc"), exist_ok=True)
        with open(self.host.path("/etc/group"), "w") as f:
            f.write("docker:x:999:kim\n")
        self.assertEqual([(f["code"], f["detail"]) for f in self.scan()["engine"]], [("docker_group", ["kim"])])

    def test_container_vanishes(self):
        i = self.fake.add("gone")
        self.safe("stay")
        old = self.fake.handle
        self.fake.handle = lambda m, path, q, b: (404, {"message": "no such container"}) if path == f"/containers/{i}/json" else old(m, path, q, b)
        self.assertEqual([c["name"] for c in self.scan()["containers"]], ["stay"])

    def test_score(self):
        self.assertEqual([sec.score(x) for x in ([], ["low"] * 50, ["medium"], ["high", "medium", "low"], ["high"] * 9)], [100, 90, 92, 71, 0])

    def test_every_policy_code_is_known_and_has_text(self):
        everything = {"HostConfig": {"Privileged": True, "PidMode": "host", "IpcMode": "host", "NetworkMode": "host", "UsernsMode": "host", "UTSMode": "host", "CgroupnsMode": "host",
                                     "Devices": [1], "CapAdd": ["ALL"], "SecurityOpt": ["seccomp=unconfined"]}, "Mounts": bind("/run/docker.sock") + bind("/etc")}
        self.assertLessEqual({v["code"] for v in policy.check_container(everything)}, set(sec.CHECKS))
        for lang in i18n.LANGS:
            keys = [f"security.{c}.{k}" for c in (*sec.CHECKS, *sec.ENGINE_CHECKS) for k in ("title", "fix")] + [f"security.level.{x}" for x in sec.COST]
            self.assertEqual([k for k in keys if k not in i18n.CATALOGS[lang]], [])


del StackBase

if __name__ == "__main__":
    unittest.main()
