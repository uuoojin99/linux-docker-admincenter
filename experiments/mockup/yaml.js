/* Compose YAML 의 한 부분을 읽고 고치는 작은 도구 (시안용).
   글이 원본이다. 설정을 바꾸면 그 항목의 줄만 갈아 끼워서 다른 줄과 주석은 그대로 남는다.
   실제 제품에서는 최종 해석을 서버의 `docker compose config` 가 한다. */
"use strict";
const Y = (() => {
  const ORDER = ["image", "command", "ports", "environment", "volumes", "networks", "depends_on", "mem_limit", "cpus", "restart"];
  const ind = l => l.match(/^ */)[0].length;
  const blank = l => !l.trim() || l.trim().startsWith("#");
  class YamlError extends Error { constructor(line, msg) { super(msg); this.line = line; } }

  function unq(s) {
    s = s.trim();
    if (/^"([^"\\]|\\.)*"$/.test(s)) { try { return JSON.parse(s); } catch { return s.slice(1, -1); } }
    if (/^'.*'$/.test(s)) return s.slice(1, -1).replace(/''/g, "'");
    return s.replace(/\s+#.*$/, "");
  }
  const q = s => /^[A-Za-z_\/][\w .\/@-]*$/.test(s) && !/^(yes|no|on|off|true|false|null|y|n)$/i.test(s) && !/ $/.test(s) ? s : JSON.stringify(String(s));

  /* 글 → 서비스별 항목의 줄 범위 */
  function scan(text) {
    const L = text.split("\n"), top = {}, svcs = {};
    let t = null, s = null, k = null;
    L.forEach((l, i) => {
      if (/^\s*\t/.test(l)) throw new YamlError(i, "탭 대신 빈칸을 쓰세요");
      if (blank(l)) return;
      const n = ind(l), m = l.trim().match(/^("[^"]+"|[\w.\-]+):(\s+(.*))?$/);
      if (n === 0) {
        if (!m) throw new YamlError(i, "‘이름:’ 모양이어야 합니다");
        t = m[1]; s = k = null; top[t] = { start: i, end: i + 1 }; return;
      }
      if (!t) throw new YamlError(i, "맨 앞에 services: 가 필요합니다");
      top[t].end = i + 1;
      if (t !== "services") return;
      if (n === 2) {
        if (!m || m[3]) throw new YamlError(i, "서비스 이름은 ‘이름:’ 모양이어야 합니다");
        s = m[1]; k = null; svcs[s] = { start: i, end: i + 1, keys: {} }; return;
      }
      if (!s) throw new YamlError(i, "서비스 이름은 빈칸 2개로 들여씁니다");
      svcs[s].end = i + 1;
      if (n === 4 && !l.trim().startsWith("- ")) {
        if (!m) throw new YamlError(i, "‘항목: 값’ 모양이어야 합니다");
        if (svcs[s].keys[m[1]]) throw new YamlError(i, `${m[1]} 항목이 두 번 있습니다`);
        k = m[1]; svcs[s].keys[k] = { start: i, end: i + 1, value: m[3] || "" };
      } else if (n < 4) throw new YamlError(i, "들여쓰기를 확인하세요 (항목은 빈칸 4개)");
      else {
        if (!k) throw new YamlError(i, "어느 항목에 속하는지 알 수 없습니다");
        svcs[s].keys[k].end = i + 1;
      }
    });
    if (!top.services) throw new YamlError(0, "services: 가 없습니다");
    if (!Object.keys(svcs).length) throw new YamlError(top.services.start, "서비스가 하나도 없습니다");
    return { L, top, svcs };
  }

  function items(L, key) {                       // - 목록 또는 이름: 값
    const out = [];
    if (/^\[.*\]$/.test(key.value)) return key.value.slice(1, -1).split(",").filter(x => x.trim()).map(x => ({ v: unq(x), line: key.start }));
    for (let i = key.start + 1; i < key.end; i++) {
      if (blank(L[i])) continue;
      const s = L[i].trim();
      if (s.startsWith("- ")) out.push({ v: unq(s.slice(2)), line: i });
      else { const m = s.match(/^("[^"]+"|[^:\s]+):(?:\s+(.*))?$/); if (!m) throw new YamlError(i, "‘이름: 값’ 모양이어야 합니다"); out.push({ k: unq(m[1]), v: unq(m[2] || ""), line: i }); }
    }
    return out;
  }
  function mem(s, line) {
    if (!s) return null;
    const m = String(s).toLowerCase().match(/^(\d+(?:\.\d+)?)\s*(k|m|g)?i?b?$/);
    if (!m) throw new YamlError(line, "메모리는 256m, 1g 처럼 씁니다");
    return Math.round(m[1] * ({ k: 1 / 1024, m: 1, g: 1024 }[m[2]] || 1 / 1048576));
  }
  function port(it) {
    const m = it.v.match(/^(?:(\d+\.\d+\.\d+\.\d+):)?(?:(\d+):)?(\d+)(?:\/(tcp|udp))?$/);
    if (!m || [m[2], m[3]].some(p => p && (p < 1 || p > 65535))) throw new YamlError(it.line, "포트는 \"8080:80\" 처럼 씁니다 (1~65535)");
    const ip = m[1];
    return { host: m[2] || "", cont: m[3], proto: m[4] || "tcp", scope: !ip ? "auto" : ip.startsWith("127.") ? "local" : ip === "0.0.0.0" ? "internet" : "lan", line: it.line };
  }
  const KNOWN = new Set(ORDER);
  function read(text, name) {
    const { L, svcs } = scan(text), s = svcs[name];
    if (!s) throw new YamlError(0, `${name} 서비스가 없습니다`);
    const g = k => s.keys[k], v = k => g(k) ? unq(g(k).value) : "", line = k => g(k)?.start;
    if (!v("image")) throw new YamlError(g("image")?.start ?? s.start, "image 가 필요합니다");
    if (!/^[a-z0-9][\w.\-\/:]*(@sha256:[0-9a-f]{64})?$/.test(v("image"))) throw new YamlError(line("image"), "이미지 이름을 확인하세요");
    const im = v("image").match(/^(.*?)(?::([\w.\-]+))?$/);
    const cpus = v("cpus");
    if (cpus && !(+cpus > 0)) throw new YamlError(line("cpus"), "cpus 는 0.5, 2 처럼 씁니다");
    const restart = v("restart") || "no";
    if (!["no", "always", "unless-stopped", "on-failure"].includes(restart)) throw new YamlError(line("restart"), "restart 는 no, always, unless-stopped, on-failure 중 하나입니다");
    return {
      image: im[1], tag: im[2] || "", ports: g("ports") ? items(L, g("ports")).map(port) : [],
      env: g("environment") ? items(L, g("environment")).map(e => e.k !== undefined ? { k: e.k, v: e.v, line: e.line } : { k: e.v.split("=")[0], v: e.v.split("=").slice(1).join("="), line: e.line }) : [],
      vols: g("volumes") ? items(L, g("volumes")).map(e => { const p = e.v.split(":"); return { name: p[0], target: p[1] || "", ro: p[2] === "ro", line: e.line }; }) : [],
      memory: mem(v("mem_limit"), line("mem_limit")), cpus: cpus ? +cpus : null, restart,
      other: Object.keys(s.keys).filter(k => !KNOWN.has(k)),
    };
  }

  /* 정책: 항상 거부하는 설정. 실제 검사는 중개 서비스가 다시 한다 */
  const DANGER = { privileged: "호스트의 모든 권한을 갖게 됩니다", devices: "서버의 장치에 직접 접근합니다", cap_add: "서버를 바꿀 수 있는 권한을 더합니다" };
  function denied(text, name) {
    const { L, svcs } = scan(text), s = svcs[name], out = [];
    for (const [k, r] of Object.entries(s?.keys || {})) {
      const val = unq(r.value), all = L.slice(r.start, r.end).join("\n");
      if (DANGER[k] && val !== "false") out.push({ line: r.start, what: k, why: DANGER[k] });
      if (["network_mode", "pid", "ipc"].includes(k) && val === "host") out.push({ line: r.start, what: `${k}: host`, why: "컨테이너와 서버 사이의 벽이 없어집니다" });
      if (k === "security_opt" && /unconfined|disable/.test(all)) out.push({ line: r.start, what: k, why: "보안 제한을 끕니다" });
      if (k === "volumes") for (const it of items(L, r)) {
        if (/docker\.sock/.test(it.v)) out.push({ line: it.line, what: "도커 소켓 연결", why: "서버의 모든 컨테이너를 조종할 수 있게 됩니다" });
        else if (/^[\/~]/.test(it.v) && it.v.includes(":")) out.push({ line: it.line, what: "서버 폴더 연결", why: "정해진 폴더 밖은 연결할 수 없습니다. 볼륨을 쓰세요" });
      }
    }
    return out;
  }

  /* 한 항목의 줄만 바꾼다. body 가 null 이면 지운다 */
  function set(text, name, key, body) {
    const { L, svcs } = scan(text), s = svcs[name], cur = s.keys[key];
    if (cur) L.splice(cur.start, cur.end - cur.start, ...(body || []));
    else if (body) {
      const after = ORDER.slice(0, ORDER.indexOf(key)).reverse().find(k => s.keys[k]);
      L.splice(after ? s.keys[after].end : s.start + 1, 0, ...body);
    }
    return L.join("\n");
  }
  function topVolumes(text) {                    // 쓰는 볼륨을 맨 아래 volumes: 에도 적는다
    const { L, top, svcs } = scan(text), names = new Set();
    for (const s of Object.keys(svcs)) if (svcs[s].keys.volumes) items(L, svcs[s].keys.volumes).forEach(i => { const n = i.v.split(":")[0]; if (/^[a-z0-9][\w-]*$/i.test(n)) names.add(n); });
    if (top.volumes) for (let i = top.volumes.start + 1; i < top.volumes.end; i++) { const m = L[i].match(/^  ([\w-]+):/); if (m) names.delete(m[1]); }
    if (!names.size) return text;
    const add = [...names].map(n => `  ${n}:`);
    if (top.volumes) L.splice(top.volumes.end, 0, ...add);
    else { while (L.length && !L[L.length - 1].trim()) L.pop(); L.push("", "volumes:", ...add); }
    return L.join("\n");
  }
  const write = {
    image: m => [`    image: ${m.image}${m.tag ? ":" + m.tag : ""}`],
    ports: (m, ip) => m.ports.length ? ["    ports:", ...m.ports.map(p => `      - "${{ local: "127.0.0.1:", lan: ip + ":", internet: "0.0.0.0:", auto: "" }[p.scope]}${p.host}:${p.cont}${p.proto === "udp" ? "/udp" : ""}"`)] : null,
    environment: m => m.env.length ? ["    environment:", ...m.env.map(e => `      ${e.k}: ${q(e.v)}`)] : null,
    volumes: m => m.vols.length ? ["    volumes:", ...m.vols.map(v => `      - ${v.name}:${v.target}${v.ro ? ":ro" : ""}`)] : null,
    mem_limit: m => m.memory ? [`    mem_limit: ${m.memory}m`] : null,
    cpus: m => m.cpus ? [`    cpus: ${m.cpus}`] : null,
    restart: m => [`    restart: ${m.restart === "no" ? '"no"' : m.restart}`],
  };
  /* 바뀐 줄: 새 글에서 이전 글에 없던 줄 번호 (가장 긴 공통 부분) */
  function changed(a, b) {
    const A = a.split("\n"), B = b.split("\n"), D = Array.from({ length: A.length + 1 }, () => new Uint16Array(B.length + 1));
    for (let i = A.length - 1; i >= 0; i--) for (let j = B.length - 1; j >= 0; j--) D[i][j] = A[i] === B[j] ? D[i + 1][j + 1] + 1 : Math.max(D[i + 1][j], D[i][j + 1]);
    const out = new Set(); let i = 0, j = 0;
    while (j < B.length) {
      if (i < A.length && A[i] === B[j]) { i++; j++; } else if (i < A.length && D[i + 1][j] >= D[i][j + 1]) i++; else { if (B[j].trim()) out.add(j); j++; }
    }
    return out;
  }
  return { YamlError, services: t => Object.keys(scan(t).svcs), read, denied, set, topVolumes, write, changed };
})();
