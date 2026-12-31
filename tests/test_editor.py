"""13단계: 설정과 YAML 편집기. 글은 실제 `docker compose config` 로 펼친다 (도커 데몬에는 접속하지 않는다). 나머지 compose 명령은 가짜다."""
import json
import os
import subprocess
import unittest

import _path  # noqa: F401
from dac.engine import compose_text as ct, stack_jobs as sj
from dac.engine.jobs import JobError
from test_stacks import Base, ComposeHost

PW = "Hunter2-s3cr3t"
SHOP = f"""# 가게
services:
  web:
    image: nginx:1.30   # 버전
    ports:
      - "127.0.0.1:18080:80"
    environment:
      TZ: Asia/Seoul
      DB_PASSWORD: {PW}
    mem_limit: 128m
    cpus: 0.5
    restart: unless-stopped
    networks: [front, back]
  db:
    image: postgres:17
    environment:
      - POSTGRES_PASSWORD={PW}   # 비밀
      - POSTGRES_USER=app
    volumes:
      - data:/var/lib/postgresql/data
    networks:
      - back
networks:
  front:
  back:
    internal: true
volumes:
  data:
"""
KINDS = {
    "하나짜리": "services:\n  web:\n    image: nginx:1.30\n",
    "묶음": SHOP,
    "DB": "services:\n  db:\n    image: mysql:8.4\n    command: ['mysqld', '--max-connections=50']\n    environment: {MYSQL_ROOT_PASSWORD: 'p$$w', MYSQL_DATABASE: app}\n    volumes: ['data:/var/lib/mysql']\n    healthcheck:\n      test: [CMD-SHELL, 'mysqladmin ping -p$$MYSQL_ROOT_PASSWORD']\n      interval: 10s\n      start_period: 30s\nvolumes: {data: {}}\n",
    "빈칸 4개와 목록": "services:\n    app:\n        image: redis:8\n        command:\n        - redis-server\n        - --save\n        - ''\n        ports:\n        - target: 6379\n          published: '16379'\n          host_ip: 127.0.0.1\n          protocol: tcp\n        ulimits: {nofile: {soft: 1000, hard: 2000}}\n",
    "주소": "services:\n  app:\n    image: a:1\n    environment:\n      DATABASE_URL: 'postgres://app:pw12@db/app'\n      EMPTY_TOKEN: ''\n      NONE_KEY:\n    extra_hosts: ['db:10.0.0.2']\n",
    "여러 줄": "services:\n  app:\n    image: a:1\n    environment:\n      PRIVATE_KEY: |\n        -----BEGIN\n        abc def\n        -----END\n      AFTER: b\n    user: '1000:1000'\n    working_dir: /app\n    tmpfs: [/tmp]\n    read_only: true\n",
    "앵커": f"x-env: &env\n  API_KEY: '{PW}'\n  LEVEL: info\nservices:\n  a:\n    image: a:1\n    environment:\n      <<: *env\n      ROLE: a\n  b:\n    image: a:1\n    environment: *env\n",
    "deploy": "services:\n  w:\n    image: a:1\n    deploy: {replicas: 2, resources: {limits: {memory: 64M, cpus: '0.5'}}}\n    cap_drop: [ALL]\n    cap_add: [CHOWN]\n    security_opt: ['no-new-privileges:true']\n    stop_grace_period: 30s\n    init: true\n",
    "빌드": "services:\n  app:\n    build:\n      context: .\n      dockerfile_inline: |\n        FROM alpine:3\n        RUN true\n      args: {VERSION: '1'}\n    labels: {team: a, 'x.y': 'true'}\n",
    "파일": "services:\n  web:\n    image: caddy:2\n    volumes: ['./site:/srv:ro', 'data:/data', {type: tmpfs, target: /run}]\n    secrets: [cert]\n    logging: {driver: json-file, options: {max-size: 10m}}\nsecrets: {cert: {file: ./secrets/cert}}\nvolumes: {data: {labels: {a: b}}}\n",
    "udp 와 범위": "services:\n  dns:\n    image: a:1\n    ports: ['127.0.0.1:10053:53/udp', '127.0.0.1:19000-19002:9000-9002']\n    depends_on: {x: {condition: service_started}}\n  x:\n    image: b:1\n    sysctls: {net.core.somaxconn: 1024}\n",
}


