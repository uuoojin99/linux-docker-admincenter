"""정책 검사: 거부되어야 하는 경우부터 시험한다 (CLAUDE.md 보안 규칙 5·6·8)."""
import copy
import os
import tempfile
import unittest

import _path  # noqa: F401
from dac.engine import policy

NAME = "dacverify-p"


def base_config(stacks_dir):
    """`docker compose config --format json` 결과 모양의 안전한 기본 설정."""
    return {
        "name": NAME,
        "services": {
            "web": {
                "image": "nginx:1.27",
                "user": "101",
                "mem_limit": "128m",
                "healthcheck": {"test": ["CMD", "true"]},
                "ports": [{"target": 80, "published": "8080", "host_ip": "127.0.0.1", "protocol": "tcp"}],
                "volumes": [
                    {"type": "bind", "source": os.path.join(stacks_dir, NAME, "site"),
                     "target": "/usr/share/nginx/html", "read_only": True},
                    {"type": "volume", "source": "data", "target": "/data"},
                ],
            }
        },
        "volumes": {"data": {"name": NAME + "_data"}},
    }


class PolicyTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.stacks = self.tmp.name
        os.makedirs(os.path.join(self.stacks, NAME, "site"))
        self.cfg = base_config(self.stacks)

    def tearDown(self):
        self.tmp.cleanup()

    def svc(self):
        return self.cfg["services"]["web"]

    def check(self, exposure="local"):
        return policy.check_compose(self.cfg, NAME, stacks_dir=self.stacks, exposure=exposure)

    def assertDenied(self, code, exposure="local"):
        res = self.check(exposure)
        codes = [v["code"] for v in res["violations"]]
        self.assertIn(code, codes, res)
        self.assertFalse(res["ok"])


class DenyServiceSettings(PolicyTestBase):
    def test_privileged(self):
        self.svc()["privileged"] = True
        self.assertDenied("privileged")

    def test_host_pid_ipc_network_uts_userns(self):
        for key, code in [("pid", "host_pid"), ("ipc", "host_ipc"), ("network_mode", "host_network"),
                          ("uts", "host_uts"), ("userns_mode", "host_userns"), ("cgroup", "host_cgroup")]:
            with self.subTest(key=key):
                self.cfg = base_config(self.stacks)
                self.svc()[key] = "host"
                self.assertDenied(code)

    def test_share_namespace_with_outside_container(self):
        for key in ("network_mode", "pid", "ipc"):
            with self.subTest(key=key):
                self.cfg = base_config(self.stacks)
                self.svc()[key] = "container:other"
                self.assertDenied("outside_namespace")

    def test_devices_and_gpus(self):
        self.svc()["devices"] = [{"source": "/dev/sda", "target": "/dev/sda", "permissions": "rwm"}]
        self.assertDenied("devices")
        self.cfg = base_config(self.stacks)
        self.svc()["device_cgroup_rules"] = ["c 1:3 mr"]
        self.assertDenied("devices")
        self.cfg = base_config(self.stacks)
        self.svc()["gpus"] = "all"
        self.assertDenied("devices")
        self.cfg = base_config(self.stacks)
        self.svc()["deploy"] = {"resources": {"reservations": {"devices": [{"capabilities": ["gpu"]}]}}}
        self.assertDenied("devices")

    def test_dangerous_capabilities(self):
        for cap in ("SYS_ADMIN", "CAP_SYS_ADMIN", "sys_ptrace", "NET_ADMIN", "SYS_MODULE", "ALL", "DAC_READ_SEARCH"):
            with self.subTest(cap=cap):
                self.cfg = base_config(self.stacks)
                self.svc()["cap_add"] = [cap]
                self.assertDenied("capability")

    def test_security_opt_disabling(self):
        for opt in ("seccomp=unconfined", "seccomp:unconfined", "apparmor=unconfined", "label=disable",
                    "systempaths=unconfined", "seccomp=/etc/custom.json"):
            with self.subTest(opt=opt):
                self.cfg = base_config(self.stacks)
                self.svc()["security_opt"] = [opt]
                self.assertDenied("security_opt")

    def test_runtime_cgroup_parent_provider(self):
        self.svc()["runtime"] = "sysbox-runc"
        self.assertDenied("runtime")
        self.cfg = base_config(self.stacks)
        self.svc()["cgroup_parent"] = "/"
        self.assertDenied("cgroup_parent")
        self.cfg = base_config(self.stacks)
        self.svc()["provider"] = {"type": "model"}
        self.assertDenied("provider")

    def test_privileged_hooks(self):
        self.svc()["post_start"] = [{"command": ["sh"], "privileged": True}]
        self.assertDenied("privileged")

    def test_volumes_from_outside(self):
        self.svc()["volumes_from"] = ["container:other"]
        self.assertDenied("volumes_from")

    def test_unknown_service_key_is_denied(self):
        # 모르는 키는 통과시키지 않는다 (새 compose 기능이 우회로가 되지 않게)
        self.svc()["some_future_key"] = True
        self.assertDenied("unknown_key")


