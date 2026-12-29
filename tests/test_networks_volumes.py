"""4단계: 네트워크·볼륨·자원 정리. 거부되어야 하는 경우부터."""
import os
import unittest
from unittest import mock

import _path  # noqa: F401
from dac.engine import network_actions as na
from test_containers import Base as _Base


def vol(name):
    return [{"Type": "volume", "Name": name, "Source": "/x", "Destination": "/d", "RW": True}]


class Base(_Base):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(na, "host_routes", lambda: [na.net("10.20.0.0/16")])   # 실제 서버의 경로를 보지 않는다
        p.start()
        self.addCleanup(p.stop)

    def net(self, **kw):
        return self.call("docker_network.create", **{"name": "app", "subnet": None, "internal": False, **kw})


class Deny(Base):
    def test_bad_values(self):
        i = self.fake.add("web")
        self.fake.add_volume("v")
        bad = [("docker_network.create", {"name": "app", "subnet": None, "internal": False, **kw}) for kw in (
            {"name": "host/x"}, {"name": "App"}, {"subnet": "1.2.3.4"}, {"subnet": "8.8.8.0/24"}, {"subnet": "10.0.0.1/24"}, {"subnet": "10.0.0.0/8"},
            {"subnet": "10.0.0.0/30"}, {"subnet": "fd00::/64"}, {"subnet": "10.0.0.0/24\n"}, {"subnet": 5}, {"internal": "no"}, {"driver": "macvlan"},
            {"options": {"parent": "eth0"}})]
        bad += [("docker_network.remove", {"network": "app"}), ("docker_network.connect", {"network": "app"}),
                ("docker_network.connect", {"network": "../x", "container": i}), ("docker_network.connect", {"network": "app", "container": i, "ip": "1"}),
                ("docker_volume.create", {"name": "a/b"}), ("docker_volume.create", {"name": "a", "driver_opts": {"device": "/etc", "o": "bind"}}),
                ("docker_volume.create", {"name": "a", "driver": "nfs"}), ("docker_volume.remove", {"volume": "v"}),
                ("docker_volume.remove", {"volume": "v", "confirm": "x"}), ("docker_volume.remove", {"volume": "v", "confirm": "v", "force": True}),
                ("docker_system.prune_cache", {"all": True}), ("docker_system.prune_cache", {"volumes": True})]
        for action, p in bad:
            with self.subTest(action=action, p=p):
                self.assertCode("invalid_param", action, **p)
        self.assertEqual(self.writes(), [])

    def test_volume_in_use_cannot_be_removed(self):
        """완료 기준: 사용 중인 볼륨은 지울 수 없다. 멈춘 컨테이너가 쓰는 것도 마찬가지다."""
        for n, state in enumerate(("running", "exited", "created", "paused")):
            self.fake.add_volume(f"v{n}")
            self.fake.add(f"c{n}", state, mounts=vol(f"v{n}"))
            r = self.assertCode("volume_in_use", "docker_volume.remove", volume=f"v{n}", confirm=f"v{n}")
            self.assertEqual(r["detail"], f"c{n}")
        self.assertEqual(self.writes(), [])

    def test_system_networks(self):
        i = self.fake.add("web")
        for n in ("bridge", "host", "none"):
            self.assertCode("network_system", "docker_network.remove", network=n, confirm=n)
        for n in ("host", "none"):
            self.assertCode("policy_denied", "docker_network.connect", network=n, container=i)
        self.fake.network("lan", driver="macvlan")
        self.assertCode("policy_denied", "docker_network.connect", network="lan", container=i)
        self.assertCode("name_in_use", "docker_network.create", name="bridge", subnet=None, internal=False)
        self.assertEqual(self.writes(), [])

    def test_network_in_use_even_by_stopped(self):
        self.fake.network("app")
        i = self.fake.add("web", "exited")
        self.fake.containers[i]["NetworkSettings"]["Networks"] = {"app": {}}
        self.assertCode("network_in_use", "docker_network.remove", network="app", confirm="app")

    def test_subnet_conflicts(self):
        self.fake.network("old", "10.5.0.0/16")
        for sub, who in (("10.5.3.0/24", "old"), ("10.20.1.0/24", "10.20.0.0/16"), ("172.17.0.0/24", "bridge")):
            r = self.net(subnet=sub)
            self.assertEqual(r["code"], "subnet_conflict")
            self.assertIn(who, r["detail"])
        self.assertEqual(self.writes(), [])

    def test_volume_name_taken(self):
        self.fake.add_volume("v")
        self.assertCode("name_in_use", "docker_volume.create", name="v")

    def test_missing(self):
        i = self.fake.add("web")
        self.assertCode("network_not_found", "docker_network.connect", network="nope", container=i)
        self.assertCode("volume_not_found", "docker_volume.remove", volume="nope", confirm="nope")