class RealHost(ComposeHost):
    def output(self, cmd, *, env, user=None, cwd="/", timeout=60):
        self.rendered.append((cmd, env, user))
        r = subprocess.run(cmd, env=env, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False)
        return r.returncode, r.stdout, r.stderr

    def run(self, cmd, log=None, timeout=60, env=None):
        """up 은 compose 처럼 서비스마다 컨테이너를 만들고, 바뀐 것만 새 컨테이너로 바꾼다."""
        rc, out = super().run(cmd, log, timeout, env)
        op = cmd[cmd.index("-f") + 2] if "compose" in cmd else None
        if not rc and op == "down":
            for c in [c for c in self.fake.containers.values() if c["Config"]["Labels"].get(sj.PROJECT) == cmd[cmd.index("-p") + 1]]:
                del self.fake.containers[c["Id"]]
        if rc or op != "up":
            return rc, out
        name, args = cmd[cmd.index("-p") + 1], cmd[cmd.index("300") + 1:]
        with open(cmd[cmd.index("-f") + 1]) as f:
            services = json.load(f)["services"]
        self.n = getattr(self, "n", 0)
        for c in list(self.fake.containers.values()):
            if c["Config"]["Labels"].get(sj.PROJECT) == name and c["_svc"] not in services:
                del self.fake.containers[c["Id"]]
        for svc, s in services.items():
            now = next((c for c in self.fake.containers.values() if c["Config"]["Labels"].get(sj.PROJECT) == name and c["_svc"] == svc), None)
            if [a for a in args if not a.startswith("-")] and svc not in args or now and now["_cfg"] == s:
                continue
            if now:
                del self.fake.containers[now["Id"]]
            self.n += 1
            i = self.fake.add(s.get("container_name") or f"{name}-{svc}-{self.n}", self.crash.get(s.get("image"), "running"), labels={sj.PROJECT: name, "com.docker.compose.service": svc, "dac.managed": "true"},
                              ports=[{"IP": p["host_ip"], "PublicPort": int(p["published"]), "PrivatePort": p["target"], "Type": p["protocol"]} for p in s.get("ports", [])])
            self.fake.containers[i].update(_svc=svc, _cfg=s)
            if s.get("image") in self.crash:
                self.fake.containers[i]["State"]["ExitCode"] = 1
        return rc, out


@unittest.skipUnless(os.path.exists(sj.COMPOSE[0]), "docker CLI 없음")
class EditBase(Base):
    def setUp(self):
        super().setUp()
        h = RealHost(self.host.root + "2", self.host.docker)
        h.fake, h.crash = self.fake, {}
        self.host = self.srv.host = h

    def save(self, text, name="shop", create=False, **kw):
        return self.job("docker_stack.compose", **{"name": name, "text": text, "exposure": "local", "create": create, "secrets": {}, "version": None, "backup": False, **kw})

    def ok(self, *a, **kw):
        j = self.save(*a, **kw)
        self.assertEqual(j["state"], "success", (j, self.store.log(j["id"], 0)))
        return j["result"]["applied"]

    def source(self, name="shop"):
        return self.call("docker_stack.source", name=name)["data"]

    def cfg(self, name="shop"):
        return sj.load_cfg(self.host, name)

    def ids(self):
        return {c["_svc"]: c["Id"] for c in self.fake.containers.values() if "_svc" in c}

    def file(self, name="shop"):
        with open(os.path.join(self.host.path(sj.STACKS), name, "compose.yaml")) as f:
            return f.read()