class DenyMounts(PolicyTestBase):
    def test_docker_socket(self):
        self.svc()["volumes"].append({"type": "bind", "source": "/var/run/docker.sock",
                                      "target": "/var/run/docker.sock", "read_only": True})
        self.assertDenied("bind_outside")

    def test_bind_outside_stack(self):
        for src in ("/", "/etc", "/srv/dac/stacks/other", os.path.join(self.stacks, "other")):
            with self.subTest(src=src):
                self.cfg = base_config(self.stacks)
                self.svc()["volumes"].append({"type": "bind", "source": src, "target": "/x", "read_only": True})
                self.assertDenied("bind_outside")

    def test_bind_dotdot_escape(self):
        self.svc()["volumes"][0]["source"] = os.path.join(self.stacks, NAME, "site", "..", "..", "other")
        self.assertDenied("bind_outside")

    def test_bind_symlink_escape(self):
        link = os.path.join(self.stacks, NAME, "link")
        os.symlink("/etc", link)
        self.svc()["volumes"][0]["source"] = link
        self.assertDenied("bind_outside")

    def test_bind_writable(self):
        self.svc()["volumes"][0]["read_only"] = False
        self.assertDenied("bind_writable")
        self.cfg = base_config(self.stacks)
        del self.svc()["volumes"][0]["read_only"]
        self.assertDenied("bind_writable")

    def test_bind_propagation(self):
        self.svc()["volumes"][0]["bind"] = {"propagation": "rshared"}
        self.assertDenied("bind_option")

    def test_other_mount_types(self):
        for t in ("npipe", "cluster", "image"):
            with self.subTest(t=t):
                self.cfg = base_config(self.stacks)
                self.svc()["volumes"].append({"type": t, "source": "x", "target": "/x"})
                self.assertDenied("mount_type")

    def test_volume_bind_disguise(self):
        self.cfg["volumes"]["data"]["driver_opts"] = {"type": "none", "o": "bind", "device": "/etc"}
        self.assertDenied("volume_driver_opts")
        self.cfg = base_config(self.stacks)
        self.cfg["volumes"]["data"]["driver_opts"] = {"device": "/dev/sda1"}
        self.assertDenied("volume_driver_opts")

    def test_volume_driver_other_than_local(self):
        self.cfg["volumes"]["data"]["driver"] = "rexray/ebs"
        self.assertDenied("volume_driver")

    def test_external_volume(self):
        # 다른 서비스의 볼륨을 가져다 쓰지 못하게
        self.cfg["volumes"]["data"]["external"] = True
        self.assertDenied("volume_external")

    def test_secret_config_env_file_outside(self):
        self.cfg["secrets"] = {"s": {"file": "/etc/shadow"}}
        self.assertDenied("file_outside")
        self.cfg = base_config(self.stacks)
        self.cfg["configs"] = {"c": {"file": "/root/.ssh/id_rsa"}}
        self.assertDenied("file_outside")
        self.cfg = base_config(self.stacks)
        self.svc()["env_file"] = [{"path": "/etc/shadow"}]
        self.assertDenied("file_outside")

    def test_build_outside_and_privileged(self):
        self.svc()["build"] = {"context": "/etc"}
        self.assertDenied("build_outside")
        self.cfg = base_config(self.stacks)
        self.svc()["build"] = {"context": os.path.join(self.stacks, NAME), "network": "host"}
        self.assertDenied("build_option")
        self.cfg = base_config(self.stacks)
        self.svc()["build"] = {"context": os.path.join(self.stacks, NAME), "entitlements": ["security.insecure"]}
        self.assertDenied("build_option")
        self.cfg = base_config(self.stacks)
        self.svc()["build"] = {"context": os.path.join(self.stacks, NAME), "privileged": True}
        self.assertDenied("build_option")
        self.cfg = base_config(self.stacks)
        self.svc()["build"] = {"context": "https://github.com/x/y.git"}
        self.assertDenied("build_outside")


