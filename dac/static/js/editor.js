"use strict";
// 편집기: 왼쪽 설정과 오른쪽 YAML 이 같은 글을 함께 고친다. 글이 원본이고, 설정을 바꾸면 그 줄만 바꿔 다른 줄과 주석은 그대로 둔다.
// 여기서 읽지 못하는 모양이어도 YAML 로 고칠 수 있다. 마지막 해석과 보안 검사는 서버가 한다.
window.DAC.Yaml = (() => {
  const ORDER = ["image", "build", "container_name", "command", "ports", "environment", "volumes", "networks", "depends_on", "mem_limit", "cpus", "restart"];
  const ind = (l) => l.match(/^ */)[0].length, blank = (l) => !l.trim() || l.trim().startsWith("#");
  const fail = (line, code) => { throw Object.assign(new Error(code), { line, code }); };
  const KEY = /^("[^"]+"|'[^']+'|[^\s"'#\-[{][^:#]*?):(?:\s+(.*))?$/;

  function cut(s) {   // 값과 뒤의 주석
    const m = s.match(/^("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|.*?)(\s+#.*)?$/);
    return [m[1].trim(), m[2] || ""];
  }
  function unq(s) {
    s = cut(s.trim())[0];
    if (/^".*"$/.test(s)) { try { return JSON.parse(s); } catch { return s.slice(1, -1); } }
    return /^'.*'$/.test(s) ? s.slice(1, -1).replace(/''/g, "'") : s;
  }
  const q = (s) => /^[A-Za-z_/][\w ./@-]*$/.test(s) && !/^(yes|no|on|off|true|false|null|y|n)$/i.test(s) && !/ $/.test(s) ? s : JSON.stringify(String(s));

  // 글 → 맨 위 항목과 서비스별 항목의 줄 범위
  function scan(text) {
    const L = text.split("\n"), top = {}, svcs = {};
    let t = null, s = null, k = null, si = 0, ki = 0;
    L.forEach((l, i) => {
      if (/^ *\t/.test(l)) fail(i, "tab");
      if (blank(l)) return;
      const n = ind(l), m = l.trim().match(KEY);
      if (n === 0 && !(t && l.startsWith("- "))) {
        if (!m) fail(i, "key");
        t = unq(m[1]); s = k = null; si = 0; top[t] = { start: i, end: i + 1, value: cut(m[2] || "")[0] };
        return;
      }
      if (!t) fail(i, "indent");
      top[t].end = i + 1;
      if (t !== "services") return;
      if (!s || n === si) {
        if (!m || cut(m[2] || "")[0]) fail(i, "service");
        si = n; ki = 0; k = null; s = unq(m[1]); svcs[s] = { start: i, end: i + 1, keys: {} };
        return;
      }
      if (n < si) fail(i, "indent");
      svcs[s].end = i + 1;
      if (!ki) ki = n;
      if (n === ki && !/^- /.test(l.trim())) {
        if (!m) fail(i, "key");
        k = unq(m[1]);
        if (svcs[s].keys[k]) fail(i, "twice");
        svcs[s].keys[k] = { start: i, end: i + 1, value: cut(m[2] || "")[0] };
        svcs[s].pad = " ".repeat(ki);
      } else if (n < ki || !k) fail(i, "indent");
      else svcs[s].keys[k].end = i + 1;
    });
    if (!Object.keys(svcs).length) fail(top.services?.start || 0, "empty");
    return { L, top, svcs };
  }

  // 여러 개짜리 항목: {rows: [{line, pre, body, note}], list, flow}. 한 줄에 하나가 아니면 null (YAML 에서만 고친다)
  function rows(L, key) {
    if (!key) return { rows: [], list: null };
    const v = key.value;
    if (v) {
      const m = v.match(/^([[{])(.*)[\]}]$/);
      if (!m || /[[\]{}&*]/.test(m[2])) return null;
      const parts = m[2].match(/(?:"(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^,"'])+/g) || [];
      return { rows: parts.map((p) => ({ body: p.trim(), note: "" })).filter((r) => r.body), list: m[1] === "[", flow: true };
    }
    const out = [];
    let depth = null, list = null;
    for (let i = key.start + 1; i < key.end; i++) {
      if (blank(L[i])) continue;
      const m = L[i].match(/^( *)(- +)?(.*)$/);
      if (depth === null) { depth = m[1].length; list = !!m[2]; }
      if (m[1].length !== depth || !!m[2] !== list || /^(<<|[&*|>])/.test(m[3])) return null;
      const [body, note] = cut(m[3]);
      if (list ? /^[\w"']+:(\s|$)/.test(body) && !/^["'].*["']$/.test(body) : /:\s+[|>&*[{]|:\s*[|>]-?$/.test(body)) return null;
      out.push({ line: i, pre: m[1] + (m[2] || ""), body, note });
    }
    return { rows: out, list };
  }
  function setRows(text, svc, key, fn, asList) {
    const { L, svcs } = scan(text), s = svcs[svc], k = s.keys[key], g = rows(L, k), pad = s.pad || "    ", list = g.list ?? asList, was = g.rows;
    const next = fn(was.map((r) => ({ ...r })), list), pre = was[0]?.pre ?? pad + "  " + (list ? "- " : "");
    if (!next.length) { if (k) L.splice(k.start, k.end - k.start); return L.join("\n"); }
    if (!k || g.flow || !was.length) {
      const body = [`${pad}${key}:`, ...next.map((r) => (r.pre ?? pre) + r.body)];
      if (k) L.splice(k.start, k.end - k.start, ...body); else L.splice(place(s, key), 0, ...body);
      return L.join("\n");
    }
    const by = new Map(next.filter((r) => r.line != null).map((r) => [r.line, r])), last = was[was.length - 1].line, out = [];
    L.forEach((l, i) => {
      const old = was.find((r) => r.line === i), r = by.get(i);
      if (!old) out.push(l); else if (r) out.push(r.body === old.body ? l : r.pre + r.body + r.note);
      if (i === last) next.filter((x) => x.line == null).forEach((x) => out.push(pre + x.body));
    });
    return out.join("\n");
  }
  const place = (s, key) => { const a = ORDER.slice(0, ORDER.indexOf(key)).reverse().find((k) => s.keys[k]); return a ? s.keys[a].end : s.start + 1; };
  // 값 하나짜리 항목. null 이면 지운다
  function setOne(text, svc, key, value) {
    const { L, svcs } = scan(text), s = svcs[svc], k = s.keys[key], line = `${s.pad || "    "}${key}: ${value}`;
    if (k) L.splice(k.start, k.end - k.start, ...(value === null ? [] : [line + cut(L[k.start].trim().match(KEY)[2] || "")[1]])); else if (value !== null) L.splice(place(s, key), 0, line);
    return L.join("\n");
  }
  function addVolume(text, name) {   // 쓰는 볼륨은 맨 아래 volumes 에도 적어야 한다
    const { L, top } = scan(text), v = top.volumes;
    if (!v) { while (L.length && !L[L.length - 1].trim()) L.pop(); L.push("", "volumes:", `  ${name}:`, ""); return L.join("\n"); }
    if (L.slice(v.start, v.end).some((l) => new RegExp(`(^ +|[{,] *)["']?${name}["']?:`).test(l))) return text;
    if (v.value.startsWith("{")) L[v.start] = L[v.start].replace(/,?\s*\}/.test(v.value) && !/\{\s*\}/.test(v.value) ? /\}([^}]*)$/ : /\{\s*\}([^}]*)$/, (m, r) => m.startsWith("{") ? `{${name}: {}}${r}` : `, ${name}: {}}${r}`);
    else L.splice(v.end, 0, `${" ".repeat(L.slice(v.start + 1, v.end).filter((l) => !blank(l)).map(ind)[0] || 2)}${name}:`);
    return L.join("\n");
  }

  // 서비스를 맨 뒤에 더한다. body 는 두 칸 들여 쓴 줄들
  function addService(text, name, body, vols) {
    if (!text.trim()) text = ["services:", `  ${name}:`, ...body, ""].join("\n");
    else {
      const { L, top, svcs } = scan(text), pad = " ".repeat(ind(L[Object.values(svcs)[0].start]));
      L.splice(top.services.end, 0, `${pad}${name}:`, ...body.map((l) => pad + l.slice(2)));
      text = L.join("\n");
    }
    return vols.reduce(addVolume, text);
  }
  // 더했던 서비스를 뺀다. 함께 더한 볼륨도 다른 서비스가 쓰지 않으면 뺀다. keep: 원래 있던 볼륨
  function dropService(text, name, keep) {
    const { L, svcs } = scan(text), used = (n) => L.slice(svcs[n].keys.volumes?.start ?? 0, svcs[n].keys.volumes?.end ?? 0).join("\n");
    if (Object.keys(svcs).length === 1) return "";
    const mine = used(name), rest = Object.keys(svcs).filter((n) => n !== name).map(used).join("\n"), has = (x, v) => new RegExp(`(^|[^\\w.-])${v.replace(/\./g, "\\.")}([^\\w.-]|$)`).test(x);
    L.splice(svcs[name].start, svcs[name].end - svcs[name].start);
    const v = scan(L.join("\n")).top.volumes;
    if (v && !v.value) {
      const gone = new Set();
      for (let i = v.start + 1; i < v.end; i++) { const m = L[i].trim().match(/^([\w.-]+):$/); if (m && !keep.includes(m[1]) && has(mine, m[1]) && !has(rest, m[1]) && !(i + 1 < v.end && ind(L[i + 1]) > ind(L[i]))) gone.add(i); }
      if (gone.size && L.slice(v.start + 1, v.end).every((l, i) => blank(l) || gone.has(v.start + 1 + i))) { gone.add(v.start); if (v.start && !L[v.start - 1].trim()) gone.add(v.start - 1); }
      return L.filter((_, i) => !gone.has(i)).join("\n");
    }
    return L.join("\n");
  }
  const volumes = (text) => { const { L, top } = scan(text), v = top.volumes; return v ? L.slice(v.start, v.end).join("\n").match(/[\w.-]+(?=["']?:)/g) || [] : []; };

  function mem(s) {
    const m = String(s).toLowerCase().match(/^(\d+(?:\.\d+)?)\s*(b|k|m|g)?b?$/);
    return m ? Math.round(m[1] * { b: 1, k: 2 ** 10, m: 2 ** 20, g: 2 ** 30 }[m[2] || "b"] / 2 ** 20) : null;
  }
  const dollar = (raw) => /\$/.test(raw.replace(/\$\$/g, "")) ? raw : raw.replace(/\$\$/g, "$");
  const scopeOf = (ip) => !ip ? "" : /^(127\.|\[?::1)/.test(ip) ? "local" : /^(0\.0\.0\.0|\[?::\]?$)/.test(ip) ? "internet" : "lan";
  function read(text, svc) {
    const { L, svcs } = scan(text), k = svcs[svc].keys, one = (n) => k[n] ? unq(k[n].value) : "";
    const list = (n, fn) => { const g = rows(L, k[n]); if (!g) return null; const out = g.rows.map((r) => fn(r.body, g.list)); return out.includes(null) ? null : out; };
    const im = one("image").match(/^(.*?)(?::([\w.-]+))?$/);
    return { image: im[1], tag: im[2] || "", memory: one("mem_limit"), cpus: one("cpus"), restart: one("restart"),
      ports: list("ports", (b) => { const m = unq(b).match(/^(?:(\d+\.\d+\.\d+\.\d+|\[[\da-f:]+\]):)?(?:(\d*):)?(\d+)(?:\/(tcp|udp))?$/); return m && { ip: m[1] || "", host: m[2] || "", cont: m[3], proto: m[4] || "tcp" }; }),
      env: list("environment", (b, l) => { const m = l ? unq(b).match(/^([^=]+)(?:=([^]*))?$/) : b.match(/^("[^"]+"|'[^']+'|[^:\s]+):(?:\s+(.*))?$/); return m && { k: unq(m[1]), v: dollar(l ? m[2] || "" : unq(m[2] || "")) }; }),
      vols: list("volumes", (b) => { const p = unq(b).split(":"); return p.length === 2 || p.length === 3 ? { name: p[0], target: p[1], mode: p[2] || "" } : null; }),
      other: Object.keys(k).filter((n) => !["image", "ports", "environment", "volumes", "mem_limit", "cpus", "restart"].includes(n)) };
  }

  // 비교에 쓰는 모양: 주석과 빈 줄을 뺀 항목별 글
  function parts(text) {
    const { L, top, svcs } = scan(text), code = (a, b) => L.slice(a, b).filter((l) => !blank(l)).map((l) => { const m = l.match(/^(\s*(?:- )?(?:[^\s"'#]+:\s+)?)(.*)$/); return m[1] + cut(m[2])[0]; }).join("\n").trimEnd();
    const out = { svcs: {}, top: Object.entries(top).filter(([n]) => n !== "services").map(([n, v]) => n + code(v.start, v.end)).join("\n") };
    for (const [n, s] of Object.entries(svcs)) out.svcs[n] = Object.fromEntries(Object.entries(s.keys).map(([k, v]) => [k, code(v.start, v.end)]));
    return out;
  }
  // 가장 넓게 연 범위. 서버는 이보다 넓은 포트를 거부한다
  function exposure(text, auto) {
    const { L, svcs } = scan(text), all = ["local", "lan", "internet"];
    let most = 0;
    for (const n of Object.keys(svcs)) {
      const p = read(text, n).ports, k = svcs[n].keys.ports;
      const found = p ? p.map((x) => scopeOf(x.ip) || auto) : [auto, ...(L.slice(k.start, k.end).join("\n").match(/\d+\.\d+\.\d+\.\d+|::1?/g) || []).map(scopeOf)];
      for (const s of found) most = Math.max(most, all.indexOf(s));
    }
    return all[most];
  }
  // 서버가 늘 거부하는 설정의 줄. 적용하기 전에 알려 주려는 것이고 실제 검사는 서버가 한다
  function denied(text) {
    const { L, svcs } = scan(text), out = [];
    for (const s of Object.values(svcs)) for (const [k, r] of Object.entries(s.keys)) {
      const all = L.slice(r.start, r.end).filter((l) => !blank(l)).join("\n"), val = unq(r.value), add = (code, line = r.start) => out.push({ line, code });
      if (k === "privileged" && val !== "false") add("privileged");
      if (k === "devices") add("devices");
      if (["network_mode", "pid", "ipc"].includes(k) && val === "host") add({ network_mode: "host_network", pid: "host_pid", ipc: "host_ipc" }[k]);
      if (k === "security_opt" && /unconfined|disable/.test(all)) add("security_opt");
      if (k === "env_file") add("env_file");
      if (k === "volumes") for (let i = r.start; i < r.end; i++) {
        const l = blank(L[i]) ? "" : L[i].replace(/^\s*volumes:\s*/, "");
        if (/(^\s*- *|[[,] *)["']?[~/][^:]*:/.test(l)) add("bind_outside", i);
        else if ((l.match(/(?:^\s*- *|[[,] *)["']?\.[^:,\]]*:[^,\]"'\s]*/g) || []).some((x) => !/:ro\b/.test(x))) add("bind_writable", i);   // 읽기 전용이 아닌 묶음 폴더
      }
    }
    return out;
  }
  // 서버 폴더 연결을 볼륨으로 바꾼다. 파일 하나를 연결한 것은 그 파일이 든 폴더째로 바꾼다. {text, vols: [{name, target}]} 또는 바꿀 수 없으면 null
  function toVolumes(text, line) {
    const { L, svcs } = scan(text), svc = Object.keys(svcs).find((n) => line >= svcs[n].start && line < svcs[n].end), g = svc && rows(L, svcs[svc].keys.volumes);
    if (!g) return null;
    const used = new Set(volumes(text)), vols = [], targets = new Set(), isBind = (b) => /^[~/.]/.test(unq(b));
    const next = [];
    for (const r of g.rows) {
      const p = unq(r.body).split(":");
      if (!isBind(r.body)) { targets.add(p[1]); next.push({ ...r }); continue; }
      let to = (p[1] || "").replace(/\/+$/, "");
      if (p.length < 2 || p.length > 3 || !to.startsWith("/")) return null;
      if (/\.[A-Za-z0-9]{1,8}$/.test(to) && !/\.d$/.test(to)) to = to.slice(0, to.lastIndexOf("/"));
      if (to.split("/").length < 3 && p[1].replace(/\/+$/, "") !== to || !to) return null;   // /app.conf 처럼 맨 위 폴더가 되는 것
      if (targets.has(to)) continue;   // 같은 폴더의 다른 파일
      targets.add(to);
      const base = to.split("/").pop().replace(/[^A-Za-z0-9_-]/g, "").replace(/^[^A-Za-z0-9]+/, "").toLowerCase() || "data";
      let name = base, i = 1;
      while (used.has(name)) name = `${base}${++i}`;
      used.add(name); vols.push({ name, target: to });
      next.push({ ...r, body: `${name}:${to}${/(^|,)ro(,|$)/.test(p[2] || "") ? ":ro" : ""}` });
    }
    return { svc, vols, text: vols.reduce((x, v) => addVolume(x, v.name), setRows(text, svc, "volumes", () => next, true)) };
  }
  // .env 파일의 글 → [[이름, 값]]
  function envLines(text) {
    return text.split(/\r?\n/).map((l) => l.trim().replace(/^export\s+/, "").match(/^([A-Za-z_][\w.-]*)\s*=\s*(.*)$/)).filter(Boolean).map((m) => {
      const v = m[2].match(/^"((?:[^"\\]|\\.)*)"|^'([^']*)'/);
      return [m[1], v ? (v[1] !== undefined ? v[1].replace(/\\n/g, "\n").replace(/\\(.)/g, "$1") : v[2]) : m[2].replace(/\s+#.*$/, "")];
    });
  }
  // 새 글에서 이전 글에 없던 줄
  function changed(a, b) {
    let A = a.split("\n"), B = b.split("\n"), from = 0;
    while (from < A.length && from < B.length && A[from] === B[from]) from++;
    while (A.length > from && B.length > from && A[A.length - 1] === B[B.length - 1]) { A.pop(); B.pop(); }
    A = A.slice(from); B = B.slice(from);
    const D = Array.from({ length: A.length + 1 }, () => new Uint16Array(B.length + 1)), out = new Set();
    for (let i = A.length - 1; i >= 0; i--) for (let j = B.length - 1; j >= 0; j--) D[i][j] = A[i] === B[j] ? D[i + 1][j + 1] + 1 : Math.max(D[i + 1][j], D[i][j + 1]);
    for (let i = 0, j = 0; j < B.length;) if (i < A.length && A[i] === B[j]) { i++; j++; } else if (i < A.length && D[i + 1][j] >= D[i][j + 1]) i++; else out.add(from + j++);
    return out;
  }
  return { scan, read, rows, setRows, setOne, toVolumes, envLines, addVolume, addService, dropService, volumes, parts, exposure, denied, changed, mem, scopeOf, q, unq };
})();

// data: /api/stacks/<이름>/source 의 응답. opt: {svc, reveal(service, key), version(id), history(), reload(), apply(body, 다시 만들 서비스들, 진행을 보여 줄 자리)}
// 새로 만들 때는 opt.create 에 {names: 쓸 수 없는 이름, kept: 데이터가 남은 이름, draft: 쓰던 것}
// 서비스 추가: opt.images() 는 추천할 이름들, opt.hints(이미지, 진행을 보여 줄 자리) 는 {ports, volumes} 또는 null
window.DAC.editor = (data, opt) => {
  const { t, el, button, fmt, fmtTime, showError, historyBox, form: formBox, Yaml: Y } = window.DAC;
  const MASK = "***", LIVE = ["mem_limit", "cpus", "restart"], STEPS = [32, 48, 64, 96, 128, 192, 256, 384, 512, 768, 1024, 1536, 2048, 3072, 4096, 8192];
  const isSecret = (k, v) => !(/_FILE$/i.test(k) && v.startsWith("/")) && (/PASS|SECRET|TOKEN|KEY|CREDENTIAL|PRIVATE/i.test(k) || /:\/\/[^/\s:@]*:[^@\s]+@/.test(v));
  const ed = { text: data.text, svc: opt.svc, fresh: {}, seen: {}, version: null, backup: true, err: null, model: null, working: false };
  const NEEDS = { postgres: "POSTGRES_PASSWORD", mysql: "MYSQL_ROOT_PASSWORD", mariadb: "MARIADB_ROOT_PASSWORD" };   // 없으면 켜지지 않는 이미지
  const DB_PORTS = [1433, 1521, 3306, 5432, 6379, 9042, 9200, 11211, 27017];
  const randomText = () => { const a = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"; return Array.from(crypto.getRandomValues(new Uint32Array(20)), (x) => a[x % a.length]).join(""); };
  const form = el("div", { class: "ed-fields" }), svcs = el("div", {}), pre = el("pre", { "aria-hidden": "true" }), ta = el("textarea", { spellcheck: "false", autocapitalize: "off", autocomplete: "off", wrap: "off", "aria-label": t("ed.yaml") });
  const code = el("div", { class: "code" }, pre, ta), errs = el("p", { class: "error small", role: "alert" }), sum = el("div", { class: "ed-sum", "aria-live": "polite" }), job = el("div", {});
  const undo = button(t("ed.undo"), () => reset(), ""), go = button(t(opt.create ? "ed.make" : "ed.apply"), apply, "primary");
  const name = el("input", { type: "text", id: "ed-name", maxlength: 40, autocomplete: "off", spellcheck: "false" }), top = opt.create ? el("div", { class: "f ed-name" }, el("label", { for: "ed-name" }, t("ed.name")), name) : null;
  const picked = el("span", { class: "small", role: "status" }), hist = opt.create ? null : historyBox({ load: opt.history, pick });
  const names = el("datalist", { id: "new-images" }), img = el("input", { type: "text", id: "new-image", list: "new-images", placeholder: "nginx:1.30", autocomplete: "off", spellcheck: "false" }), plus = button(t("ed.add_go"), add, "primary");
  // 누르면 이미지 칸을 채울 뿐이다. 버전을 적어 둔다 (latest 는 언제 바뀔지 모른다)
  const OFTEN = ["nginx:1.29", "httpd:2.4", "postgres:17", "mysql:8.4", "mariadb:11.8", "redis:8", "mongo:8", "adminer:5"];
  const often = el("div", { class: "often", role: "group", "aria-label": t("ed.often") }, OFTEN.map((x) => button(x, () => { img.value = x; autoName(); img.focus(); })));
  const adder = el("div", { class: "f ed-add", hidden: "" }, el("label", { for: "new-image" }, t("ed.add_image")), often, el("div", { class: "row" }, img, plus), names, el("p", { class: "muted small" }, t("ed.add_help")));
  const node = el("div", { class: "ed-wrap" }, el("div", { class: "ed" }, el("div", { class: "ed-form" }, svcs, adder, top, form), el("div", { class: "ed-yaml" }, el("div", { class: "ed-head" }, el("b", {}, "Compose YAML"), picked), code, errs, hist?.node)), job, el("div", { class: "ed-foot" }, sum, el("div", { class: "ed-btns" }, undo, go)));
  const fresh = () => (ed.fresh[ed.svc] ||= {}), seen = () => (ed.seen[ed.svc] ||= {}), dirty = () => ed.text !== data.text || !!ed.version || Object.values(ed.fresh).some((o) => Object.keys(o).length);

  // 서버가 거부할 줄. 예전부터 있던 env_file 은 그대로 둔다
  const denied = () => Y.denied(ed.text).filter((d) => d.code !== "env_file" || !/^\s+env_file:/m.test(data.text));
  // 막힌 줄 옆에 고치는 방법을 둔다. 누르면 글만 바뀐다
  function denials(no) {
    return no.map((d) => {
      const why = t("ed.err_line", { n: d.line + 1, why: t(d.code === "env_file" ? "ed.env_file" : `policy.${d.code}`) }), bind = d.code.startsWith("bind_") && Y.toVolumes(ed.text, d.line);
      return el("span", {}, why, " ", bind ? button(t("ed.to_volume"), () => toVolume(d.line)) : d.code === "env_file" ? button(t("ed.env_paste"), () => pasteEnv(d.line)) : d.code.startsWith("bind_") ? t("ed.to_volume_no") : null);
    });
  }
  function toVolume(line) {
    const r = Y.toVolumes(ed.text, line);
    if (!r) return;
    ed.text = r.text; ed.svc = r.svc;
    ed.made = [...(ed.made || []), ...r.vols];
    parse(); paint(true); draw(); foot();
    form.querySelector("fieldset:last-of-type input")?.focus();
  }
  async function pasteEnv(line) {
    const s = Y.scan(ed.text).svcs, svc = Object.keys(s).find((n) => line >= s[n].start && line < s[n].end);
    const v = await formBox({ title: t("ed.env_paste"), intro: t("ed.env_paste_help"), submit: t("ed.env_paste_ok"), fields: [{ name: "text", label: t("ed.env_paste_label"), type: "textarea", attrs: { rows: 8, spellcheck: "false" } }] });
    if (!v) return;
    ed.svc = svc; parse();
    const got = new Map(Y.envLines(v.text)), had = new Set((ed.model.env || []).map((e) => e.k));
    if (!ed.model.env) { showError(new Error(t("ed.yaml_only"))); return; }
    for (const [k, x] of got) {
      if (had.has(k)) continue;   // 환경변수에 직접 적은 값이 env_file 보다 먼저다
      const hide = isSecret(k, x) && x;
      if (hide) fresh()[k] = x;
      addRow("environment", envText(k, hide ? MASK : x), false);
    }
    put((x) => Y.setOne(x, svc, "env_file", null));
    draw(); foot();
  }

  function parse() {
    try {
      ed.list = Object.keys(Y.scan(ed.text).svcs);
      if (!ed.list.includes(ed.svc)) ed.svc = ed.list[0];
      ed.model = Y.read(ed.text, ed.svc);
      ed.err = null;
    } catch (e) { if (!e.code) throw e; ed.err = e; }
  }
  function paint(show = false) {
    if (ta.value !== ed.text) ta.value = ed.text;
    const mark = opt.create ? new Set() : Y.changed(data.text, ed.text), bad = new Set(ed.err ? (ed.text.trim() ? [ed.err.line] : []) : denied().map((d) => d.line)), s = !ed.err && ed.list.length > 1 ? Y.scan(ed.text).svcs : null, other = s ? Object.entries(s).filter(([n]) => n !== ed.svc).map(([, v]) => v) : [];
    pre.replaceChildren(...ed.text.split("\n").map((l, i) => {
      const m = l.match(/^(\s*(?:- )?)([\w.-]+)(:)(?=\s|$)(.*)$/), note = (x) => { const c = x.match(/^(|.*?\s)(#.*)$/); return c ? [c[1], el("i", { class: "c" }, c[2])] : [x]; };
      const cls = bad.has(i) ? " bad" : mark.has(i) || !opt.create && m && ed.fresh[ed.svc]?.[m[2]] !== undefined && !other.some((o) => i >= o.start && i < o.end) ? " chg" : other.some((o) => i >= o.start && i < o.end) ? " dim" : "";
      return el("span", { class: `ln${cls}`, "data-n": i + 1 }, ...(m ? [m[1], el("i", { class: "k" }, m[2]), m[3], ...note(m[4])] : note(l || " ")));
    }));
    ta.style.height = `${Math.max(3, pre.childNodes.length) * 20 + 24}px`;
    errs.textContent = ed.err && ed.text.trim() ? t("ed.err_line", { n: ed.err.line + 1, why: t(`ed.err.${ed.err.code}`) }) : "";
    const c = show && [...pre.querySelectorAll(".chg")].pop();
    if (c && (c.offsetTop < code.scrollTop || c.offsetTop > code.scrollTop + code.clientHeight - 30)) code.scrollTop = c.offsetTop - 60;
  }

  // ------------------------------------------------------------ 바뀐 것
  const NAME = { image: "containers.d.image", ports: "containers.d.ports", environment: "ed.env", volumes: "box.volumes", networks: "containers.d.networks", mem_limit: "containers.d.memory", cpus: "containers.d.cpus", restart: "containers.d.restart" };
  function changes() {
    let a, b;
    try { a = Y.parts(data.text); b = Y.parts(ed.text); } catch { return { unknown: true, redo: null, live: [], notes: [], data: true }; }
    const out = { redo: [], live: [], notes: [], added: [], data: false }, short = (x) => x.replace(/^[^:]+:\s*/, "").replace(/\s*\n\s*/g, " ");
    for (const n of Object.keys(b.svcs)) {
      const o = a.svcs[n], s = b.svcs[n], pre_ = Object.keys(b.svcs).length > 1 ? `${n} ` : "";
      if (!o) { out.redo.push(n); out.added.push(n); out.notes.push(t("ed.added", { name: n })); continue; }
      const keys = [...new Set([...Object.keys(o), ...Object.keys(s)])].filter((k) => o[k] !== s[k]), secret = Object.keys(ed.fresh[n] || {});
      if (secret.length && !keys.includes("environment")) keys.push("environment");
      if (!keys.length) continue;
      const live = keys.every((k) => LIVE.includes(k) && (k === "restart" || o[k] && s[k])) && !s.memswap_limit && !s.mem_reservation && !s.deploy;
      out[live ? "live" : "redo"].push(n);
      if (keys.includes("image") && s.volumes) out.data = true;
      for (const k of keys) out.notes.push(`${pre_}${NAME[k] ? t(NAME[k]) : k}${["image", ...LIVE].includes(k) ? `: ${o[k] ? short(o[k]) : t("ed.none")} → ${s[k] ? short(s[k]) : t("ed.none")}` : k === "environment" && secret.length ? `: ${secret.join(", ")}` : ""}`);
    }
    const gone = Object.keys(a.svcs).filter((n) => !b.svcs[n]);
    for (const n of gone) out.notes.push(t("ed.removed", { name: n }));
    if (a.top !== b.top) { out.notes.push(t("ed.top")); const more = b.top.split("\n"); if (!out.redo.length || out.added.length && !a.top.split("\n").every((l) => !l || more.includes(l))) out.redo = Object.keys(b.svcs); }   // 있던 것을 고쳤으면 모두 다시 만들 수 있다
    if (gone.length || ed.version) out.redo.push(...out.live.splice(0));
    out.gone = gone.length > 0;
    return out;
  }
  function footNew(no, clash) {
    const bad = !/^[a-z0-9][a-z0-9_-]*$/.test(data.name) ? t("ed.name_bad") : opt.create.names.includes(data.name) ? t("ed.name_used", { name: data.name }) : null, lines = [];
    let head = `✓ ${t("ed.can_make", { n: ed.list?.length || 0 })}`, cls = "live";
    if (!ed.text.trim()) [cls, head] = ["", t("ed.paste")];
    else if (no.length) { [cls, head] = ["no", `✕ ${t("ed.denied")}`]; lines.push(...denials(no)); }
    else if (clash) [cls, head] = ["no", `✕ ${t("ed.clash", { port: clash.host })}`];
    else if (bad) [cls, head] = ["no", `✕ ${bad}`];
    else if (ed.err) [cls, head] = ["re", t("ed.unknown_new")];
    if (cls === "live") {
      const open = Y.exposure(ed.text, "local");
      lines.push(open === "internet" ? `⚠ ${t("ed.internet")}` : t(`ed.open.${open}`));
      if (ed.made?.length) lines.push(t("ed.made_volumes", { names: ed.made.map((v) => `${v.name} → ${v.target}`).join(", ") }));
      if (opt.create.kept.includes(data.name)) lines.push(t("ed.name_kept", { name: data.name }));
    }
    sum.className = `ed-sum ${cls}`;
    sum.replaceChildren(el("b", {}, head), ...lines.map((x) => el("span", {}, x)));
    ed.useBackup = () => false;
    undo.hidden = true; go.disabled = !["live", "re"].includes(cls) || ed.working || ed.adding;
  }
  function foot() {
    const ch = opt.create ? {} : changes(), dirt = dirty(), no = ed.err ? [] : denied(), clash = ed.err ? null : ed.list.flatMap((n) => Y.read(ed.text, n).ports || []).find((p) => p.host && data.ports.includes(+p.host));
    if (opt.create) { footNew(no, clash); return; }
    let cls = "", head = "", ok = dirt;
    const lines = ch.notes.slice(0, 8);
    if (no.length) { cls = "no"; ok = false; head = `✕ ${t("ed.denied")}`; lines.splice(0, 9, ...denials(no)); }
    else if (clash) { cls = "no"; ok = false; head = `✕ ${t("ed.clash", { port: clash.host })}`; lines.length = 0; }
    else if (!dirt) head = "";
    else if (ch.unknown) { cls = "re"; head = `↻ ${t("ed.unknown")}`; }
    else if (ch.added.length && ch.redo.length === ch.added.length && !ch.gone && !ed.version) { cls = "live"; head = `✓ ${t("ed.only_new", { names: ch.added.join(", ") })}`; }
    else if (ch.redo.length || ch.gone || ed.version) { cls = "re"; head = `↻ ${t("ed.redo", { names: ch.redo.join(", ") || "-" })}`; }
    else if (ch.live.length) { cls = "live"; head = `✓ ${t("ed.live")}`; }
    else head = t("ed.comment");
    if (ok && ed.made?.length) lines.push(t("ed.made_volumes", { names: ed.made.map((v) => `${v.name} → ${v.target}`).join(", ") }));
    if (!ed.err && dirt && Y.exposure(ed.text, data.auto) === "internet") lines.push(`⚠ ${t("ed.internet")}`);
    let bk = null;
    if (ok && cls === "re" && ch.data) {   // 볼륨이 있는 것의 이미지를 바꾸면 데이터 형식이 바뀔 수 있다
      bk = el("input", { type: "checkbox" }); bk.checked = ed.backup;
      bk.addEventListener("change", () => { ed.backup = bk.checked; });
    }
    ed.useBackup = () => !!bk?.checked;
    sum.className = `ed-sum ${cls}`;
    sum.replaceChildren(...[head ? el("b", {}, head) : el("span", { class: "muted" }, t("ed.same")), ...lines.map((x) => el("span", {}, x)), bk ? el("label", { class: "chk" }, bk, t("ed.backup")) : null].filter(Boolean));
    undo.disabled = !dirt || ed.working || ed.adding; go.disabled = !ok || ed.working || ed.adding;
  }

  // ------------------------------------------------------------ 설정 → YAML
  function put(fn) {
    try { ed.text = fn(ed.text); } catch (e) { if (!e.code) throw e; return; }
    const m = ed.model;
    parse();
    if (ed.err) ed.model = m;
    paint(true); foot();
  }
  const field = (label, help, ...x) => el("fieldset", { class: "f" }, el("legend", {}, t(label), help ? el("button", { type: "button", class: "tip", "aria-label": t(help), title: t(help) }, "?") : null), ...x);
  const input = (value, label, fn, attrs = {}) => { const i = el("input", { type: "text", "aria-label": label, autocomplete: "off", spellcheck: "false", ...attrs }); i.value = value; i.addEventListener("input", () => fn(i.value.trim(), i)); return i; };
  const select = (options, value, label, fn) => { const s = el("select", { "aria-label": label }, options.map(([v, n]) => el("option", { value: v }, n))); s.value = value; s.addEventListener("change", () => fn(s.value)); return s; };
  const drop = (label, fn) => { const b = el("button", { type: "button", class: "x", "aria-label": label }, "✕"); b.addEventListener("click", () => { fn(); draw(); }); return b; };
  const setRow = (key, i, body) => put((x) => Y.setRows(x, ed.svc, key, (r, list) => { r[i].body = typeof body === "function" ? body(list) : body; return r; }));
  const delRow = (key, i) => put((x) => Y.setRows(x, ed.svc, key, (r) => r.filter((_, n) => n !== i)));
  const addRow = (key, body, asList) => put((x) => Y.setRows(x, ed.svc, key, (r, list) => [...r, { body: body(list) }], asList));
  const portText = (p) => `"${p.ip ? `${p.ip}:` : ""}${p.host || p.ip ? `${p.host}:` : ""}${p.cont}${p.proto === "udp" ? "/udp" : ""}"`;
  const envText = (k, v) => (list) => { const x = v === MASK ? v : v.replace(/\$/g, "$$$$"); return list ? JSON.stringify(`${k}=${x}`) : `${/^[\w.-]+$/.test(k) ? k : JSON.stringify(k)}: ${x === "" ? '""' : Y.q(x)}`; };
  const only = (label) => field(label, null, el("p", { class: "muted small" }, t("ed.yaml_only")));

  function drawPorts(m) {
    if (!m.ports) return only("containers.d.ports");
    const who = ["local", "lan", "internet"].filter((s) => s !== "lan" || data.lan_ip).map((s) => [s, t(`ed.who.${s}`)]);
    return field("containers.d.ports", "ed.help.ports", ...m.ports.map((p, i) => {
      const set = () => setRow("ports", i, portText(p));
      return el("div", { class: "row port" }, input(p.host, t("ed.port_host"), (v) => { p.host = v; set(); }, { inputmode: "numeric" }), "→", input(p.cont, t("ed.port_cont"), (v) => { p.cont = v; set(); }, { inputmode: "numeric" }),
        select(who, Y.scopeOf(p.ip) || data.auto, t("create.who"), (v) => { p.ip = { local: "127.0.0.1", lan: data.lan_ip, internet: "0.0.0.0" }[v]; set(); }), drop(t("ed.drop", { name: p.host || p.cont }), () => delRow("ports", i)));
    }), button(`+ ${t("containers.d.ports")}`, () => { let h = 8080; while (data.ports.includes(h) || m.ports.some((p) => +p.host === h)) h++; addRow("ports", () => `"127.0.0.1:${h}:80"`, true); draw("ports"); }));
  }
  function drawEnv(m) {
    if (!m.env) return only("ed.env");
    // 비밀로 보이는 값은 글에 *** 로 두고 따로 보낸다
    const hide = (e, i) => { if (e.v && e.v !== MASK) fresh()[e.k] = e.v; e.v = MASK; setRow("environment", i, envText(e.k, MASK)); draw(); };
    return field("ed.env", "ed.help.env", ...m.env.map((e, i) => {
      const f = fresh(), secret = e.v === MASK || isSecret(e.k, e.v), shown = seen()[e.k];
      const name = input(e.k, t("ed.env_name"), (v) => { if (e.k in f) { f[v] = f[e.k]; delete f[e.k]; } e.k = v; setRow("environment", i, envText(v, e.v)); });
      const value = input(!secret ? e.v : f[e.k] ?? shown ?? (e.v === MASK ? "" : e.v), t("ed.env_value", { name: e.k }), (_, box) => {
        const v = box.value;
        if (secret && e.v === MASK) { if (v && v !== shown) f[e.k] = v; else delete f[e.k]; paint(); foot(); } else { e.v = v; setRow("environment", i, envText(e.k, v)); }
      }, secret && shown === undefined ? { type: "password", autocomplete: "new-password", ...(e.v === MASK && f[e.k] === undefined && !opt.create ? { placeholder: t("ed.kept") } : {}) } : {});
      for (const x of [name, value]) x.addEventListener("change", () => { if (e.k && e.v !== MASK && e.v && isSecret(e.k, e.v)) setTimeout(() => hide(e, i)); });
      const eye = !secret ? button(t("ed.hide"), () => hide(e, i)) : shown !== undefined ? button(t("ed.cover"), () => { delete seen()[e.k]; draw(); })
        : e.v === MASK && !ed.version && !opt.create && f[e.k] === undefined ? button(t("ed.show"), async () => { seen()[e.k] = await opt.reveal(ed.svc, e.k); draw(); }) : f[e.k] !== undefined ? button(t("ed.show"), () => { seen()[e.k] = f[e.k]; draw(); }) : null;
      return el("div", { class: "row env" }, name, value, eye, drop(t("ed.drop", { name: e.k }), () => { delete f[e.k]; delRow("environment", i); }));
    }), button(`+ ${t("ed.env")}`, () => { let n = 1; while (m.env.some((x) => x.k === `NAME_${n}`)) n++; addRow("environment", (list) => envText(`NAME_${n}`, "")(list), false); draw("env"); }));
  }
  function drawVolumes(m) {
    if (!m.vols) return only("box.volumes");
    const set = (v, i) => setRow("volumes", i, `${v.name}:${v.target}${v.mode ? `:${v.mode}` : ""}`), top = (v) => { if (/^[a-zA-Z0-9][\w.-]*$/.test(v.name)) put((x) => Y.addVolume(x, v.name)); };
    return field("box.volumes", "ed.help.volumes", ...m.vols.map((v, i) => {
      const name = input(v.name, t("ed.vol_name"), (x) => { v.name = x; set(v, i); });
      name.addEventListener("change", () => top(v));
      return el("div", { class: "row" }, name, "→", input(v.target, t("ed.vol_target"), (x) => { v.target = x; set(v, i); }), drop(t("ed.drop", { name: v.name }), () => delRow("volumes", i)));
    }), button(`+ ${t("box.volumes")}`, () => { let n = "data", i = 1; while (new RegExp(`\\b${n}\\b`).test(ed.text.replace(/\/\S*/g, ""))) n =   /* 다른 서비스의 볼륨을 함께 쓰지 않게 */ `data${++i}`; addRow("volumes", () => `${n}:/data${i > 1 ? i : ""}`, true); put((x) => Y.addVolume(x, n)); draw("vol"); }));
  }
  // ------------------------------------------------------------ 서비스 고르기, 추가, 추가한 것 빼기
  const had = () => { try { return Object.keys(Y.scan(data.text).svcs); } catch { return []; } };
  function openAdd(on) {
    adder.hidden = !on;
    if (on && !names.childNodes.length) opt.images().then((l) => names.replaceChildren(...l.map((x) => el("option", { value: x }))), () => {});
  }
  function drawServices() {
    const empty = !ed.text.trim();
    if (empty) openAdd(true); else if (ed.err) openAdd(false);
    svcs.hidden = !!ed.err;
    if (ed.err) return;
    const more = button(`+ ${t("ed.add")}`, () => { openAdd(adder.hidden); more.setAttribute("aria-expanded", String(!adder.hidden)); if (!adder.hidden) img.focus(); });
    more.setAttribute("aria-expanded", String(!adder.hidden));
    svcs.replaceChildren(field("ed.service", "ed.help.service", el("div", { class: "row svc" },
      ed.list.length > 1 ? select(ed.list.map((n) => [n, n]), ed.svc, t("ed.service"), (v) => { ed.svc = v; parse(); paint(); draw(); foot(); }) : el("b", {}, ed.svc),
      had().includes(ed.svc) ? null : drop(t("ed.drop", { name: ed.svc }), remove), more),
    ed.list.length > 1 ? el("p", { class: "muted small" }, t("ed.reach", { name: ed.svc })) : null));
  }
  function remove() {   // 아직 만들지 않은 것만
    let old = [];
    try { old = Y.volumes(data.text); } catch { /* 빈 글 */ }
    delete ed.fresh[ed.svc]; delete ed.seen[ed.svc];
    ed.text = Y.dropService(ed.text, ed.svc, old);
    parse();
    if (opt.create && !ed.err && ed.list.length === 1 && ed.linked && !Y.scan(ed.text).svcs[ed.svc].keys.container_name) ed.text = Y.setOne(ed.text, ed.svc, "container_name", ed.linked);
    parse(); paint(); foot();
  }
  async function add() {
    const image = img.value.trim();
    if (!image) { img.focus(); return; }
    ed.adding = plus.disabled = true; foot();
    try {
      const h = await opt.hints(image, job);
      if (!h) return;   // 내려받지 못한 이유는 job 자리에 있다
      job.replaceChildren();
      parse();
      if (ed.err && ed.text.trim()) { showError(new Error(t("ed.add_err"))); return; }   // 그사이 글을 고치다 만 것
      insert(image, h);
      img.value = ""; openAdd(false);
      parse(); paint(true); draw(); foot();
      svcs.querySelector(".btn")?.focus();
    } finally { ed.adding = plus.disabled = false; foot(); }
  }
  const uniq = (x, no, sep = "-") => { let n = x, i = 1; while (no(n)) n = `${x}${sep}${++i}`; return n; };
  const baseOf = (image) => image.split("@")[0].split("/").pop().split(":")[0].toLowerCase().replace(/[^a-z0-9_-]/g, "-").replace(/^[^a-z0-9]+/, "").slice(0, 30);
  const freeName = (base) => uniq(base, (n) => opt.create.names.includes(n) || opt.create.kept.includes(n));
  // 이름을 직접 적지 않았으면 이미지 이름을 따라간다
  let guessed = "";
  function autoName() {
    if (!opt.create || ed.text.trim() || data.name !== guessed) return;
    const base = baseOf(img.value.trim());
    name.value = data.name = guessed = base ? freeName(base) : "";
    foot();
  }
  img.addEventListener("input", autoName);
  // 이미지 이름과 이미지가 알려 준 포트·볼륨으로 서비스 하나를 쓴다
  function insert(image, h) {
    const first = !ed.text.trim(), list = first ? [] : ed.list;
    const base = baseOf(image) || "app", svc = uniq(base, (n) => list.includes(n));
    if (first && !data.name) name.value = data.name = freeName(base);
    const used = new Set([...data.ports, ...(ed.text.match(/\d+(?=:\d)/g) || []).map(Number)]), free = (p) => { let n = p < 1024 ? 8080 : p; while (used.has(n)) n++; used.add(n); return n; };
    const vols = [], old = first ? [] : Y.volumes(ed.text), need = NEEDS[base], part = (k, rows) => rows.length ? [`    ${k}:`, ...rows] : [];
    const ports = h.ports.filter((p) => !DB_PORTS.includes(p)).slice(0, 2).map((p) => `      - "127.0.0.1:${free(p)}:${p}"`);
    const mounts = h.volumes.map((v) => { const k = uniq(v.split("/").pop().replace(/[^A-Za-z0-9_-]/g, "").replace(/^[^A-Za-z0-9]+/, "").toLowerCase() || "data", (n) => vols.includes(n) || old.includes(n), ""); vols.push(k); return `      - ${k}:${v}`; });
    let nets = [];
    if (!first) {   // 지금 보고 있는 서비스와 같은 네트워크에 넣어야 서로 닿는다
      const { L, svcs: all } = Y.scan(ed.text), g = Y.rows(L, all[ed.svc].keys.networks);
      if (g?.list) nets = g.rows.map((r) => `      - ${r.body}`);
      // 하나일 때 묶음 이름과 같게 둔 컨테이너 이름은, 여럿이 되면 도커가 정하게 한다
      if (opt.create && ed.linked) for (const n of list) if (all[n].keys.container_name && Y.unq(all[n].keys.container_name.value) === ed.linked) ed.text = Y.setOne(ed.text, n, "container_name", null);
    }
    if (first) ed.linked = data.name;
    if (need) ed.fresh[svc] = { [need]: randomText() };
    ed.text = Y.addService(ed.text, svc, [`    image: ${image}`, ...(first ? [`    container_name: ${data.name}`] : []), ...part("ports", ports), ...part("environment", need ? [`      ${need}: "***"`] : []), ...part("volumes", mounts), ...part("networks", nets), "    restart: unless-stopped"], vols);
    ed.svc = svc;
  }
  function draw(focus = "") {
    drawServices();
    form.inert = !!ed.err; form.classList.toggle("off", !!ed.err && !!ed.text.trim());
    if (ed.err) { if (!form.childNodes.length || !ed.text.trim()) form.replaceChildren(el("p", { class: "muted" }, t(ed.text.trim() ? "ed.no_form" : "ed.paste_form"))); return; }
    const m = ed.model, mb = m.memory ? Y.mem(m.memory) : 0, size = (n) => n ? fmt.bytes(n * 2 ** 20) : t("containers.unlimited"), image = () => put((x) => Y.setOne(x, ed.svc, "image", `${m.image}${m.tag ? `:${m.tag}` : ""}`));
    const out = el("output", {}, mb === null ? m.memory : size(mb)), range = el("input", { type: "range", min: 0, max: STEPS.length, step: 1, "aria-label": t("containers.d.memory") }), near = STEPS.findIndex((x) => x >= mb);
    range.value = mb ? (near < 0 ? STEPS.length : near + 1) : 0;
    range.setAttribute("aria-valuetext", out.textContent);
    range.addEventListener("input", () => { const n = STEPS[range.value - 1] || 0; out.textContent = size(n); range.setAttribute("aria-valuetext", size(n)); put((x) => Y.setOne(x, ed.svc, "mem_limit", n ? n >= 1024 && n % 1024 === 0 ? `${n / 1024}g` : `${n}m` : null)); });
    const cpus = [...new Set(["", "0.5", "1", "2", "4", m.cpus])].map((c) => [c, c || t("containers.unlimited")]), rs = [...new Set(["no", "unless-stopped", "always", "on-failure", m.restart || "no"])].map((r) => [r, ["no", "unless-stopped", "always", "on-failure"].includes(r) ? t(`containers.restart.${r}`) : r]);
    form.replaceChildren(...[m.image || !m.other.includes("build") ? field("containers.d.image", "ed.help.image", el("div", { class: "row image" }, input(m.image, t("containers.d.image"), (v, box) => { const c = v.match(/^(.+):([\w.-]+)$/); m.image = c ? c[1] : v; if (c) { m.tag = c[2]; box.closest(".row").lastChild.value = c[2]; } image(); }), ":", input(m.tag, t("ed.tag"), (v) => { m.tag = v; image(); }, { placeholder: "latest" }))) : null,
      drawPorts(m),
      field("containers.d.memory", "ed.help.memory", el("div", { class: "row" }, range, out)),
      el("div", { class: "row two" }, field("containers.d.cpus", null, select(cpus, m.cpus, t("containers.d.cpus"), (v) => put((x) => Y.setOne(x, ed.svc, "cpus", v || null)))),
        field("containers.d.restart", null, select(rs, m.restart || "no", t("containers.d.restart"), (v) => put((x) => Y.setOne(x, ed.svc, "restart", v === "no" ? '"no"' : v))))),
      drawEnv(m), drawVolumes(m), m.other.length ? el("p", { class: "muted small" }, t("ed.other", { names: m.other.join(", ") })) : null].filter(Boolean));
    if (focus) [...form.querySelectorAll({ ports: ".port", env: ".env", vol: "fieldset:last-of-type .row" }[focus])].pop()?.querySelector("input")?.focus();
  }

  // ------------------------------------------------------------ YAML → 설정
  ta.addEventListener("input", () => { if (!ed.text.trim()) openAdd(false); ed.text = ta.value; parse(); paint(); draw(); foot(); });   // 글을 붙여 넣으면 추가 칸을 접는다
  ta.addEventListener("keydown", (e) => {   // 줄을 바꾸면 들여쓰기를 이어 준다
    if (e.key !== "Enter" || e.isComposing) return;
    const l = ta.value.slice(0, ta.selectionStart).split("\n").pop();
    e.preventDefault();
    ta.setRangeText(`\n${l.match(/^ */)[0]}${/:\s*$/.test(l) ? "  " : ""}`, ta.selectionStart, ta.selectionEnd, "end");
    ta.dispatchEvent(new Event("input"));
  });
  function load(text) { ed.text = text; ed.made = []; ed.fresh = {}; ed.seen = {}; ed.backup = true; job.replaceChildren(); parse(); paint(); draw(); foot(); }
  function reset() { ed.version = null; picked.textContent = ""; load(data.text); }
  // 변경 이력의 '되돌리기': 이전 설정을 불러오기만 한다. 바뀔 내용을 보고 '적용'을 눌러야 바뀐다
  async function pick(id) {
    if (ed.working) return;
    try {
      const v = await opt.version(id);
      ed.version = v.id;
      load(v.text);
      picked.textContent = t("ed.picked", { time: fmtTime(data.versions.find((x) => x.id === id)?.created) });
      code.scrollIntoView({ block: "nearest" }); go.focus({ preventScroll: true });
      if (v.secrets_changed.length) job.replaceChildren(el("p", { class: "small" }, t("ed.version_secrets", { names: v.secrets_changed.join(", ") })));
    } catch (err) { showError(err); }
  }

  async function apply() {
    const ch = opt.create ? {} : changes(), body = { name: data.name, text: ed.text, exposure: data.auto, create: !!opt.create, secrets: {}, version: ed.version, backup: ed.useBackup(), ...(opt.create && ed.made?.length ? { files: true } : {}) };
    try { body.exposure = Y.exposure(ed.text, data.auto); } catch { body.exposure = data.exposure; }
    for (const [s, o] of Object.entries(ed.fresh)) if (Object.keys(o).length) body.secrets[s] = o;
    ed.working = true; node.classList.add("working"); foot();
    try {
      job.scrollIntoView({ block: "nearest" });
      const j = await opt.apply(body, opt.create || ch.redo === null || ch.gone || body.backup ? null : ch.redo, job);
      if (j?.state !== "success") {
        const why = (j?.detail || "").split(", ").map((x) => x.split(": "));
        if (j?.code === "policy_denied") job.querySelector("pre")?.replaceWith(el("ul", {}, why.map(([s, c]) => el("li", {}, s === "-" ? "" : `${s}: `, t(`policy.${c}`)))));
        job.scrollIntoView({ block: "nearest" });
        hist?.load();
        return;
      }
      if (opt.create) return;
      ed.made = [];
      Object.assign(data, await opt.reload());
      reset(); hist.load();
    } finally { ed.working = false; node.classList.remove("working"); foot(); }
  }
  if (opt.create) {
    const d = opt.create.draft;
    if (d) { data.name = d.name; Object.assign(ed, { text: d.lan && data.lan_ip ? d.text.replaceAll(d.lan, data.lan_ip) : d.text, fresh: d.fresh, linked: d.linked, svc: d.svc }); }
    name.value = data.name;
    ta.placeholder = "services:\n  web:\n    image: …";
    name.addEventListener("input", () => {   // 하나짜리는 컨테이너 이름도 함께 바꾼다
      data.name = name.value.trim();
      if (ed.linked && /^[a-z0-9][a-z0-9_-]*$/.test(data.name)) {
        const c = !ed.err && ed.list.length === 1 && Y.scan(ed.text).svcs[ed.svc].keys.container_name;
        if (c && Y.unq(c.value) === ed.linked) ed.text = Y.setOne(ed.text, ed.svc, "container_name", data.name);
        ed.linked = data.name;
      }
      parse(); paint(); foot();
    });
  }
  hist?.load(); parse(); paint(); draw(); foot();
  return { node, dirty, focus: () => (adder.hidden ? name : img).focus(), draft: () => ({ name: data.name, text: ed.text, fresh: ed.fresh, linked: ed.linked, svc: ed.svc, lan: data.lan_ip }), get working() { return ed.working; }, pick(svc) { if (svc && svc !== ed.svc && !ed.err && ed.list.includes(svc)) { ed.svc = svc; parse(); paint(); draw(); foot(); } } };
};