class Deny(EditBase):
    def setUp(self):
        super().setUp()
        self.ok(SHOP, create=True)
        self.host.calls.clear()

    def refused(self, code, text, detail=None, **kw):
        before = self.file(), self.cfg(), self.ids(), sj.load_meta(self.host, "shop")
        j = self.save(text, **kw)
        self.assertEqual((j["state"], j["code"]), ("failed", code), j)
        if detail:
            self.assertIn(detail, j["detail"])
        self.assertEqual((self.file(), self.cfg(), self.ids(), sj.load_meta(self.host, "shop"), self.composed()), (*before, []))

    def test_forbidden_settings(self):
        t = self.source()["text"]
        web = lambda s: t.replace("    mem_limit: 128m\n", f"    mem_limit: 128m\n    {s}\n")   # noqa: E731
        for s, code in (("privileged: true", "privileged"), ("volumes: ['/var/run/docker.sock:/var/run/docker.sock:ro']", "bind_outside"), ("volumes: ['/etc:/x:ro']", "bind_outside"), ("volumes: ['./a:/x']", "bind_writable"),
                        ("network_mode: host", "host_network"), ("pid: host", "host_pid"), ("ipc: host", "host_ipc"), ("devices: ['/dev/sda:/dev/sda']", "devices"), ("cap_add: [SYS_ADMIN]", "capability"),
                        ("security_opt: ['seccomp=unconfined']", "security_opt"), ("security_opt: ['apparmor:unconfined']", "security_opt"), ("env_file: /etc/passwd", "file_outside")):
            with self.subTest(s):
                self.refused("policy_denied", web(s).replace("    networks: [front, back]\n", "") if "network_mode" in s else web(s), code)
        self.refused("policy_denied", t.replace("  data:\n", "  data: {driver_opts: {type: none, o: bind, device: /etc}}\n"), "volume_driver_opts")
        self.refused("policy_denied", t + "x: {label_file: a}\n", "file_outside")
        self.refused("compose_invalid", t.replace("image: nginx:1.30", "imagee: x"))

    def test_ports_are_never_wider_than_chosen(self):
        t = self.source()["text"]
        self.refused("policy_denied", t.replace("127.0.0.1:18080", "0.0.0.0:18080"), "port_scope")
        self.ok(t.replace('"127.0.0.1:18080:80"', '"18080:80"'))
        self.assertEqual(self.cfg()["services"]["web"]["ports"][0]["host_ip"], "127.0.0.1")
        # 다른 포트를 인터넷에 열어도 주소를 쓰지 않은 포트는 그대로다
        self.ok(t.replace('"127.0.0.1:18080:80"', '"18080:80"\n      - "0.0.0.0:18081:81"'), exposure="internet")
        self.assertEqual([p["host_ip"] for p in self.cfg()["services"]["web"]["ports"]], ["127.0.0.1", "0.0.0.0"])
        self.assertEqual(self.source()["auto"], "local")

    def test_port_of_others(self):
        self.fake.add("other", ports=[{"IP": "0.0.0.0", "PublicPort": 9999, "PrivatePort": 1, "Type": "tcp"}])
        self.refused("port_in_use", self.source()["text"].replace("18080", "9999"), "9999")
        self.assertEqual(set(self.source()["ports"]) & {9999, 18080}, {9999})   # 자기 포트는 남이 쓰는 것이 아니다

    def test_refused_create_leaves_the_name_free(self):
        self.host.free = 1
        self.assertEqual(self.save("services: {a: {image: 'a:1'}}", name="fresh", create=True)["code"], "disk_low")
        self.host.free = 50 * 2 ** 30
        self.ok("services: {a: {image: 'a:1'}}", name="fresh", create=True)

    def test_mask_without_a_value(self):
        t = self.source()["text"]
        self.refused("secret_missing", t.replace("      TZ: Asia/Seoul\n", '      NEW_TOKEN: "***"\n'), "web: NEW_TOKEN")
        self.refused("secret_missing", t.replace("  db:\n", "  other:\n"))
        self.refused("version_not_found", t, version="20260101-000000-abcd")
        j = self.save('services: {a: {image: "a:1", environment: {K: "***"}}}', name="fresh", create=True)
        self.assertEqual(j["code"], "secret_missing")
        self.assertFalse(os.path.exists(os.path.join(self.host.path(sj.STACKS), "fresh")))

    def test_secret_is_nowhere_but_root_files(self):
        new = "N3w-$ecret"
        t = self.source()["text"]
        jobs = [self.save(t, secrets={"web": {"DB_PASSWORD": new}}), self.save(t.replace("TZ: Asia/Seoul", f"A_TOKEN: '{new}x"), secrets={"web": {"DB_PASSWORD": new}}),
                self.save(t.replace("TZ: Asia/Seoul", "A_TOKEN: 'z${" + new + "'"))]
        self.assertEqual([j["code"] for j in jobs], [None, "compose_invalid", "compose_invalid"])
        self.assertEqual(self.save(t.replace("TZ: Asia/Seoul", "A_TOKEN: pa$sw0rd"))["code"], "dollar_sign")
        self.assertNotIn("ecret", jobs[2]["detail"])
        v = self.source()["versions"][0]["id"]
        cid = next(iter(self.fake.containers))
        out = json.dumps([jobs, [self.store.log(j["id"], 0) for j in jobs], self.journal.entries, self.host.calls, self.source(), self.file(), self.call("docker_stack.version", name="shop", id=v), self.call("docker_stack.list"),
                          self.call("docker_container.overview"), self.call("docker_container.inspect", container=cid), self.call("docker_container.yaml", container=cid), os.listdir(self.store.queue)])
        for x in (PW, new, "s3cr3t-value-123"):
            self.assertNotIn(x, out)
        self.assertIn("DB_PASSWORD", self.source()["text"])
        self.assertEqual(self.cfg()["services"]["web"]["environment"]["DB_PASSWORD"], new.replace("$", "$$"))
        for root, _d, files in os.walk(self.host.path(sj.STATE)):
            self.assertEqual(oct(os.stat(root).st_mode)[-2:], "00" if root != self.host.path(sj.STATE) else oct(os.stat(root).st_mode)[-2:])
            self.assertEqual({oct(os.stat(os.path.join(root, f)).st_mode)[-3:] for f in files} - {"600"}, set())

    def test_reveal(self):
        ok = {"name": "shop", "service": "web", "key": "DB_PASSWORD"}
        self.assertEqual(self.call("docker_stack.reveal", **ok)["data"], {"value": PW})
        self.assertIn("DB_PASSWORD", json.dumps(self.journal.entries[-1]))
        for change, code in (({"service": "db"}, "secret_not_found"), ({"key": "NOPE"}, "secret_not_found"), ({"name": "nope"}, "stack_not_found"), ({"name": "../shop"}, "invalid_param"), ({"key": "a b"}, "invalid_param"), ({"extra": 1}, "invalid_param")):
            self.assertEqual(self.call("docker_stack.reveal", **{**ok, **change})["code"], code)
        self.assertNotIn(PW, json.dumps(self.journal.entries))

    def test_not_ready(self):
        for name in ("nope", "../x"):
            self.assertFalse(self.call("docker_stack.source", name=name)["ok"])
        self.assertEqual(self.save(SHOP, name="nope")["code"], "stack_not_found")
        self.assertEqual(self.call("docker_stack.version", name="shop", id="../meta")["code"], "invalid_param")