class DenyPortsAndNames(PolicyTestBase):
    def test_port_without_host_ip(self):
        del self.svc()["ports"][0]["host_ip"]
        self.assertDenied("port_scope")

    def test_port_all_interfaces_when_local(self):
        for ip in ("0.0.0.0", "::", "192.168.0.10"):
            with self.subTest(ip=ip):
                self.cfg = base_config(self.stacks)
                self.svc()["ports"][0]["host_ip"] = ip
                self.assertDenied("port_scope", exposure="local")

    def test_bad_exposure_value(self):
        with self.assertRaises(ValueError):
            self.check(exposure="everyone")

    def test_name_mismatch(self):
        self.cfg["name"] = "other"
        self.assertDenied("project_name")

    def test_not_a_dict(self):
        res = policy.check_compose(["x"], NAME, stacks_dir=self.stacks, exposure="local")
        self.assertFalse(res["ok"])

    def test_top_level_unknown_key(self):
        self.cfg["include"] = [{"path": "/etc/x.yaml"}]
        self.assertDenied("unknown_key")


class DenyBorrowedNames(PolicyTestBase):
    """이름만 바꿔 다른 서비스의 네트워크·저장 데이터나 호스트 네트워크에 붙는 우회."""

    def test_network_named_host_or_other_stack(self):
        for name in ("host", "none", "bridge", "other_default", NAME + "_x_default", 5):
            with self.subTest(name=name):
                self.cfg["networks"] = {"default": {"name": name}}
                self.assertDenied("network_name")

    def test_volume_of_other_stack(self):
        for name in ("other_data", "data", NAME + "_x_data", ["x"]):
            with self.subTest(name=name):
                self.cfg["volumes"] = {"data": {"name": name}}
                self.assertDenied("volume_name")

    def test_network_mode_with_network_name(self):
        for mode in ("other_default", "HOST", "ns:/proc/1/ns/net", ["host"]):
            with self.subTest(mode=mode):
                self.cfg = base_config(self.stacks)
                self.svc()["network_mode"] = mode
                self.assertDenied("network_mode")

    def test_undeclared_network(self):
        self.svc()["networks"] = {"host": None}
        self.assertDenied("network_undeclared")


class DenyBrokenShapes(PolicyTestBase):
    """모양이 이상한 값은 오류로 죽지 않고 거부한다."""

    def test_wrong_types_are_denied(self):
        for key, value in [("ports", 5), ("volumes", "x"), ("cap_add", 1), ("deploy", "x"), ("deploy", {"resources": []}),
                           ("security_opt", 1), ("env_file", 7), ("healthcheck", "x"), ("image", 5), ("build", 3),
                           ("post_start", 1), ("networks", 4)]:
            with self.subTest(key=key, value=value):
                self.cfg = base_config(self.stacks)
                self.svc()[key] = value
                self.assertFalse(self.check()["ok"])

    def test_wrong_top_types_are_denied(self):
        for key in ("volumes", "networks", "secrets", "configs"):
            with self.subTest(key=key):
                self.cfg = base_config(self.stacks)
                self.cfg[key] = [1]
                self.assertFalse(self.check()["ok"])