class Allow(Base):
    def test_network_lifecycle(self):
        i = self.fake.add("web")
        self.assertTrue(self.net(subnet="10.6.0.0/24", internal=True)["ok"])
        n = next(x for x in self.call("docker_network.list")["data"] if x["name"] == "app")
        self.assertEqual((n["subnets"], n["internal"], n["system"], n["containers"]), (["10.6.0.0/24"], True, False, []))
        self.assertTrue(self.call("docker_network.connect", network="app", container=i)["ok"])
        n = next(x for x in self.call("docker_network.list")["data"] if x["name"] == "app")
        self.assertEqual(n["containers"], ["web"])
        self.assertTrue(self.call("docker_network.disconnect", network="app", container=i)["ok"])
        self.assertTrue(self.call("docker_network.remove", network="app", confirm="app")["ok"])
        self.assertNotIn("app", self.fake.networks)

    def test_volume_lifecycle(self):
        self.assertTrue(self.call("docker_volume.create", name="v")["ok"])
        self.assertEqual(self.fake.volumes["v"]["Labels"], {"dac.managed": "true"})
        self.assertTrue(self.call("docker_volume.remove", volume="v", confirm="v")["ok"])
        self.assertIn("force=0", self.writes()[-1][1])

    def test_cleanup_preview_matches_result(self):
        """완료 기준: 미리보기에 나온 것을 모두 지우면 그것만 사라지고 나머지는 그대로다."""
        self.fake.add("run", mounts=vol("used"))
        self.fake.add("old", "exited", image="redis:7", mounts=vol("held"))
        self.fake.image("redis:7")
        self.fake.image("unused:1")
        dangling = self.fake.image("x:1")
        self.fake.images[dangling]["RepoTags"] = []
        for v in ("used", "held", "free"):
            self.fake.add_volume(v)
        self.fake.network("spare")
        d = self.call("docker_system.cleanup_preview")["data"]
        self.assertEqual({k: sorted(x["name"] for x in d[k]) for k in ("containers", "images", "networks", "volumes")},
                         {"containers": ["old"], "images": sorted([dangling, "unused:1"]), "networks": ["spare"], "volumes": ["free"]})
        self.assertEqual((d["images"][0]["size"], d["volumes"][0]["size"], d["containers"][0]["size"], d["cache"]), (900, 42, 7, 500))
        for x in d["images"]:
            self.assertTrue(self.call("docker_image.remove", image=x["name"], confirm=x["name"])["ok"])
        for x in d["volumes"]:
            self.assertTrue(self.call("docker_volume.remove", volume=x["name"], confirm=x["name"])["ok"])
        for x in d["networks"]:
            self.assertTrue(self.call("docker_network.remove", network=x["name"], confirm=x["name"])["ok"])
        for x in d["containers"]:
            self.assertTrue(self.call("docker_container.remove", container=x["id"], confirm=x["name"])["ok"])
        self.assertEqual(self.call("docker_system.prune_cache")["data"], {"reclaimed": 500})
        self.assertEqual(sorted(self.fake.volumes), ["held", "used"])
        self.assertEqual(sorted(t for i in self.fake.images.values() for t in i["RepoTags"]), ["nginx:1.27", "redis:7"])
        self.assertEqual(sorted(self.fake.networks), ["bridge", "host", "none"])
        self.assertEqual([c["Name"] for c in self.fake.containers.values()], ["/run"])

    def test_became_used_after_preview(self):
        self.fake.add_volume("free")
        self.assertEqual(len(self.call("docker_system.cleanup_preview")["data"]["volumes"]), 1)
        self.fake.add("new", mounts=vol("free"))
        self.assertCode("volume_in_use", "docker_volume.remove", volume="free", confirm="free")


class Routes(unittest.TestCase):
    def test_reads_proc_format(self):
        text = "Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\nens33\t00000000\t0100A8C0\t3\t0\t0\t0\t00000000\nens33\t0000A8C0\t0\t1\t0\t0\t0\t00FFFFFF\n"
        self.assertEqual([str(n) for n in na.parse_routes(text)], ["192.168.0.0/24"])


del _Base
if __name__ == "__main__":
    unittest.main()