class Create(EditBase):
    def test_ports_without_an_address_stay_on_this_server(self):
        self.ok('services: {a: {image: "a:1", container_name: one, ports: ["18080:80", "0.0.0.0:18081:81"]}}', name="one", create=True, exposure="internet")
        self.assertEqual([p["host_ip"] for p in self.cfg("one")["services"]["a"]["ports"]], ["127.0.0.1", "0.0.0.0"])

    def test_new_secret_values(self):
        self.ok('services: {a: {image: "a:1", environment: {A_PASSWORD: "***", B: x}}}', name="one", create=True, secrets={"a": {"A_PASSWORD": PW}})
        self.assertEqual(self.cfg("one")["services"]["a"]["environment"], {"A_PASSWORD": PW, "B": "x"})
        self.assertNotIn(PW, self.file("one"))

    def test_names(self):
        self.fake.add("alone")
        self.ok(SHOP, create=True)
        self.job("docker_stack.remove", name="shop", confirm="shop", with_data=False)
        self.ok("services: {a: {image: 'a:1'}}", name="two", create=True)
        o = self.call("docker_stack.options")["data"]
        self.assertEqual((o["kept"], {"alone", "two"} <= set(o["names"]), "shop" in o["names"]), (["shop"], True, False))
        self.fake.add_volume("shop_data", labels={"dac.managed": "true"})
        self.ok(SHOP, create=True)   # 지운 것과 같은 이름이면 데이터를 이어서 쓴다