class DenyRunningContainer(unittest.TestCase):
    """터미널 접속 전 검사 (기존 컨테이너의 inspect 결과)."""

    def inspect(self, **host):
        hc = {"Privileged": False, "PidMode": "", "IpcMode": "private", "NetworkMode": "bridge",
              "CapAdd": None, "SecurityOpt": None, "Devices": [], "Binds": None, "UsernsMode": ""}
        hc.update(host)
        return {"HostConfig": hc, "Mounts": []}

    def test_each_danger(self):
        cases = [dict(Privileged=True), dict(PidMode="host"), dict(IpcMode="host"), dict(NetworkMode="host"),
                 dict(CapAdd=["SYS_ADMIN"]), dict(SecurityOpt=["seccomp=unconfined"]),
                 dict(Devices=[{"PathOnHost": "/dev/sda"}]), dict(UsernsMode="host")]
        for c in cases:
            with self.subTest(c=c):
                self.assertTrue(policy.check_container(self.inspect(**c)), c)

    def test_docker_socket_mount(self):
        ins = self.inspect()
        ins["Mounts"] = [{"Type": "bind", "Source": "/var/run/docker.sock", "Destination": "/var/run/docker.sock"}]
        self.assertTrue(policy.check_container(ins))
        ins["Mounts"] = [{"Type": "bind", "Source": "/run/docker.sock", "Destination": "/d.sock"}]
        self.assertTrue(policy.check_container(ins))

    def test_safe_container_passes(self):
        self.assertEqual(policy.check_container(self.inspect()), [])


class AllowSafe(PolicyTestBase):
    """거부 시험 뒤에 통과해야 하는 경우."""

    def test_base_passes(self):
        res = self.check()
        self.assertTrue(res["ok"], res)

    def test_own_network_names_pass(self):
        self.cfg["networks"] = {"default": {"name": NAME + "_default"}, "db": {"name": NAME + "_db", "internal": True}}
        self.svc()["networks"] = {"default": None, "db": None}
        self.assertTrue(self.check()["ok"], self.check())

    def test_every_code_has_text(self):
        from dac.core import i18n
        for lang in i18n.LANGS:
            for code in policy.VIOLATIONS | policy.WARNINGS:
                self.assertIn(f"policy.{code}", i18n.CATALOGS[lang], (lang, code))

    def test_lan_allows_only_private_address(self):
        for ip, ok in (("192.168.0.10", True), ("127.0.0.1", True), ("0.0.0.0", False), ("::", False), ("8.8.8.8", False), ("169.254.1.1", False), ("x", False)):
            self.svc()["ports"][0]["host_ip"] = ip
            self.assertEqual(self.check(exposure="lan")["ok"], ok, ip)

    def test_safe_capability_and_nnp(self):
        self.svc()["cap_drop"] = ["ALL"]
        self.svc()["cap_add"] = ["CHOWN", "SETUID", "SETGID", "NET_BIND_SERVICE"]
        self.svc()["security_opt"] = ["no-new-privileges:true"]
        self.assertTrue(self.check()["ok"], self.check())

    def test_warnings(self):
        s = self.svc()
        s["image"] = "nginx"
        del s["user"], s["mem_limit"], s["healthcheck"]
        res = self.check()
        self.assertTrue(res["ok"])
        codes = {w["code"] for w in res["warnings"]}
        self.assertEqual(codes, {"image_latest", "run_as_root", "no_memory_limit", "no_healthcheck"})

    def test_does_not_modify_input(self):
        before = copy.deepcopy(self.cfg)
        self.check()
        self.assertEqual(before, self.cfg)


if __name__ == "__main__":
    unittest.main()
