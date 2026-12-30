/* 가짜 데이터. 실제 서버나 도커에 연결하지 않는다. */
"use strict";
const SERVERS = [
  { id: "home-server", ip: "192.168.0.10", on: true, cpu: 12, mem: 1.7, memMax: 3.9, disk: 66, docker: "29.1" },
  { id: "office-server", ip: "192.168.0.20", on: true, cpu: 31, mem: 9.2, memMax: 15.6, disk: 41, docker: "29.1" },
  { id: "nas", ip: "192.168.0.30", on: false, seen: "10:32", cpu: 0, mem: 0, memMax: 7.7, disk: 82, docker: "28.4" },
];
const TAGS = { nginx: ["1.30", "1.29", "1.30-alpine", "latest"], mysql: ["8.4", "8.0", "9.1"], redis: ["8", "7.4"], postgres: ["17", "16"], python: ["3.13-slim", "3.12-slim"], httpd: ["2.4"], wordpress: ["6.8", "6.7"] };
let seq = 0;
function C(srv, proj, svc, o) {
  const y = o.yaml && `services:\n  ${svc}:\n${o.yaml}`;
  return { id: "c" + ++seq, srv, proj, svc, name: o.name || (proj ? `${proj}-${svc}` : svc), state: "running", health: null, since: "3일", cpu: 1, mem: 60, lim: null,
    ports: [], nets: proj ? [proj + "_default"] : [], vols: [], ext: false, problem: null, restricted: null, secrets: {}, ...o, yaml: y && Y.topVolumes(y), hist: [], versions: [] };
}
const BOX = [
  C("home-server", "blog", "web", { tier: 0, health: "healthy", cpu: 2.1, mem: 64, lim: 128, ports: [[8080, 80, "lan"]], nets: ["blog_front", "blog_back"], yaml:
`    # 블로그 앞단. 여기 주석은 설정을 바꿔도 남습니다
    image: nginx:1.29
    ports:
      - "192.168.0.10:8080:80"
    environment:
      TZ: Asia/Seoul
    networks: [front, back]
    mem_limit: 128m
    restart: unless-stopped` }),
  C("home-server", "blog", "app", { tier: 1, health: "healthy", cpu: 4.6, mem: 187, lim: 256, nets: ["blog_back"], secrets: { DB_PASSWORD: "blog-Example-92", SECRET_KEY: "k3y-Example-aa1" }, vols: ["uploads"], yaml:
`    image: wordpress:6.8
    environment:
      TZ: Asia/Seoul
      DB_HOST: db
      DB_USER: blog
      DB_PASSWORD: "***"
      SECRET_KEY: "***"
    volumes:
      - uploads:/var/www/html/wp-content
    networks: [back]
    depends_on: [db]
    mem_limit: 256m
    cpus: 1
    restart: unless-stopped` }),
  C("home-server", "blog", "db", { tier: 2, health: "healthy", cpu: 1.2, mem: 410, lim: 512, nets: ["blog_back"], vols: ["data"], secrets: { MYSQL_ROOT_PASSWORD: "root-Example-17", MYSQL_PASSWORD: "blog-Example-92" }, yaml:
`    image: mysql:8.0
    environment:
      MYSQL_DATABASE: blog
      MYSQL_USER: blog
      MYSQL_PASSWORD: "***"
      MYSQL_ROOT_PASSWORD: "***"
    volumes:
      - data:/var/lib/mysql
    networks: [back]
    healthcheck:
      test: ["CMD", "mysqladmin", "ping"]
      interval: 10s
    mem_limit: 512m
    restart: unless-stopped` }),
  C("home-server", "", "old-api", { tier: 1, state: "exited", since: "3시간", cpu: 0, mem: 0, lim: 64, problem: ["메모리 부족으로 멈춤", "메모리 제한 64MB를 넘어 도커가 강제로 끝냈습니다.", "mem"], ports: [[9000, 9000, "local"]], yaml:
`    image: python:3.12-slim
    command: python app.py
    ports:
      - "127.0.0.1:9000:9000"
    environment:
      LOG_LEVEL: info
    mem_limit: 64m
    restart: "no"` }),
  C("home-server", "", "uptime", { tier: 0, ext: true, cpu: .6, mem: 92, ports: [[3001, 3001, "lan"]], nets: ["bridge"], image: "louislam/uptime-kuma:1" }),
  C("office-server", "shop", "web", { tier: 0, health: "healthy", cpu: 6.4, mem: 71, lim: 128, ports: [[80, 80, "internet"], [443, 443, "internet"]], yaml:
`    image: nginx:1.30
    ports:
      - "0.0.0.0:80:80"
      - "0.0.0.0:443:443"
    mem_limit: 128m
    restart: always` }),
  ...[1, 2].map(n => C("office-server", "shop", "app-" + n, { tier: 1, health: "healthy", cpu: 17 - n * 3, mem: 300 + n * 14, lim: 512, secrets: { DATABASE_URL: "postgres://shop:Example-55@db:5432/shop" }, yaml:
`    image: python:3.13-slim
    command: gunicorn -b :8000 app:app
    environment:
      DATABASE_URL: "***"
      WORKERS: "4"
    mem_limit: 512m
    cpus: 2
    restart: always` })),
  C("office-server", "shop", "cache", { tier: 2, cpu: .8, mem: 22, lim: 64, yaml:
`    image: redis:8
    mem_limit: 64m
    restart: always` }),
  C("office-server", "shop", "db", { tier: 2, health: "healthy", cpu: 5.3, mem: 940, lim: 1024, vols: ["pgdata"], secrets: { POSTGRES_PASSWORD: "Example-55" }, yaml:
`    image: postgres:16
    environment:
      POSTGRES_USER: shop
      POSTGRES_PASSWORD: "***"
    volumes:
      - pgdata:/var/lib/postgresql/data
    mem_limit: 1024m
    restart: always` }),
  C("office-server", "", "gitea", { tier: 1, ext: true, health: "unhealthy", cpu: 2.2, mem: 240, ports: [[3000, 3000, "lan"]], nets: ["bridge"], image: "gitea/gitea:1.24", problem: ["응답 없음", "상태 검사가 최근 5번 연속 실패했습니다. 프로그램은 켜져 있지만 요청에 답하지 않습니다.", "restart"] }),
  C("office-server", "", "portainer", { tier: 0, ext: true, cpu: .3, mem: 41, ports: [[9443, 9443, "lan"]], nets: ["bridge"], image: "portainer/portainer-ce:lts", restricted: "도커 소켓이 연결되어 있어 이 컨테이너가 서버 전체를 조종할 수 있습니다.", problem: ["위험한 설정", "도커 소켓이 연결되어 있어 이 컨테이너가 서버 전체를 조종할 수 있습니다.", null] }),
  C("nas", "", "files", { tier: 0, ext: true, cpu: 1, mem: 118, ports: [[8443, 443, "lan"]], nets: ["bridge"], image: "nextcloud:31" }),
  C("nas", "", "backup-sync", { tier: 1, ext: true, cpu: 0, mem: 30, nets: ["bridge"], image: "rclone/rclone:1.70" }),
];
for (const c of BOX) { let v = c.cpu; for (let i = 0; i < 40; i++) { v = Math.max(0, v + (Math.sin(i * 1.7 + +c.id.slice(1)) + Math.cos(i * .6 + c.id.slice(1) * 2)) * c.cpu * .12 + (c.cpu - v) * .3); c.hist.push(v); } }
/* 시연용: 주소에 ?many=100 을 붙이면 상자를 늘린다 */
const many = Math.min(500, +new URLSearchParams(location.search).get("many") || 0);
for (let i = BOX.length; i < many; i++) { const b = BOX[i % 11]; BOX.push({ ...b, id: "m" + i, name: `${b.proj || "tool"}${Math.floor(i / 11)}-${b.svc}`, proj: b.proj && b.proj + Math.floor(i / 11), nets: b.nets.map(n => n.replace(b.proj || "~", b.proj + Math.floor(i / 11))), hist: [...b.hist], versions: [] }); }