class Same(EditBase):
    def test_saving_unchanged_keeps_everything(self):
        """완료 기준: 여러 종류를 읽어 바꾸지 않고 저장하면 설정이 같고, 아무 컨테이너도 건드리지 않는다."""
        self.assertGreaterEqual(len(KINDS), 10)
        for i, (kind, text) in enumerate(KINDS.items()):
            with self.subTest(kind):
                name = f"k{i}"
                self.ok(text, name=name, create=True)
                cfg, ids = self.cfg(name), self.ids()
                self.host.calls.clear()
                s = self.source(name)["text"]
                self.assertNotIn(PW, s)
                self.assertEqual(self.ok(s, name=name), "none")
                self.assertEqual((self.cfg(name), self.ids(), self.composed()), (cfg, ids, []))
                self.assertEqual(self.source(name)["text"], s)   # 다시 읽어도 같은 글
                self.assertEqual(self.source(name)["versions"], [])

    def test_old_template_becomes_editable(self):
        self.old(exposure="lan")
        self.job("docker_stack.start", name="my-db")
        s = self.source("my-db")
        self.assertIn("'192.168.0.10:15432:80'", s["text"])
        self.assertEqual(self.ok(s["text"] + "    mem_limit: 64m\n", name="my-db", exposure="lan"), "recreated")
        row = self.call("docker_stack.list")["data"][0]
        self.assertEqual((row["address"], row["custom"], row["login"]["user"]), ("192.168.0.10:15432", True, "app"))
        self.assertTrue(self.call("docker_stack.secret", name="my-db")["ok"])
        v = self.call("docker_stack.version", name="my-db", id=self.source("my-db")["versions"][0]["id"])["data"]
        self.assertEqual(v["text"], s["text"])

    def test_server_address_changes(self):
        """고른 범위가 '같은 네트워크'면 글에 적힌 주소도 새 주소로 바꾼다."""
        self.ok(SHOP.replace("127.0.0.1", "192.168.0.10"), create=True, exposure="lan")
        self.assertEqual(self.call("docker_container.overview")["data"]["stacks"][0]["problem"], None)
        with open(self.host.path("/proc/net/fib_trie")) as f:
            t = f.read()
        with open(self.host.path("/proc/net/fib_trie"), "w") as f:
            f.write(t.replace("192.168.0.10", "192.168.0.77"))
        self.assertEqual(self.call("docker_container.overview")["data"]["stacks"][0]["problem"], "address_changed")
        self.assertEqual(self.job("docker_stack.restart", name="shop")["state"], "success")
        self.assertIn('"192.168.0.77:18080:80"', self.file())
        self.assertEqual(self.cfg()["services"]["web"]["ports"][0]["host_ip"], "192.168.0.77")
        self.assertEqual(self.cfg()["services"]["db"]["environment"]["POSTGRES_PASSWORD"], PW)
        o = self.call("docker_container.overview")["data"]["stacks"][0]
        self.assertEqual((o["problem"], o["address"]), (None, "192.168.0.77:18080"))


class Apply(EditBase):
    def setUp(self):
        super().setUp()
        self.ok(SHOP, create=True)
        self.text = self.source()["text"]
        self.host.calls.clear()

    def test_limits_apply_while_running(self):
        ids = self.ids()
        self.assertEqual(self.ok(self.text.replace("128m", "256m").replace("cpus: 0.5", "cpus: 1").replace("unless-stopped", "on-failure:3")), "live")
        self.assertEqual((self.ids(), self.composed()), (ids, []))
        self.assertEqual(self.fake.updated, [{"RestartPolicy": {"Name": "on-failure", "MaximumRetryCount": 3}, "Memory": 256 << 20, "MemorySwap": 512 << 20, "NanoCpus": 10 ** 9}])
        self.fake.fail = {"shop-web-1": (500, "너무 작음")}
        self.host.fake.fail = {self.fake.containers[ids["web"]]["Name"][1:]: (500, "too small")}
        before = self.file()
        j = self.save(self.text.replace("128m", "8m"))
        self.assertEqual((j["code"], j["detail"], self.file()), ("update_undone", "too small", before))

    def test_only_the_changed_one_is_recreated(self):
        ids = self.ids()
        self.assertEqual(self.ok(self.text.replace("Asia/Seoul", "UTC")), "recreated")
        self.assertEqual(self.ids()["db"], ids["db"])
        self.assertNotEqual(self.ids()["web"], ids["web"])
        self.assertEqual(self.composed(), [["pull", "--ignore-buildable", "--policy", "missing", "web"], ["up", "-d", "--no-build", "--remove-orphans", "--wait", "--wait-timeout", "300", "--no-deps", "web"]])
        # 제한을 없애는 것은 실행 중에 할 수 없다
        self.assertEqual(self.ok(self.source()["text"].replace("    mem_limit: 128m\n", "")), "recreated")
        # 다른 것이 멈춰 있으면 필요한 것까지 켜도록 전체를 켠다
        self.fake.containers[ids["db"]]["State"]["Status"] = "exited"
        self.ok(self.source()["text"].replace("UTC", "Asia/Seoul"))
        self.assertEqual(self.composed()[-1][-1], "300")

    def test_add_and_remove_a_service(self):
        ids = self.ids()
        self.ok(self.text.replace("services:\n", "services:\n  cache:\n    image: redis:8\n"))
        self.assertEqual({k: v for k, v in self.ids().items() if k != "cache"}, ids)
        self.ok(self.text)
        self.assertEqual(self.ids(), ids)

    def test_failure_goes_back(self):
        """완료 기준: 일부러 실패시키면 이전 것이 다시 뜬다."""
        before = self.file(), self.cfg()
        self.host.crash = {"nginx:bad": "restarting"}
        j = self.save(self.text.replace("nginx:1.30", "nginx:bad"))
        self.assertEqual((j["code"], j["detail"].split(":")[0]), ("update_undone", "up_failed"))
        self.assertEqual((self.file(), self.cfg()), before)
        web = self.fake.containers[self.ids()["web"]]
        self.assertEqual((web["_cfg"]["image"], web["State"]["Status"]), ("nginx:1.30", "running"))
        self.assertEqual(self.source()["versions"], [])
        real, n = self.host.run, []

        def run(cmd, *a, **k):
            if "up" in cmd and not n:
                n.append(1)
                return 1, "container shop-web-1 is unhealthy"
            return real(cmd, *a, **k)
        self.host.run = run
        self.assertEqual(self.save(self.text.replace("Asia/Seoul", "UTC"))["code"], "update_undone")
        self.assertEqual((self.file(), self.cfg()), before)
        self.host.run = real
        self.host.fail = {"up": 1}
        self.assertEqual(self.save(self.text.replace("Asia/Seoul", "UTC"))["code"], "undo_failed")
        self.assertEqual((self.file(), self.cfg()), before)

    def test_download_fails_before_anything_stops(self):
        ids, before = self.ids(), (self.file(), self.cfg())
        self.host.fail = {"pull": 1}
        self.assertEqual(self.save(self.text.replace("nginx:1.30", "nginx:nope"))["code"], "pull_failed")
        self.assertEqual((self.ids(), (self.file(), self.cfg()), len(self.composed())), (ids, before, 1))
        self.assertNotIn("next.json", os.listdir(sj._state(self.host, "shop")))

    def test_failed_build_returns_the_old_image(self):
        t = self.text.replace("    image: nginx:1.30   # 버전\n", "    build: {context: ., dockerfile_inline: 'FROM a'}\n")
        self.ok(t)
        iid = self.fake.image("shop-web:latest")
        self.fake.images[iid]["RepoTags"].append("shop-web")
        self.host.fail = {"build": 1}
        self.assertEqual(self.save(t.replace("FROM a", "FROM b"))["code"], "build_failed")
        self.assertEqual(self.fake.images[iid]["RepoTags"].count("shop-web:latest"), 2)   # 이름표를 다시 붙였다

    def test_new_secret_and_going_back(self):
        self.assertEqual(self.ok(self.text, secrets={"web": {"DB_PASSWORD": "New-pass$1"}}), "recreated")
        self.assertEqual(self.call("docker_stack.reveal", name="shop", service="web", key="DB_PASSWORD")["data"]["value"], "New-pass$1")
        vid = self.source()["versions"][0]["id"]
        v = self.call("docker_stack.version", name="shop", id=vid)["data"]
        self.assertEqual((v["text"], v["secrets_changed"]), (self.text, ["web.DB_PASSWORD"]))
        self.ok(v["text"], version=vid)
        self.assertEqual(self.cfg()["services"]["web"]["environment"]["DB_PASSWORD"], PW)
        # 평범한 이름도 직접 가릴 수 있고, 다음에 열어도 가려져 있다
        self.ok(self.text.replace("TZ: Asia/Seoul", 'TZ: "***"'), secrets={"web": {"TZ": "Asia/Seoul"}})
        self.assertIn('TZ: "***"', self.source()["text"])
        self.assertEqual(self.cfg()["services"]["web"]["environment"]["TZ"], "Asia/Seoul")

    def test_keeps_five_versions(self):
        for i in range(7):
            self.ok(self.text.replace("Asia/Seoul", f"Z{i}"))
        vs = [self.call("docker_stack.version", name="shop", id=v["id"])["data"]["text"] for v in self.source()["versions"]]
        self.assertEqual(len(vs), 5)
        self.assertEqual({f"Z{i}" for i in range(1, 6)}, {t.split("TZ: ")[1].split("\n")[0] for t in vs})

    def test_comment_only(self):
        self.assertEqual(self.ok(self.text + "# 메모\n"), "none")
        self.assertEqual(self.composed(), [])
        self.assertIn("# 메모", self.source()["text"])


class Text(unittest.TestCase):
    def test_what_is_secret(self):
        for k, v, want in (("DB_PASSWORD", "x", True), ("api_key", "x", True), ("JWT_SECRET", "x", True), ("URL", "redis://:pw@h", True), ("URL", "https://h/x", False), ("TZ", "UTC", False),
                           ("POSTGRES_PASSWORD_FILE", "/run/secrets/p", False), ("X_FILE_TOKEN", "a", True)):
            self.assertEqual(ct.is_secret(k, v), want, (k, v))

    def test_same_value_in_other_lines(self):
        cfg = {"services": {"a": {"environment": {"DB_PASSWORD": "Abc123xyz", "MYSQL_PASSWORD": "postgres"}}}}
        out = ct.mask("image: postgres:17\ncommand: --pw=Abc123xyz\nDB_PASSWORD: Abc123xyz\nMYSQL_PASSWORD: postgres", cfg)
        self.assertEqual(out, 'image: postgres:17\ncommand: --pw=***\nDB_PASSWORD: "***"\nMYSQL_PASSWORD: "***"')

    def test_partly_masked_value(self):
        old = {"services": {"a": {"command": ["x", "--pw=Abc"]}}}
        self.assertEqual(ct.fill({"services": {"a": {"command": ["x", "--pw=***"]}}}, old)[0], old)
        for new in (["--pw=***"], ["x", "--other=***"]):
            with self.assertRaises(JobError):
                ct.fill({"services": {"a": {"command": new}}}, old)

    def test_yaml_of_outside_container(self):
        c = {"Name": "/pg", "Config": {"Image": "postgres:17", "Env": ["PATH=/bin", "POSTGRES_PASSWORD=" + PW, "TZ=UTC"], "Cmd": ["postgres", "--token=" + PW], "Labels": {"com.docker.compose.project": "x", "a": "yes"}},
             "HostConfig": {"Privileged": True, "PortBindings": {"5432/tcp": [{"HostIp": "", "HostPort": "5432"}]}, "Memory": 256 << 20, "NanoCpus": 5 * 10 ** 8, "RestartPolicy": {"Name": "always"}},
             "Mounts": [{"Type": "bind", "Source": "/srv/x", "Destination": "/y", "RW": False}, {"Type": "volume", "Name": "v", "Destination": "/d", "RW": True}], "NetworkSettings": {"Networks": {"net1": {}}}}
        t = ct.from_inspect(c, {"Config": {"Env": ["PATH=/bin"]}})
        self.assertNotIn(PW, t)
        self.assertNotIn("PATH", t)
        for line in ('      POSTGRES_PASSWORD: "***"', "    mem_limit: 256m", "    cpus: 0.5", "    privileged: true", '      - "5432:5432"', "      - /srv/x:/y:ro", "      - v:/d", '      a: "yes"', "    restart: always"):
            self.assertIn(line, t.split("\n"))


del Base, EditBase
if __name__ == "__main__":
    unittest.main()
