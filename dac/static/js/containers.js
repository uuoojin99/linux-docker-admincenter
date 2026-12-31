"use strict";
// 첫 화면: 서버마다 컨테이너 상자를 늘어놓고, 누르면 오른쪽에서 상세를 연다. 4초마다 새로 읽는다.
// 서버마다 따로 읽으므로 한 서버가 느리거나 끊겨도 나머지는 그대로다.
(() => {
  const { t, el, chip, fmt, fmtTime, button, pool, getJSON, send, showError, toast, form, confirmTyped, confirmSimple, secretBox, watchJob, chart, svg, pct, editor, backupBox, historyBox, filesBox, importBox, logBox, access, on, store, titleCount } = window.DAC;
  const $ = (id) => document.getElementById(id);
  const bar = $("bar"), area = $("servers"), panel = $("panel"), layout = panel.parentElement, band = $("fix");
  const EVERY = 4000, HIDDEN_EVERY = 30000, NO_LINK = ["bridge", "host", "none"], UP = ["running", "paused", "restarting"];
  const servers = [];   // {id, name, data, seen, lost, busy: Map(이름 → 문구), loading}
  const FILTER = store.get("dac_filter", {}), FOLDED = store.get("dac_folded", []);   // 새로고침해도 남는 것: 거르기, 연결선, 접은 묶음
  const ui = { q: "", srv: String(FILTER.srv || ""), st: ["run", "stop", "bad", "warn"].includes(FILTER.st) ? FILTER.st : "", lines: store.get("dac_lines") === true, view: store.get("dac_view") === "list" ? "list" : "cards", sort: ["mem", "cpu"].includes(store.get("dac_sort")) ? store.get("dac_sort") : "name", sel: null, hover: null, all: false, folded: new Set(Array.isArray(FOLDED) ? FOLDED : []) };   // sel: {srv, kind: "box" | "stack", name, tab}
  const u = (path, s) => on(path, s.id);
  const fixed = (s) => s.lost || !!s.data?.view;   // 끊겼거나 보기만 되는 서버
  // 작업을 지켜보며 출력을 터미널에 보여 준다
  async function track(s, at, r, name = "") {
    const w = term(s, name);
    try {
      const j = await watchJob(at, { ...r.data, server: s.id, term: w.out });
      const ok = j.state === "success";
      w.end(ok, ok ? "" : [t(`job.error.${j.code}`), j.detail].filter(Boolean).join("\n"));
      return j;
    } catch (err) { w.end(false, err.message); throw err; }
  }

  // ------------------------------------------------------------ 터미널: 실행한 명령과 출력. 보기만 하고 입력은 받지 않는다
  const dock = el("section", { id: "term", "aria-label": t("term.title"), hidden: "" }), screen = el("pre", { tabindex: "0", "aria-label": t("term.title") }), state = el("span", { role: "status" });
  // 처음에는 한 줄로 접는다. 실패하면 펼친다. 직접 펼치거나 접은 것만 기억한다
  const KEEP = "dac_term_open";
  let folded = true;
  const foldBtn = button("", () => { folded = !folded; store.set(KEEP, !folded); opened = !folded; showTerm(); }, "small-btn");
  let opened = store.get(KEEP) === true;
  dock.append(el("div", { class: "term-h" }, el("b", {}, t("term.title")), state, foldBtn, button(t("common.close"), () => { dock.hidden = true; document.body.classList.remove("term", "term-fold"); }, "small-btn")), screen);
  document.body.append(dock);
  function showTerm() {
    dock.hidden = false;
    dock.classList.toggle("fold", folded);
    document.body.classList.toggle("term", !folded);
    document.body.classList.toggle("term-fold", folded);
    foldBtn.textContent = t(folded ? "term.open" : "term.fold");
    foldBtn.setAttribute("aria-expanded", String(!folded));
    screen.scrollTop = screen.scrollHeight;
  }
  function print(text, cls = "") {
    const stick = screen.scrollHeight - screen.scrollTop - screen.clientHeight < 40;   // 위를 읽고 있으면 내리지 않는다
    for (const l of text.replace(/\x1b\[[0-9;?]*[A-Za-z]/g, "").replace(/\n$/, "").split("\n")) screen.append(el("span", { class: cls || (l.startsWith("$ ") ? "cmd-l" : "") }, `${l}\n`));
    while (screen.childNodes.length > 1500) screen.firstChild.remove();
    if (stick) screen.scrollTop = screen.scrollHeight;
  }
  function term(s, name) {
    endTail();   // 앞에서 켠 것의 로그가 이 작업의 출력에 섞이지 않게
    const from = Date.now(), who = [s.name, name].filter(Boolean).join(" · ");
    state.className = ""; state.textContent = `◌ ${who}: ${t("term.running")}`;
    folded = !opened;
    showTerm();
    print(`── ${who} · ${new Date().toLocaleTimeString()}`, "dim-l");
    return { out: print, end(ok, why = "") {
      const text = `${ok ? "✓" : "✕"} ${who}: ${t(ok ? "term.ok" : "term.fail", { sec: ((Date.now() - from) / 1000).toFixed(1) })}`;
      print(why ? `${text}\n${why}` : text, ok ? "ok-l" : "bad-l");
      state.className = ok ? "ok" : "bad"; state.textContent = text;
      if (!ok && folded) { folded = false; showTerm(); }
    } };
  }
  // 켜고 끈 컨테이너가 남긴 마지막 로그. 켠 직후의 로그도 보이게 잠시 이어서 읽는다
  let endTail = () => {};
  function tail(s, c) {
    endTail();   // 여러 개를 한꺼번에 켜면 마지막 것만 이어서 본다
    const es = new EventSource(u(`/api/containers/${c.id}/logs?tail=15`, s)), stop = () => { es.close(); clearTimeout(timer); }, timer = setTimeout(stop, 8000);
    print(`$ docker logs --tail 15 ${c.name}`);
    es.onmessage = (e) => { const ev = JSON.parse(e.data); if (ev.event === "line") print(ev.line); else if (["end", "closed", "error"].includes(ev.event)) stop(); };
    es.onerror = stop;
    endTail = stop;
  }
  async function direct(s, c, op, body = {}) {
    const w = term(s, c.name);
    print(`$ docker ${op === "remove" ? "rm" : op} ${c.name}`);
    try { await send(u(`/api/containers/${c.id}/${op}`, s), "POST", body); } catch (err) { w.end(false, err.message); throw err; }
    w.end(true);
    if (op !== "remove") tail(s, c);
  }
  const who = access($("access"), area, (s, name) => open(s, "box", name));
  const keyOf = (s, name) => `${s.id}/${name}`;
  const find = (key) => { for (const s of servers) for (const c of s.data?.containers || []) if (keyOf(s, c.name) === key) return [s, c]; return null; };
  const stackOf = (s, name) => (s.data?.stacks || []).find((x) => x.name === name);
  const membersOf = (s, name) => (s.data?.containers || []).filter((c) => c.stack === name);

  // ------------------------------------------------------------ 상태: 모양 + 글자 + 색
  function status(s, c) {
    if (s.busy.has(c.name)) return ["busy", "◌", s.busy.get(c.name)];
    if (s.lost) return ["off", "?", t("box.unknown")];
    if (c.problem?.level === "bad") return ["bad", "✕", t(`problem.${c.problem.code}`, { code: c.exit })];
    if (c.state !== "running") return c.state === "paused" ? ["warn", "‖", t("containers.state.paused")] : ["stop", "■", t(c.state === "exited" ? "box.stopped" : `containers.state.${c.state}`)];
    if (c.problem) return ["warn", "!", t(`problem.${c.problem.code}`)];
    return c.health === "starting" ? ["busy", "◌", t("box.starting")] : ["ok", "●", t("box.running")];
  }
  const mark = ([cls, icon]) => el("i", { class: `st ${cls}`, "aria-hidden": "true" }, icon);
  const icon = (name) => svg("svg", { class: "icon", "aria-hidden": "true" }, svg("use", { href: `/static/icons.svg#i-${name}` }));
  const lasting = (p) => { const sec = p?.since ? Date.now() / 1000 - p.since : 0; return sec >= 60 ? t("box.for", { time: fmt.duration(sec) }) : ""; };   // 이 상태가 얼마나 되었나
  const past = (c) => { const v = ago(c.since); return !v || v === t("box.just_now") ? v : t("box.ago", { time: v }); };
  const young = (c) => (Date.now() - new Date(c.since)) / 1000 < 90;   // 방금 켜서 아직 첫 값이 없을 수 있다
  // 보이는 내용이 바뀐 자리만 다시 그린다. 누르려던 버튼과 초점이 사라지지 않게
  const part = (node, value, build) => { const sig = JSON.stringify(value); if (node.sig !== sig) { node.sig = sig; node.replaceChildren(...[build()].flat(2).filter((x) => x != null)); } return node; };
  const ago = (iso) => { const sec = (Date.now() - new Date(iso)) / 1000; return !iso || iso.startsWith("0001") || !(sec >= 0) ? "" : sec < 60 ? t("box.just_now") : fmt.duration(sec); };
  const joined = (a, b) => a !== b && a.networks.some((n) => !NO_LINK.includes(n) && b.networks.includes(n));
  const meter = (value, max) => { const p = Math.min(100, value / max * 100), bar_ = el("span", {}); bar_.style.width = `${p}%`; return el("span", { class: `meter ${p > 90 ? "critical" : p > 80 ? "warning" : ""}` }, bar_); };
  function spark(h) {
    const v = h.slice(-24), m = Math.max(5, ...v);
    return svg("svg", { class: "spark", viewBox: "0 0 72 18", preserveAspectRatio: "none", "aria-hidden": "true" }, svg("polyline", { points: v.map((x, i) => `${(72 - (v.length - 1 - i) * 72 / 23).toFixed(1)},${(16 - x / m * 14).toFixed(1)}`).join(" ") }));
  }

  // 브라우저에서 열 주소. 서버 안에서만 열린 것은 DAC 와 같은 방법(SSH 터널 등)으로만 닿고, 노드의 것은 여기서 열 수 없다
  function portAddress(s, c, p) {
    if (s.lost || c.state !== "running" || c.tier === "db" || p.proto !== "tcp") return null;
    const host = p.scope !== "local" ? s.data.host.lan_ip : s.id === "local" ? "127.0.0.1" : null;
    return host ? `${[443, 8443, 9443].includes(p.private) ? "https" : "http"}://${host}:${p.public}` : null;
  }
  // 상자에는 다섯 가지만: 상태와 이름, 이미지와 종류, CPU·메모리, 접속 포트, 문제. 버튼은 마우스를 올리거나 초점이 갈 때 보인다
  const TIER_ICON = { web: "globe", app: "box", db: "database" }, OP_ICON = { start: "play", unpause: "play", restart: "restart", stop: "stop", logs: "file-text" };
  const ops = (c) => [...(c.state === "paused" ? ["unpause", "stop"] : UP.includes(c.state) ? ["restart", "stop"] : ["start"]), "logs"];
  const barred = (s, c, op) => op !== "logs" && (fixed(s) || s.busy.has(c.name) || c.restricted && ["start", "restart"].includes(op));
  const opName = (op) => t(op === "logs" ? "box.tab.logs" : `containers.op.${op}`);
  // 끄는 대신 aria-disabled 를 쓴다. 누른 버튼이 꺼지면 키보드 초점을 잃는다
  function setBar(b, s, c, op, label = "") {
    const off = barred(s, c, op), why = off && c.restricted && !fixed(s) && !s.busy.has(c.name) ? ` · ${t("containers.restricted")}` : "";
    b.setAttribute("aria-disabled", String(off));
    b.title = `${label || opName(op)}${why}`;
  }
  function runOp(s, c, op) {
    if (barred(s, c, op)) return;
    if (op === "logs") open(s, "box", c.name, "logs"); else power(s, c, op, true).catch(showError);
  }
  function usage(s, c) {
    if (c.state !== "running") return el("p", {}, s.busy.has(c.name) ? "" : past(c));
    if (c.cpu == null && c.mem == null) return el("p", {}, t(young(c) ? "box.measuring" : "box.no_numbers"));
    return [el("div", {}, el("span", { class: "c-l" }, "CPU "), c.cpu == null ? el("span", { class: "c-l" }, t("box.measuring")) : el("b", { class: "n" }, pct(c.cpu)), c.history.length > 1 ? spark(c.history) : null),
      el("div", {}, el("span", { class: "c-l" }, `${t("box.mem")} `), el("b", { class: "n" }, fmt.bytes(c.mem)), c.limit ? meter(c.mem || 0, c.limit) : el("span", { class: "meter none" }), el("small", { class: "n" }, c.limit ? t("box.limit", { size: fmt.bytes(c.limit) }) : t("box.no_limit")))];
  }
  function fill(b, s, c) {
    const st = status(s, c), extra = !s.busy.has(c.name) && solo(s, c) && stackBad(s, c.stack), full = c.problem?.code === "memory_near" && st[0] === "warn" && c.limit && c.mem ? ` (${pct(c.mem / c.limit * 100)})` : "";
    const [top, badge, use, foot] = b.children, [ports, acts] = foot.children;
    for (const k of ["ok", "bad", "warn", "stop", "off", "busy"]) b.classList.toggle(k, st[0] === k);
    part(top, [c.name, c.image, c.tier], () => [el("span", { class: "c-ic" }, icon(TIER_ICON[c.tier])), el("span", { class: "c-nm" }, el("button", { type: "button", class: "c-open", title: c.name }, c.name), el("small", { title: c.image }, c.image)), el("span", { class: "c-tier" }, t(`box.tier.${c.tier}`))]);
    part(badge, [st, full, extra, c.update === true], () => [el("span", { class: `badge ${st[0]}`, title: st[2] + full }, mark(st), el("span", {}, st[2] + full)), extra ? el("span", { class: "badge warn" }, mark(["warn", "!"]), el("span", {}, t(`problem.${extra}`))) : null, c.update ? el("span", { class: "badge new", title: t("up.new") }, mark(["busy", "⇧"]), el("span", {}, t("up.badge"))) : null]);
    part(use, [c.state, s.busy.has(c.name), c.cpu, c.mem, c.limit, c.history, c.state === "running" ? c.cpu == null && young(c) : past(c)], () => usage(s, c));
    part(ports, [c.ports, c.ports.map((p) => portAddress(s, c, p))], () => c.ports.length ? c.ports.map((p) => {
      const url = portAddress(s, c, p), body = [`:${p.public} `, el("small", {}, t(`box.scope.${p.scope}`), url ? " ↗" : "")];
      return url ? el("a", { class: `port-tag ${p.scope}`, href: url, target: "_blank", rel: "noopener noreferrer", title: t("box.open_port", { url }) }, body) : el("span", { class: `port-tag ${p.scope}` }, body);
    }) : el("small", { class: "muted" }, t("box.no_ports")));
    part(acts, ops(c), () => ops(c).map((op) => el("button", { type: "button", class: "c-act", "data-act": op, "aria-label": `${c.name}: ${opName(op)}` }, icon(OP_ICON[op]))));
    for (const x of acts.children) setBar(x, s, c, x.dataset.act);
  }
  function box(s, c) {
    const b = el("div", { class: "box", role: "group", "aria-label": c.name, "data-key": keyOf(s, c.name) }, el("div", { class: "c-top" }), el("div", { class: "c-st" }), el("div", { class: "c-use" }), el("div", { class: "c-ft" }, el("div", { class: "c-ports" }), el("div", { class: "c-acts" })));
    fill(b, s, c);
    return b;
  }

  // ------------------------------------------------------------ 목록
  const levelOf = (code) => code === "failed" ? "bad" : "warn";
  const stackCodes = (s, name) => { const x = stackOf(s, name); return x ? [x.problem, x.backup].filter(Boolean) : []; };
  const levels = (s, c) => [c.problem?.level, ...(c.stack ? stackCodes(s, c.stack).map(levelOf) : [])];
  function shown(s, c) {
    if (ui.srv && s.id !== ui.srv) return false;
    if (ui.st === "run" && c.state !== "running" || ui.st === "stop" && c.state === "running" || ["bad", "warn"].includes(ui.st) && !levels(s, c).includes(ui.st)) return false;
    const q = ui.q.toLowerCase();
    return !q || [c.name, c.stack || "", c.image].some((x) => x.toLowerCase().includes(q));
  }
  const solo = (s, c) => c.stack === c.name && !!stackOf(s, c.stack) && membersOf(s, c.stack).length === 1;   // 하나짜리 묶음은 상자 하나로 보인다
  const stackBad = (s, name) => { const x = stackOf(s, name); return x && (x.problem || x.backup); };
  // '상태와 알림'의 수와 같다: 컨테이너마다 하나, 묶음의 문제마다 하나
  function counts(of = servers) {
    const n = { "": 0, run: 0, stop: 0, bad: 0, warn: 0 };
    for (const s of of) if (!s.lost && s.data?.containers) {
      for (const c of s.data.containers) { n[""]++; n[c.state === "running" ? "run" : "stop"]++; if (c.problem) n[c.problem.level]++; }
      for (const x of s.data.stacks) for (const k of stackCodes(s, x.name)) n[levelOf(k)]++;
    }
    return n;
  }

  function group(s, name, cs) {
    const x = stackOf(s, name), f = ui.folded.has(keyOf(s, name)), all = membersOf(s, name), up = all.some((c) => UP.includes(c.state)), bad = stackBad(s, name);
    const fold = el("button", { type: "button", class: "fold", "aria-expanded": String(!f), "aria-label": t(f ? "box.unfold" : "box.fold", { name }), "data-fold": keyOf(s, name) }, f ? "▸" : "▾");
    fold.addEventListener("click", () => { if (f) ui.folded.delete(keyOf(s, name)); else ui.folded.add(keyOf(s, name)); store.set("dac_folded", [...ui.folded]); draw(); });
    const title = el("button", { type: "button", class: "grp-n", "data-stack": keyOf(s, name) }, name, " ", el("span", { class: "cnt" }, String(all.length)), bad ? el("span", { class: `badge ${levelOf(bad)}` }, mark(levelOf(bad) === "bad" ? ["bad", "✕"] : ["warn", "!"]), el("span", {}, t(`problem.${bad}`))) : null);
    title.addEventListener("click", () => open(s, "stack", name));
    const op = up ? "stop" : "start";
    const b = fixed(s) || !all.length ? null : button(t(up ? "box.stop_all" : "box.start_all"), () => powerAll(s, name, op));
    if (b && all.some((c) => s.busy.has(c.name))) b.disabled = true;
    const g = el("div", { class: "grp", role: "group", "aria-label": t("box.group", { name }) }, el("div", { class: "grp-h" }, el("span", { class: "grp-t" }, fold, title), b), f || !cs.length ? null : el("div", { class: "cards" }, cs.map((c) => box(s, c))));
    g.style.setProperty("--n", Math.max(1, cs.length));   // 폭은 안에 있는 상자 수만큼 (style.css 의 .grp)
    return g;
  }
  const gauge = (label, text, value, max) => el("span", { class: "gauge" }, `${label} `, el("b", { class: "n" }, text), value == null || !max ? null : meter(value, max));
  const gauges = (node, h) => part(node, [h.cpu, h.mem, h.mem_total, h.disk], () => [gauge("CPU", pct(h.cpu), h.cpu, 100), gauge(t("monitor.mem"), h.mem == null ? "-" : `${fmt.bytes(h.mem)} / ${fmt.bytes(h.mem_total)}`, h.mem, h.mem_total), gauge(t("monitor.disk"), pct(h.disk), h.disk, 100)]);
  const TIER = { web: 0, app: 1, db: 2 };
  // 목록 보기의 정렬. 멈춘 것은 값이 없으므로 아래로 간다
  const order = (cs) => (ui.view === "list" && ui.sort !== "name" ? [...cs].sort((a, b) => (b[ui.sort] ?? -1) - (a[ui.sort] ?? -1) || a.name.localeCompare(b.name)) : cs);
  function section(s) {
    if (!s.data) return s.lost ? el("section", { class: "srv" }, el("div", { class: "srv-h" }, el("h2", {}, s.name), el("span", { class: "lost-t" }, `✕ ${s.why || t("box.lost_first")}`), button(t("box.reconnect"), () => load(s)))) : null;
    if (s.data.state !== "ready") return el("section", { class: "srv" }, el("div", { class: "srv-h" }, el("h2", {}, s.name)), notice(s));
    const flat = ui.view === "list" && ui.sort !== "name", all = s.data.containers, cs = order(all.filter((c) => shown(s, c))), names = new Set(cs.filter((c) => !flat && c.stack && !solo(s, c)).map((c) => c.stack));
    for (const x of s.data.stacks) if (!membersOf(s, x.name).length && (!ui.q || x.name.includes(ui.q.toLowerCase())) && (["", "stop"].includes(ui.st) || stackCodes(s, x.name).map(levelOf).includes(ui.st)) && (!ui.srv || ui.srv === s.id)) names.add(x.name);   // 컨테이너가 없어진 묶음
    if (!cs.length && !names.size && (ui.q || ui.st)) return null;
    const h = s.data.host, run = all.filter((c) => c.state === "running").length, loose = cs.filter((c) => flat || !c.stack || solo(s, c));
    const head = el("div", { class: "srv-h" }, el("h2", {}, icon("server"), s.name), s.data.view && !s.lost ? el("a", { class: "c-msg warn", href: "/nodes" }, `! ${t(`node.view.${s.data.view}`)}`) : null,
      ...(s.lost ? [el("span", { class: "lost-t" }, `✕ ${s.why || ""} ${t("box.lost", { time: fmtTime(s.seen / 1000) })}`), button(t("box.reconnect"), () => load(s))]
        : [gauges(el("div", { class: "gauges", "data-srv": s.id }), h), servers.length > 1 ? el("span", { class: "muted" }, t("box.counts", { run, stop: all.length - run })) : null,
          ...h.warnings.map((w) => el("a", { class: "c-msg warn", href: `${w === "disk_low" ? "/cleanup" : "/servers"}${s.id === "local" ? "" : `?server=${s.id}`}` }, `! ${t(`problem.${w}`)}`))]));
    if (!all.length && !names.size) return el("section", { class: "srv" }, head, el("div", { class: "card" }, el("h2", {}, t("box.empty")), el("p", {}, t("box.empty_body")), fixed(s) ? null : makeLink(s)));
    return el("section", { class: `srv${s.lost ? " lost" : ""}` }, head, el("div", { class: `area${ui.view === "list" ? " list" : ""}` }, svg("svg", { class: "wires", "aria-hidden": "true" }),
      names.size ? el("div", { class: "grps" }, [...names].sort().map((n) => group(s, n, cs.filter((c) => c.stack === n).sort((a, b) => TIER[a.tier] - TIER[b.tier] || a.name.localeCompare(b.name, undefined, { numeric: true }))))) : null,
      loose.length ? el("div", { class: "cards loose" }, loose.map((c) => box(s, c))) : null), s.data.hidden ? el("p", { class: "muted" }, t("box.hidden", { n: s.data.hidden })) : null);
  }
  const ready = (s) => s.data?.state === "ready" && !fixed(s);
  const makeLink = (s = null) => button(`+ ${t("box.make")}`, () => { const can = servers.filter(ready), at = s || can.find((x) => x.id === ui.srv) || can[0]; if (at) open(at, "new", ""); }, "primary");

  // 상자의 구성이 그대로면 바뀐 상자의 속만 바꾼다. 누르려던 상자가 사라지지 않게
  let shape = "", ranks = "";
  function draw(force = true) {
    if (force || !area.matches(":hover") && !area.contains(document.activeElement)) ranks = JSON.stringify(ui.view === "list" && ui.sort !== "name" && servers.map((s) => order(s.data?.containers || []).map((c) => c.name)));   // 누르려는 동안에는 순서를 바꾸지 않는다
    const now = ranks + JSON.stringify(servers.map((s) => [s.lost, s.why, s.data?.view, s.data?.state, s.data?.hidden, s.data?.host?.warnings, [...s.busy.keys()], (s.data?.stacks || []).map((x) => [x.name, x.problem, x.backup]), (s.data?.containers || []).map((c) => [c.name, c.stack, c.tier, c.networks, UP.includes(c.state), shown(s, c)])]));
    if (force || now !== shape) {
      const at = document.activeElement, f = at?.dataset || {}, own = at?.closest?.(".box")?.dataset.key;
      const pick = own ? `[data-key="${CSS.escape(own)}"] ${f.act ? `[data-act="${f.act}"]` : at.tagName === "A" ? "a" : ".c-open"}` : f.fold ? `[data-fold="${CSS.escape(f.fold)}"]` : f.stack ? `[data-stack="${CSS.escape(f.stack)}"]` : null;
      const out = servers.map(section).filter(Boolean);
      area.replaceChildren(...(out.length ? out : [el("p", { class: servers.some((s) => s.data || s.lost) ? "card muted" : "muted" }, t(servers.some((s) => s.data || s.lost) ? "box.no_match" : "common.loading"))]));
      if (pick) (area.querySelector(pick) || own && area.querySelector(`[data-key="${CSS.escape(own)}"] .c-open`))?.focus({ preventScroll: true });
      shape = now;
      wires();
    } else {
      for (const b of area.querySelectorAll(".box")) { const [s, c] = find(b.dataset.key) || []; if (c) fill(b, s, c); }
      for (const g of area.querySelectorAll(".gauges")) { const h = servers.find((x) => x.id === g.dataset.srv)?.data?.host; if (h) gauges(g, h); }
    }
    const n = counts(servers.filter((s) => !ui.srv || s.id === ui.srv));
    for (const b of bar.querySelectorAll("[data-st]")) { const text = `${{ bad: "✕ ", warn: "! " }[b.dataset.st] || ""}${t(`box.st.${b.dataset.st || "all"}`, { n: n[b.dataset.st] })}`; if (b.textContent !== text) b.textContent = text; }
    titleCount(counts().bad);
    who.draw(servers);
    drawBand();
  }

  // ------------------------------------------------------------ 고칠 것: 고장 난 것만. 없으면 띠도 없다
  const FIRST = 3, troubles = new Map();   // 상자 열쇠 → {sig, at, data}
  function broken() {
    const out = [];
    for (const s of servers) if (!s.lost && s.data?.containers) {
      for (const c of s.data.containers) if (c.problem?.level === "bad") out.push({ s, c, name: c.name, code: c.problem.code });
      for (const x of s.data.stacks) for (const k of stackCodes(s, x.name)) if (levelOf(k) === "bad") out.push({ s, x, name: x.name, code: k });
    }
    return out;
  }
  // 마지막 로그와 상태 검사 출력. 고장 난 것만, 보이는 것만, 30초에 한 번 읽는다
  async function readTrouble(s, c, after) {
    const key = keyOf(s, c.name), sig = [c.id, c.state, c.since, c.problem?.code].join(), had = troubles.get(key);
    if (s.noTrouble || had?.sig === sig && Date.now() - had.at < 30000) return;
    troubles.set(key, { sig, at: Date.now(), data: had?.sig === sig ? had.data : null });
    try { troubles.get(key).data = (await getJSON(u(`/api/containers/${c.id}/trouble`, s))).data; after(); } catch (err) { if (err.code === "unknown_action") s.noTrouble = true; }   // 예전 버전의 노드에는 없다
  }
  function clues(s, c) {
    const d = troubles.get(keyOf(s, c.name))?.data, row = (label, text) => el("code", { title: text }, el("small", {}, label), text);
    return !d ? [] : [d.health ? row(t("box.health_out"), d.health) : null, d.line ? row(t("box.last_log"), d.line) : d.health ? null : el("span", { class: "muted" }, t("box.no_log"))].filter(Boolean);
  }
  function drawBand() {
    const list = broken(), see = ui.all ? list : list.slice(0, FIRST), inside = band.contains(document.activeElement);
    for (const key of troubles.keys()) if (!find(key)) troubles.delete(key);
    if (!list.length) {
      if (inside) (bar.querySelector("[data-st].on") || bar).focus();
      band.hidden = true; band.replaceChildren(); band.sig = "";
      return;
    }
    band.hidden = false;
    if (!band.firstChild) band.append(el("h2", { "aria-live": "polite", id: "fix-h" }), el("div", {}), el("div", { class: "fix-more" }));
    band.setAttribute("aria-labelledby", "fix-h");
    const [head, rows, more] = band.children, old = new Map([...rows.children].map((r) => [r.dataset.fix, r]));
    part(head, list.length, () => [mark(["bad", "✕"]), t("box.fix", { n: list.length })]);
    const next = see.map((b) => {
      const id = `${b.c ? "box" : "stack"}:${keyOf(b.s, b.name)}`, row = old.get(id) || el("div", { class: "fix-r", "data-fix": id }, el("div", {}), el("div", { class: "fix-w" }), el("div", { class: "fix-l" }), el("div", { class: "fix-a" }));
      const [who, what, log, acts] = row.children, { s, c } = b;
      part(who, [s.name, servers.length], () => [button(b.name, () => open(s, c ? "box" : "stack", b.name), "link-btn"), servers.length > 1 ? el("small", { class: "muted" }, ` ${s.name}`) : null]);
      const busyNow = s.busy.get(b.name), long = c ? c.state === "exited" ? past(c) : lasting(c.problem) : "";
      part(what, [b.code, c?.exit, busyNow, long], () => busyNow ? el("span", { class: "c-msg busy" }, `◌ ${busyNow}`) : [el("span", { class: "c-msg bad" }, t(`problem.${b.code}`, { code: c?.exit })), long ? el("small", { class: "muted" }, ` · ${long}`) : null]);
      if (c) { readTrouble(s, c, drawBand); part(log, troubles.get(keyOf(s, b.name))?.data || null, () => clues(s, c)); } else part(log, b.code, () => el("span", { class: "muted" }, t(`problem.${b.code}.body`)));
      const op = c && ops(c)[0];
      part(acts, [b.code, op, !!c], () => c ? [button(t("box.tab.logs"), () => open(s, "box", b.name, "logs"), ""), button(opName(op), () => { const now = find(keyOf(s, b.name)); if (now && !barred(s, now[1], op)) return power(s, now[1], op); }, "primary")] : [button(t("box.tab.edit"), () => open(s, "stack", b.name, "edit"), "primary")]);
      if (c) setBar(acts.lastChild, s, c, op);
      return row;
    });
    if (next.length !== rows.children.length || next.some((r, i) => r !== rows.children[i])) {
      const at = document.activeElement;
      rows.replaceChildren(...next);
      if (inside) (at.isConnected ? at : next[0].querySelector(".fix-a .primary")).focus({ preventScroll: true });
    }
    part(more, [list.length > FIRST, ui.all, list.length], () => list.length > FIRST ? button(ui.all ? t("box.fix_less") : t("box.fix_more", { n: list.length - FIRST }), () => { ui.all = !ui.all; drawBand(); more.querySelector("button")?.focus(); }, "") : null);
  }

  // ------------------------------------------------------------ 연결선: 같은 네트워크라 연결할 수 있는 것
  function wires() {
    const sel = ui.sel?.kind === "box" ? `${ui.sel.srv}/${ui.sel.name}` : null, f = find(ui.hover || sel)?.[1];
    for (const b of area.querySelectorAll(".box")) {
      const c = find(b.dataset.key)?.[1];
      b.classList.toggle("near", !!f && !!c && joined(f, c) && b.dataset.key.split("/")[0] === (ui.hover || sel).split("/")[0]);
      b.classList.toggle("sel", b.dataset.key === sel);
      b.querySelector(".c-open").setAttribute("aria-pressed", String(b.dataset.key === sel));
    }
    // 네트워크마다 줄 하나: 상자 아래로 내려 가로줄에 모으고, 줄이 여럿이면 왼쪽에서 잇는다. 목록 보기에서는 그리지 않는다
    for (const a of area.querySelectorAll(".area")) {
      const root = a.querySelector(".wires"), o = a.getBoundingClientRect(), boxes = [...a.querySelectorAll(".box")].map((e) => ({ c: find(e.dataset.key)?.[1], e })).filter((x) => x.c);
      if (ui.view === "list" || !ui.lines && !boxes.some((x) => x.c === f)) { root.replaceChildren(); continue; }
      for (const x of boxes) { const r = x.e.getBoundingClientRect(); Object.assign(x, { l: r.left - o.left, b: r.bottom - o.top, x: (r.left + r.right) / 2 - o.left }); }
      const lanes = new Map(), out = [];
      for (const n of [...new Set(boxes.flatMap((x) => x.c.networks))].filter((k) => !NO_LINK.includes(k)).sort()) {
        const on = boxes.filter((x) => x.c.networks.includes(n)), hot = !!f && on.some((x) => x.c === f);
        if (on.length < 2 || !hot && !ui.lines) continue;
        const rows = on.reduce((m, x) => m.set(Math.round(x.b), [...(m.get(Math.round(x.b)) || []), x]), new Map());
        const lane = Math.max(...[...rows.keys()].map((y) => lanes.get(y) || 0)), at = 4 + (lane % 3) * 4, shift = (lane % 5) * 9;   // 같은 줄을 지나는 네트워크는 비켜 간다
        for (const y of rows.keys()) lanes.set(y, lane + 1);
        const ys = [...rows.keys()].sort((p, q) => p - q), left = Math.min(...on.map((x) => x.l)) - 4 - (lane % 3) * 4;
        let d = ys.length > 1 ? `M${left} ${ys[0] + at}V${ys.at(-1) + at}` : "";
        for (const y of ys) {
          const xs = rows.get(y).map((x) => x.x + shift);
          d += `M${ys.length > 1 ? left : Math.min(...xs)} ${y + at}H${Math.max(...xs)}${xs.map((x) => `M${x} ${y}v${at}`).join("")}`;
        }
        out.push([hot, d, n, Math.min(...rows.get(ys[0]).map((x) => x.x)) + shift + 8, ys[0] + at]);
      }
      const cls = (hot) => (hot ? "hot" : "");
      root.replaceChildren(...out.sort((x, y) => x[0] - y[0]).flatMap(([hot, d, n, x, y]) => [svg("path", { d, class: cls(hot) }), svg("text", { x, y: y + 4, class: cls(hot) }, n)]));
    }
  }

  // ------------------------------------------------------------ 시작·중지·재시작
  const DOING = { upgrade: "up.doing", start: "box.doing.start", unpause: "box.doing.start", stop: "box.doing.stop", restart: "box.doing.restart", apply: "box.doing.apply", remove: "box.doing.remove" };
  async function busy(s, names, op, fn) {
    names.forEach((n) => s.busy.set(n, t(DOING[op])));
    refresh();
    try { return await fn(); } finally { names.forEach((n) => s.busy.delete(n)); await load(s, true); }
  }
  // ask: 상자의 작은 버튼으로 눌렀다. 잘못 누르기 쉬우므로 중지는 묻는다
  async function power(s, c, op, ask = false) {
    if (op === "stop" && (ask || c.restricted) && !await confirmSimple(t("box.stop_one_title", { name: c.name }), t(c.restricted ? "containers.effect.no_return" : "box.stop_one_body"), t("containers.op.stop"), true)) return;
    await busy(s, [c.name], op, () => direct(s, c, op)).then(() => toast(t(`box.did.${op}`, { name: c.name })), (err) => toast(`${c.name}: ${t("common.failed")}`, "fail", err.message));
  }
  // DAC 로 만든 묶음은 실행기가 순서대로 하고 끝날 때까지 지켜본다
  async function stackJob(s, name, op, body = {}) {
    const j = await busy(s, membersOf(s, name).map((c) => c.name), op, async () => track(s, el("div"), await send(u(`/api/stacks/${op}`, s), "POST", { name, ...body }), name)).catch((err) => { toast(`${name}: ${t("common.failed")}`, "fail", err.message); return null; });
    if (j?.state === "success") toast(t(op === "upgrade" ? `up.did.${j.result.applied}` : `box.did.${op}`, { name }));
    else if (j) await form({ title: `${name}: ${t("common.failed")}`, intro: el("div", {}, el("p", {}, t(`job.error.${j.code}`)), j.detail ? el("pre", { class: "job-log" }, j.detail) : null), fields: [], submit: t("common.close"), noCancel: true, wide: true });
    return j?.state === "success";
  }
  async function powerAll(s, name, op) {
    const cs = membersOf(s, name).filter((c) => op === "stop" ? UP.includes(c.state) : c.state !== "running" && !c.restricted);
    if (op === "stop" && !await confirmSimple(t("box.stop_title", { name }), t("box.stop_body", { n: cs.length }), t("box.stop_all"), true)) return;
    if (stackOf(s, name)) { await stackJob(s, name, op); return; }
    const failed = [];
    await busy(s, cs.map((c) => c.name), op, () => pool(cs, (c) => direct(s, c, op).catch((err) => failed.push(`${c.name}: ${err.message}`))));
    if (failed.length) toast(`${name}: ${t("common.failed")}`, "fail", failed.join("\n")); else toast(t(`box.did.${op}`, { name }));
  }
  // 업데이트: 같은 태그의 새 이미지로. 묶음 전체가 잠시 멈추므로 먼저 알린다
  async function upgrade(s, name) {
    if (await confirmSimple(t("up.title", { name }), t("up.body", { n: membersOf(s, name).length }), t("up.go"))) await stackJob(s, name, "upgrade");
  }
  // 상세에 보일 것: 새 버전이 있으면 눈에 띄게, 아니면 한 줄로. 예전 버전의 노드는 알려 주지 않는다
  function updateInfo(s, x, name, cs) {
    if (!s.data.updates || s.lost) return [null, null];
    const names = cs.filter((c) => c.update).map((c) => c.name), off = fixed(s) || cs.some((c) => s.busy.has(c.name)) || x?.state === "failed", go = (cls) => x ? act(t("up.go"), () => upgrade(s, name), cls, off) : null;
    if (names.length) return [el("div", { class: "prob new" }, el("b", {}, `⇧ ${t("up.new")}`), el("p", {}, x ? t(cs.length > 1 ? "up.which" : "up.new_body", { names: names.join(", ") }) : t("up.outside")), go("primary")), null];
    return [null, [t(cs.some((c) => c.update === false) ? "up.latest" : s.data.updates.enabled ? "up.unknown" : "up.off"), " ", go("")]];
  }
  async function removeStack(s, x) {
    const v = await confirmTyped({ title: t("services.remove_title", { name: x.name }), message: t("box.remove_stack", { n: membersOf(s, x.name).length }), expect: x.name,
      extra: x.has_data ? [{ name: "with_data", label: t("services.remove_data"), type: "checkbox", help: t("services.remove_data_help") }] : [] });
    if (v && await stackJob(s, x.name, "remove", { confirm: v.confirm, with_data: !!v.with_data || !x.has_data })) close();
  }
  async function removeBox(s, c) {
    const v = await confirmTyped({ title: t("containers.op.remove"), message: t("containers.effect.remove"), expect: c.name });
    if (!v) return;
    close();
    await busy(s, [c.name], "remove", () => direct(s, c, "remove", v)).then(() => toast(t("box.did.remove", { name: c.name })), (err) => toast(`${c.name}: ${t("common.failed")}`, "fail", err.message));
  }

  // ------------------------------------------------------------ 편집. 쓰던 내용은 다른 탭을 보고 와도 남는다
  let edit = null;   // {key: 서버/묶음, ed, node}
  // 다른 것을 열거나 닫기 전에, 적용하지 않은 내용이 있으면 묻고 나서 then 을 부른다. 물었으면 true
  function asks(key, then) {
    if (!edit?.ed?.dirty() || edit.key === key || edit.ed.working) { if (edit && edit.key !== key) edit = null; return false; }
    confirmSimple(t("ed.leave"), t("ed.leave_body"), t("ed.leave_ok"), true).then((ok) => { if (ok) { edit = null; then(); } });
    return true;
  }
  function editTab(s, name, svc, body) {
    const key = keyOf(s, name), at = `/api/stacks/${encodeURIComponent(name)}`, source = async () => (await getJSON(u(`${at}/source`, s))).data;
    if (fixed(s) && edit?.key !== key) {   // 보기만
      const pre = el("pre", { class: "yaml-ro", tabindex: "0" }, t("common.loading"));
      body.replaceChildren(el("p", { class: "muted" }, t(s.lost ? "box.lost_first" : `node.view.${s.data.view}`)), pre);
      source().then((d) => { pre.textContent = d.text; }, (err) => { pre.textContent = err.message; });
      if (!s.lost) { const h = historyBox({ load: async () => (await getJSON(u(`${at}/history`, s))).data }); body.append(h.node); h.load(); }
      return;
    }
    if (edit?.key === key) { edit.ed?.pick(svc); body.replaceChildren(edit.node); return; }
    const mine = edit = { key, ed: null, node: el("div", { class: "ed-box" }, el("p", { class: "muted" }, t("common.loading"))) };
    body.replaceChildren(mine.node);
    source().then((data) => {
      mine.ed = editor(data, { svc, reload: source, ...picks(s),
        reveal: async (service, k) => (await send(u(`${at}/reveal`, s), "POST", { service, key: k })).data.value,
        history: async () => (await getJSON(u(`${at}/history`, s))).data,
        version: async (id) => (await getJSON(u(`${at}/versions/${id}`, s))).data,
        apply: async (b, redo, out) => {
          const j = await busy(s, membersOf(s, name).filter((c) => !redo || redo.includes(c.service)).map((c) => c.name), "apply", async () => track(s, out, await send(u("/api/compose", s), "POST", b), name));
          if (j.state === "success") toast(`${name}: ${t(`ed.did.${j.result.applied}`)}`);
          return j;
        } });
      mine.node.replaceChildren(mine.ed.node);
    }).catch((err) => { if (edit === mine) edit = null; mine.node.replaceChildren(el("p", { class: "error" }, err.message)); });
  }
  // ------------------------------------------------------------ 만들기: 빈 편집기를 바로 연다
  // 편집기의 '서비스 추가'가 쓰는 것: 이 서버에 있는 이미지 이름, 이미지의 포트와 볼륨 (없으면 내려받는다)
  const picks = (s) => ({
    images: async () => (await getJSON(u("/api/images", s))).data.flatMap((i) => i.tags),
    hints: async (image, at) => {
      const ask = async () => (await getJSON(u(`/api/images/hints?image=${encodeURIComponent(image)}`, s))).data, h = await ask();
      if (h.found) return h;
      const j = await track(s, at, await send(u("/api/images/pull", s), "POST", { image }), image);
      return j.state === "success" ? ask() : null;
    } });
  async function newTab(s, body) {
    const kept = edit?.key === "new" ? edit.ed?.draft() : null;   // 서버를 바꿔 고르거나 만들기를 다시 눌러도 쓰던 것을 남긴다
    const can = servers.filter(ready), srv = el("select", { id: "new-server" }, can.map((x) => el("option", { value: x.id }, x.name))), at = el("div", { class: "ed-box" }, el("p", { class: "muted" }, t("common.loading")));
    srv.value = s.id;
    srv.addEventListener("change", () => { if (edit?.ed?.working) srv.value = s.id; else open(can.find((x) => x.id === srv.value), "new", ""); });
    body.replaceChildren(can.length > 1 ? el("div", { class: "f ed-name" }, el("label", { for: "new-server" }, t("new.server")), srv) : "", at);
    const mine = edit = { key: "new", ed: kept ? { draft: () => kept, dirty: () => !!kept.text } : null };   // 읽는 동안에도 쓰던 것을 잃지 않게
    try {
      const o = (await getJSON(u("/api/compose/options", s))).data;
      if (edit !== mine || !at.isConnected) return;
      mine.ed = editor({ name: "", text: "", exposure: "local", auto: "local", lan_ip: o.lan_ip, ports: o.ports, versions: [] }, { ...picks(s), create: { names: o.names, kept: o.kept, draft: kept },
        apply: async (b, _redo, out) => {
          const j = await track(s, out, await send(u("/api/compose", s), "POST", { ...b, files: undefined }), b.name);
          if (j.state !== "success") return j;
          if (edit === mine) edit = null;
          await load(s, true);
          toast(t("ed.did.created", { name: b.name }));
          if (ui.sel?.kind === "new") { const c = membersOf(s, b.name); open(s, c.length === 1 ? "box" : "stack", c.length === 1 ? c[0].name : b.name, b.files ? "files" : "sum"); }   // 볼륨으로 바꾼 폴더가 있으면 바로 파일을 올릴 수 있게
          return j;
        } });
      at.replaceChildren(mine.ed.node);
      mine.ed.focus();
    } catch (err) { at.replaceChildren(el("p", { class: "error" }, err.message)); }
  }
  function yamlTab(s, c, body) {   // DAC 묶음이 아닌 것: 보기만
    const pre = el("pre", { class: "yaml-ro", tabindex: "0" }, t("common.loading"));
    body.replaceChildren(el("p", { class: "muted" }, t(c.managed ? "ed.readonly_single" : "ed.readonly")), pre);
    getJSON(u(`/api/containers/${c.id}/yaml`, s)).then((r) => { pre.textContent = r.data.text; }, (err) => { pre.textContent = err.message; });
  }
  // 끝난 뒤의 안내(원래 것 지우는 방법)는 다른 것을 열 때까지 남긴다
  function bringIn(s, source, from, body) {
    const at = el("div", {});
    body.replaceChildren(at);
    importBox(at, { server: s.id, source, from,
      run: async (go) => { const mine = s.data.containers.filter((c) => source.project ? c.stack === source.project : c.id === source.container).map((c) => c.name); return busy(s, mine, "import", async () => track(s, el("div"), await go(), from)); },
      open: async (name) => { await load(s, true); const c = membersOf(s, name); open(s, c.length === 1 ? "box" : "stack", c.length === 1 ? c[0].name : name); } });
  }
  window.addEventListener("beforeunload", (e) => { if (edit?.ed?.dirty()) e.preventDefault(); });

  // ------------------------------------------------------------ 상세 패널
  let logs = null, drawn = "", charted = 0, period = "hour";
  const stopLogs = () => { logs?.close(); logs = null; };
  function open(s, kind, name, tab = "sum") {
    const stack = kind === "stack" ? name : find(keyOf(s, name))?.[1].stack;
    if (asks(kind === "new" ? "new" : stack ? keyOf(s, stack) : "", () => open(s, kind, name, tab))) return;
    ui.sel = { srv: s.id, kind, name, tab };
    history.replaceState(null, "", `#${kind === "box" ? "" : `${kind}:`}${s.id}/${name}`);
    drawn = "";
    drawPanel();
    wires();
    panel.querySelector("h2")?.focus({ preventScroll: true });
  }
  function close() {
    if (asks("", close)) return;
    const was = ui.sel;
    stopLogs();
    ui.sel = null;
    history.replaceState(null, "", location.pathname);
    panel.hidden = true;
    layout.classList.remove("open", "wide");
    wires();
    if (was?.kind === "new") bar.querySelector(".primary").focus();
    else if (was) area.querySelector(`[data-${was.kind === "box" ? "key" : "stack"}="${CSS.escape(`${was.srv}/${was.name}`)}"]${was.kind === "box" ? " .c-open" : ""}`)?.focus();
  }
  function head(title, st, note, actions) {
    const h = el("h2", { tabindex: "-1" }, title), x = el("button", { type: "button", class: "x", "aria-label": t("common.close") }, "✕");
    x.addEventListener("click", close);
    return [el("div", { class: "p-h" }, el("div", {}, h, el("span", { class: "p-st" }, st ? [mark(st), " ", st[2], " · "] : null, note)), x), el("div", { class: "p-act" }, actions.filter(Boolean))];
  }
  const act = (label, fn, cls = "", off = false, why = "") => { const b = button(label, fn, cls); if (off) b.disabled = true; if (why) b.title = why; return b; };
  const webAddress = (s, c) => c.ports.map((p) => portAddress(s, c, p)).find(Boolean) || null;
  const openLink = (href) => href ? el("a", { class: "btn", href, target: "_blank", rel: "noopener noreferrer" }, `${t("services.open")} ↗`) : null;

  function drawPanel() {
    const sel = ui.sel, s = sel && servers.find((x) => x.id === sel.srv);
    if (!s?.data?.containers) return;
    if (sel.kind === "new") {
      if (drawn === "new") return;
      drawn = "new"; stopLogs(); panel.hidden = false; layout.classList.add("open", "wide");
      const body = el("div", { class: "p-body" });
      panel.replaceChildren(...head(t("box.make"), null, s.name, []), body);
      newTab(s, body);
      return;
    }
    let c = sel.kind === "box" ? s.data.containers.find((x) => x.name === sel.name) : null;
    if (c) sel.of = c.stack && c.service ? [c.stack, c.service] : null;
    else if (sel.of && (c = s.data.containers.find((x) => x.stack === sel.of[0] && x.service === sel.of[1]))) {   // 설정을 바꿔 새로 만들면 이름이 달라질 수 있다. 같은 서비스를 따라간다
      sel.name = c.name;
      history.replaceState(null, "", `#${s.id}/${c.name}`);
    }
    const x = sel.kind === "stack" ? stackOf(s, sel.name) : null, ms = sel.kind === "stack" ? membersOf(s, sel.name) : [];
    if (!c && !x && !ms.length) { if (s.busy.size || edit?.ed?.working || edit?.ed?.dirty()) return; toast(t("box.gone", { name: sel.name })); close(); return; }
    const sig = JSON.stringify(c ? [status(s, c), c.id, c.state, c.ports, c.networks, c.limit, c.problem, c.update, s.data.updates?.enabled, sel.tab, s.data.view] : [x, ms.map((m) => [m.name, status(s, m), m.update]), s.data.updates?.enabled, sel.tab, s.data.view]);
    if (sig === drawn) { if (c && sel.tab === "sum") live(s, c); return; }
    const keep = panel.contains(document.activeElement) ? document.activeElement.dataset.tab || (document.activeElement.tagName === "BUTTON" ? document.activeElement.textContent : null) : null;
    const same = JSON.parse(drawn || "[]"), old = panel.querySelector(".p-body");
    const stay = old?.dataset.of === `${sel.kind}/${sel.name}/${sel.tab}` && (["edit", "files", "backup", "import"].includes(sel.tab) || sel.tab === "logs" && logs && same[1] === c?.id && same[2] === c?.state) ? old : null;
    drawn = sig;
    panel.hidden = false;
    layout.classList.add("open");
    layout.classList.toggle("wide", sel.tab === "edit");
    const body = stay || el("div", { class: "p-body", role: "tabpanel", "data-of": `${sel.kind}/${sel.name}/${sel.tab}` });
    if (!stay) stopLogs();
    const top = c ? drawBox(s, c, body, !stay) : drawStack(s, sel.name, x, ms, body, !stay);
    if (stay) { for (const n of [...panel.children]) if (n !== stay) n.remove(); stay.before(...top); }   // 글을 쓰는 자리를 옮기지 않는다
    else panel.replaceChildren(...top, body);
    if (c && sel.tab === "sum") live(s, c);
    if (keep && !panel.contains(document.activeElement)) [...panel.querySelectorAll("button")].find((b) => b.dataset.tab === keep || b.textContent === keep)?.focus({ preventScroll: true });
  }

  function tabs(list) {
    return el("div", { class: "tabs", role: "tablist" }, list.map((k) => {
      const b = el("button", { type: "button", role: "tab", "data-tab": k, "aria-selected": String(ui.sel.tab === k), tabindex: ui.sel.tab === k ? "0" : "-1" }, t(`box.tab.${k}`));
      b.addEventListener("click", () => { if (ui.sel.tab !== k) { ui.sel.tab = k; drawPanel(); panel.querySelector(`[data-tab="${k}"]`).focus(); } });
      return b;
    }));
  }
  function drawBox(s, c, body, fresh) {
    const off = fixed(s) || s.busy.has(c.name), run = c.state === "running", up = UP.includes(c.state), x = c.stack && stackOf(s, c.stack), mine = x || c.managed;
    const why = c.restricted ? t("containers.restricted") : "";
    const where = [s.name, mine ? null : el("span", { title: t("box.outside_help") }, ` · ${t("box.outside")}`), c.stack && !solo(s, c) ? [" · ", button(c.stack, () => open(s, "stack", c.stack), "link-btn")] : null];
    const top = [...head(c.name, status(s, c), where.flat(), [
      c.state === "paused" ? act(`▶ ${t("containers.op.unpause")}`, () => power(s, c, "unpause"), "primary", off) : !up ? act(`▶ ${t("containers.op.start")}`, () => power(s, c, "start"), "primary", off || c.restricted, why) : null,
      up ? act(`↻ ${t("containers.op.restart")}`, () => power(s, c, "restart"), "", off || c.restricted, why) : null,
      up ? act(`■ ${t("containers.op.stop")}`, () => power(s, c, "stop"), "", off) : null,
      run && !s.lost ? openLink(webAddress(s, c)) : null,
      x ? (solo(s, c) ? act(t("common.delete"), () => removeStack(s, x), "danger", off) : null) : act(t("common.delete"), () => removeBox(s, c), "danger", off || up || !mine, !mine ? t("box.no_delete") : up ? t("box.stop_first") : "")]),
    tabs(["sum", "logs", "edit", ...(x || fixed(s) ? [] : ["import"]), ...(x && !s.lost ? ["files"] : []), ...(x && !fixed(s) ? ["backup"] : [])])];
    if (fresh) ({ sum: summary, logs: logTab, edit: x ? () => editTab(s, c.stack, c.service, body) : yamlTab, import: () => bringIn(s, c.stack ? { project: c.stack } : { container: c.id }, c.stack || c.name, body), files: () => filesTab(s, c.stack, body, c.service), backup: () => backupTab(s, c.stack, body) })[ui.sel.tab](s, c, body);
    return top;
  }

  const finding = (f) => el("li", { class: "finding" }, chip(t(`security.level.${f.level}`), { high: "danger", medium: "warn" }[f.level] || "muted-chip"), " ", el("b", {}, t(`security.${f.code}.title`)), f.detail.length ? el("span", { class: "muted" }, ` (${f.detail.join(", ")})`) : null, el("p", {}, t(`security.${f.code}.fix`)));
  function summary(s, c, body) {
    const kv = (k, v) => v == null || v === "" || Array.isArray(v) && !v.length ? [] : [el("dt", {}, k), el("dd", {}, v)];
    const br = (list) => list.flatMap((v, i) => i ? [el("br"), v] : [v]), near = s.data.containers.filter((o) => joined(c, o)), p = c.problem;
    const x = c.stack ? stackOf(s, c.stack) : null, [newer, line] = updateInfo(s, x, c.stack, x ? membersOf(s, c.stack) : [c]);
    const more = el("div", {}), nums = el("div", { class: "p-nums" }), clue = el("div", { class: "fix-l" });
    if (p?.level === "bad" && !s.lost) { const show = () => part(clue, troubles.get(keyOf(s, c.name))?.data || null, () => clues(s, c)); show(); readTrouble(s, c, () => { show(); drawBand(); }); }
    body.replaceChildren(...[...(solo(s, c) ? stackProblems(s, c.stack, stackOf(s, c.stack), fixed(s)) : []), p ? el("div", { class: `prob ${p.level}` }, el("b", {}, t(`problem.${p.code}`, { code: c.exit })), el("p", {}, t(`problem.${p.code}.body`)), clue, p.level === "bad" ? el("div", { class: "toolbar" }, button(t("box.see_logs"), () => { ui.sel.tab = "logs"; drawPanel(); }, "")) : null) : null, newer,
      c.state === "running" ? nums : null,
      el("dl", { class: "kv" }, kv(t("containers.d.image"), el("code", {}, c.image)), line ? kv(t("up.row"), line) : [],
        kv(t("containers.d.ports"), c.ports.length ? br(c.ports.map((o) => el("span", {}, `${o.public} → ${o.private}${o.proto === "udp" ? "/udp" : ""} `, el("small", { class: "muted" }, t(`box.scope_long.${o.scope}`))))) : t("box.no_ports")),
        kv(t("box.volumes"), c.volumes.length ? br(c.volumes) : t("box.none")), kv(t("containers.d.networks"), c.networks.join(", ")), kv(t(UP.includes(c.state) ? "box.up_for" : "box.down_for"), ago(c.since))),
      el("h3", {}, t("box.near")), el("div", { class: "near-l" }, near.length ? near.map((o) => { const b = button("", () => open(s, "box", o.name), ""); b.replaceChildren(mark(status(s, o)), ` ${o.name}`); return b; }) : el("span", { class: "muted" }, t("box.none"))),
      near.length ? el("p", { class: "muted small" }, t("box.near_help")) : null, more].filter(Boolean));
    charted = 0;
    if (s.lost) return;
    getJSON(u(`/api/containers/${c.id}`, s)).then((r) => {
      const d = r.data, main = d.findings.filter((f) => f.level !== "low"), low = d.findings.filter((f) => f.level === "low");
      more.replaceChildren(...[main.length ? el("div", {}, el("h3", {}, t("box.risks")), el("ul", { class: "findings" }, main.map(finding))) : null,
        el("details", {}, el("summary", {}, t("box.more")), el("dl", { class: "kv" }, kv(t("containers.d.restart"), t(`containers.restart.${d.restart}`)), kv(t("containers.d.memory"), d.memory ? fmt.bytes(d.memory) : t("containers.unlimited")), kv(t("containers.d.cpus"), d.cpus || t("containers.unlimited")),
          kv(t("containers.d.mounts"), br(d.mounts.map((m) => `${m.source} → ${m.target}${m.writable ? "" : ` (${t("containers.readonly")})`}`))), kv(t("containers.d.env"), br(d.env)), kv(t("containers.d.exit_code"), d.exit_code), kv(t("containers.d.error"), d.error))),
        low.length ? el("details", {}, el("summary", {}, t("security.low_n", { n: low.length })), el("ul", { class: "findings" }, low.map(finding))) : null].filter(Boolean));
    }, () => {});
  }
  // 그래프는 30초마다 다시 읽는다. 보고 있는 값을 지우지 않게 마우스가 올라가 있으면 둔다
  async function live(s, c, picked = false) {   // picked: 기간을 직접 골랐다. 마우스가 위에 있어도 바꾼다
    const nums = panel.querySelector(".p-nums");
    if (!nums || !picked && (Date.now() - charted < 30000 || nums.matches(":hover") || nums.contains(document.activeElement) && charted)) return;
    charted = Date.now();
    const want = period, seg = el("div", { class: "seg", role: "group", "aria-label": t("monitor.period") }, ["hour", "day", "week", "quarter"].map((p) => {
      const b = el("button", { type: "button", class: `seg-item${p === period ? " on" : ""}`, "aria-pressed": String(p === period), "data-p": p }, t(`monitor.period.${p}`));
      b.addEventListener("click", () => { period = p; live(s, c, true); });
      return b;
    }));
    if (nums.querySelector(".seg")) { const had = nums.querySelector(".seg").contains(document.activeElement); nums.querySelector(".seg").replaceWith(seg); if (had) seg.querySelector(".on").focus(); } else nums.replaceChildren(seg);   // 그래프는 새 값이 올 때까지 둔다
    let show;
    try {
      const d = (await getJSON(u(`/api/monitor/points?name=${encodeURIComponent(c.name)}&period=${want}`, s))).data;
      show = !d.points.length && young(c) ? [el("p", { class: "muted" }, t("box.measuring"))] : [chart(d, "CPU", 1, "pct", panel.clientWidth - 70), chart(d, t("monitor.mem"), 2, "bytes", panel.clientWidth - 70, d.limit)];
    } catch (err) { show = [el("p", { class: "muted" }, err.message)]; }
    if (seg.isConnected) nums.replaceChildren(seg, ...show);   // 그사이 다른 기간을 골랐으면 버린다
  }

  function logTab(s, c, body, name = null) {   // c 가 없으면 묶음 전체
    logs = logBox(body, { path: c ? `/api/logs/container/${c.id}` : `/api/logs/name/${name}`, old: c ? `/api/containers/${c.id}/logs` : null, server: s.id, prefix: name ? `${name}-` : "" });
    if (s.lost) logs.offline(); else logs.start();
  }

  // 서버를 옮겨 다녀도 보던 폴더에서 이어 본다
  const filesTab = (s, name, body, service) => { const at = el("div", { class: "files" }); body.replaceChildren(at); filesBox(at, name, s.id, { service, view: fixed(s), track: (r) => track(s, el("div"), r, name) }); };
  const backupTab = (s, name, body) => { const at = el("div", {}); body.replaceChildren(at); backupBox(at, name, s.id); };
  function stackProblems(s, name, x, off) {
    const fix = { missing: "start", address_changed: "restart" };
    return [x?.problem, x?.backup].filter(Boolean).map((k) => el("div", { class: `prob ${k === "failed" ? "bad" : "warn"}` }, el("b", {}, t(`problem.${k}`)), el("p", {}, t(`problem.${k}.body`)),
      fix[k] ? act(t(`containers.op.${fix[k]}`), () => stackJob(s, name, fix[k]), "primary", off) : k.startsWith("backup_") ? button(t("box.tab.backup"), () => { ui.sel.tab = "backup"; drawPanel(); }, "") : null));
  }
  function drawStack(s, name, x, ms, body, fresh) {
    const off = fixed(s) || ms.some((c) => s.busy.has(c.name)), up = ms.some((c) => UP.includes(c.state)), code = x?.problem;
    const top = [...head(name, null, `${s.name} · ${t("box.n_containers", { n: ms.length })}${x ? "" : ` · ${t("box.outside")}`}`, [
      ms.length && !up && !code ? act(`▶ ${t("box.start_all")}`, () => powerAll(s, name, "start"), "primary", off) : null,
      up && x ? act(`↻ ${t("containers.op.restart")}`, () => stackJob(s, name, "restart"), "", off) : null,
      up ? act(`■ ${t("box.stop_all")}`, () => powerAll(s, name, "stop"), "", off) : null,
      up && x?.web && x.address && (s.id === "local" || !x.address.includes("//127.0.0.1")) ? openLink(x.address) : null,
      x && x.state !== "creating" ? act(t("common.delete"), () => removeStack(s, x), "danger", off) : null]), ...(x && x.state !== "creating" ? [tabs(["sum", ...(ms.length ? ["logs"] : []), "edit", ...(s.lost ? [] : ["files"]), ...(fixed(s) ? [] : ["backup"])])] : !x && ms.length ? [tabs(["sum", "logs", ...(fixed(s) ? [] : ["import"])])] : [])];
    if (!fresh) return top;
    if (ui.sel.tab === "logs" && ms.length) { logTab(s, null, body, name); return top; }
    if (ui.sel.tab === "edit" && x) { editTab(s, name, null, body); return top; }
    if (ui.sel.tab === "import" && !x) { bringIn(s, { project: name }, name, body); return top; }
    if (ui.sel.tab === "files" && x) { filesTab(s, name, body, null); return top; }
    if (ui.sel.tab === "backup" && x) { backupTab(s, name, body); return top; }
    const [newer, line] = updateInfo(s, x, name, ms);
    body.replaceChildren(...[...stackProblems(s, name, x, off), newer,
      el("h3", {}, t("nav.containers")), el("div", { class: "near-l" }, ms.map((c) => { const b = button("", () => open(s, "box", c.name), ""), st = status(s, c); b.replaceChildren(mark(st), ` ${c.name}`, st[0] === "ok" ? "" : el("small", { class: "muted" }, ` ${st[2]}`)); return b; })),
      x ? el("dl", { class: "kv spaced-top" }, x.address ? [el("dt", {}, t("box.address")), el("dd", {}, x.address, " ", el("small", { class: "muted" }, t(`box.scope_long.${x.exposure}`)))] : null, line && ms.length ? [el("dt", {}, t("up.row")), el("dd", {}, line)] : null) : null,
      x?.login && x.state !== "failed" && !fixed(s) ? el("div", {}, el("h3", {}, t("services.login")), secretBox(name, s.id)) : null
      ].filter(Boolean));
    return top;
  }

  // ------------------------------------------------------------ 도커가 준비되지 않았을 때: 이유와 할 일
  function notice(s) {
    const key = s.data.state, kind = { docker_missing: "install", docker_stopped: "start" }[key], out = el("div", {});
    if (s.job) return s.job;
    const watch = async (job) => {
      s.job = out;
      try { const j = await track(s, out, { data: job }); if (j.state !== "success") out.append(button(t("services.retry"), () => { s.job = null; draw(); return load(s); }, "primary")); else { await new Promise((r) => setTimeout(r, 1200)); s.job = null; } } catch (err) { s.job = null; showError(err); }
      load(s);
    };
    const engine = kind ? getJSON(u("/api/engine", s)).then((r) => { if (r.data.job) watch(r.data.job); return r.data; }) : null;
    engine?.catch(() => {});
    out.append(el("section", { class: "card" }, el("h2", {}, t(`services.${key}.title`)), el("p", {}, t(`services.${key}.body`)), s.data.error ? el("pre", {}, s.data.error) : null, el("div", { class: "toolbar" },
      kind ? button(t(`services.${key}.button`), async (b) => {
        b.disabled = true;
        try {
          const e = await engine;
          let body = {};
          if (kind === "install") {
            if (!e.supported) { out.replaceChildren(el("section", { class: "card" }, el("h2", {}, t("services.unsupported.title")), el("p", {}, t("services.unsupported.body")))); return; }
            if (e.conflicts.length && !await confirmSimple(t("engine.conflicts_title"), t("engine.conflicts_body", { names: e.conflicts.join(", ") }), t("engine.conflicts_ok"), true)) return;
            body = { version: null, remove_conflicts: e.conflicts };
          }
          await watch((await send(u(`/api/engine/${kind}`, s), "POST", body)).data);
        } finally { b.disabled = false; }
      }, "primary") : null, button(t("services.retry"), () => load(s), kind ? "" : "primary"))));
    return out;
  }

  // ------------------------------------------------------------ 읽기
  function refresh(force = false) { draw(force); drawPanel(); }
  // fresh: 작업이 끝난 뒤. 이미 읽고 있던 것은 작업 도중의 모습일 수 있어 한 번 더 읽는다
  async function load(s, fresh = false) {
    if (s.loading) { await s.loading; if (!fresh) return; }
    if (s.loading) return s.loading;
    s.loading = (async () => {
      const was = s.data?.state;
      try {
        const d = (await getJSON(u("/api/overview", s))).data;
        if (d.state === "broker_down" && s.data?.containers) s.lost = true;   // 마지막으로 본 것을 흐리게 남긴다
        else { s.data = d; s.seen = Date.now(); s.lost = false; }
        s.why = null;
      } catch (err) { s.lost = true; s.why = err.code?.startsWith("node_") ? t(`broker.${err.code}`) : null; }
      s.loading = null;
      refresh(was !== s.data?.state);
    })();
    return s.loading;
  }
  const loadAll = () => Promise.all(servers.map((s) => load(s)));

  function drawBar() {
    const q = $("find");   // 머리줄의 찾기. 다른 화면에서 찾으면 ?q= 로 온다
    q.addEventListener("input", () => { ui.q = q.value.trim(); draw(); });
    q.form.addEventListener("submit", (e) => e.preventDefault());
    ui.q = q.value = (new URLSearchParams(location.search).get("q") || q.value).trim();
    const srv = el("select", { "aria-label": t("nav.servers") }, el("option", { value: "" }, t("box.all_servers")), servers.map((s) => el("option", { value: s.id }, s.name)));
    const keep = () => store.set("dac_filter", { srv: ui.srv, st: ui.st });
    if (!servers.some((s) => s.id === ui.srv)) ui.srv = "";   // 그사이 없앤 서버
    srv.value = ui.srv;
    srv.addEventListener("change", () => { ui.srv = srv.value; keep(); draw(); });
    const seg = el("div", { class: "seg", role: "group", "aria-label": t("containers.d.state") }, ["", "run", "stop", "bad", "warn"].map((k) => {
      const b = el("button", { type: "button", class: `seg-item${k === ui.st ? " on" : ""}`, "data-st": k, "aria-pressed": String(k === ui.st) }, t(`box.st.${k || "all"}`, { n: 0 }));
      b.addEventListener("click", () => { ui.st = k; keep(); for (const o of seg.children) { o.classList.toggle("on", o === b); o.setAttribute("aria-pressed", String(o === b)); } draw(); });
      return b;
    }));
    const lines = el("input", { type: "checkbox" });
    lines.checked = ui.lines;
    lines.addEventListener("change", () => { ui.lines = lines.checked; store.set("dac_lines", ui.lines); wires(); });
    const line = el("label", { class: "chk lines-t", title: t("box.near_help") }, lines, t("box.lines"));
    const sort = el("select", { "aria-label": t("box.sort") }, ["name", "mem", "cpu"].map((k) => el("option", { value: k }, t(`box.sort.${k}`))));
    sort.value = ui.sort;
    sort.addEventListener("change", () => { ui.sort = sort.value; store.set("dac_sort", ui.sort); draw(); });
    const view = el("div", { class: "seg", role: "group", "aria-label": t("box.view.label") }, ["cards", "list"].map((k) => {
      const b = el("button", { type: "button", class: "seg-item", "data-view": k }, t(`box.view.${k}`));
      b.addEventListener("click", () => { ui.view = k; store.set("dac_view", k); look(); draw(); });
      return b;
    }));
    const look = () => { line.hidden = ui.view === "list"; sort.hidden = !line.hidden; for (const b of view.children) { b.classList.toggle("on", b.dataset.view === ui.view); b.setAttribute("aria-pressed", String(b.dataset.view === ui.view)); } };
    look();
    const help = button("?", keysHelp, "keys-b");
    help.title = t("keys.title"); help.setAttribute("aria-label", t("keys.title"));
    bar.replaceChildren(...(servers.length > 1 ? [srv] : []), seg, view, sort, line, help, makeLink());
  }

  // ------------------------------------------------------------ 누르기와 키보드
  area.addEventListener("click", (e) => {
    const key = e.target.closest(".box")?.dataset.key, hit = key && find(key);
    if (!hit || e.target.closest("a")) return;
    const op = e.target.closest("[data-act]")?.dataset.act;
    if (op) { runOp(...hit, op); return; }
    if (ui.sel?.kind === "box" && ui.sel.tab !== "edit" && key === `${ui.sel.srv}/${ui.sel.name}`) close(); else open(hit[0], "box", hit[1].name, ui.sel?.kind === "box" ? ui.sel.tab : "sum");
  });
  const hover = (e) => { const k = e.target.closest?.(".box")?.dataset.key || null; if (k !== ui.hover) { ui.hover = k; wires(); } };
  area.addEventListener("pointerover", hover);
  area.addEventListener("pointerleave", () => { ui.hover = null; wires(); });
  area.addEventListener("keydown", (e) => {   // 화살표로 상자 사이를 옮긴다
    const cur = e.target.closest?.(".box"), v = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
    if (!cur || !v) return;
    e.preventDefault();
    const r = cur.getBoundingClientRect();
    let best = null, least = Infinity;
    for (const b of area.querySelectorAll(".box")) {
      const o = b.getBoundingClientRect(), dx = o.left - r.left, dy = o.top - r.top, along = dx * v[0] + dy * v[1], score = along + 3 * (Math.abs(dx * v[1]) + Math.abs(dy * v[0]));
      if (b !== cur && along > 5 && score < least) { best = b; least = score; }
    }
    best?.querySelector(".c-open").focus();
  });
  panel.addEventListener("keydown", (e) => {
    const tabs = [...panel.querySelectorAll("[role=tab]")], i = tabs.indexOf(e.target);
    if (i >= 0 && /Arrow(Left|Right)/.test(e.key)) tabs[(i + (e.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length].click();
  });
  // ------------------------------------------------------------ 단축키. 글을 쓰는 중이거나 대화상자가 열려 있으면 쓰지 않는다
  const KEYS = [["/", "find"], ["n", "make"], ["r", "restart"], ["l", "logs"], ["← ↑ ↓ →", "move"], ["Esc", "close"], ["?", "help"]];
  const keysHelp = () => form({ title: t("keys.title"), fields: [], submit: t("common.close"), noCancel: true, intro: el("dl", { class: "kv keys" }, KEYS.flatMap(([k, what]) => [el("dt", {}, el("kbd", {}, k)), el("dd", {}, t(`keys.${what}`))])) });
  document.addEventListener("keydown", (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey || e.repeat || e.isComposing || document.querySelector("dialog[open]") || e.target.closest?.("input:not([type=checkbox]), textarea, select, [contenteditable]")) return;
    if (e.key === "/") { e.preventDefault(); $("find").focus(); $("find").select(); return; }
    if (e.key === "?") { keysHelp(); return; }
    const k = e.key.toLowerCase();
    if (k === "n") { const b = bar.querySelector(":scope > .primary"); e.preventDefault(); b?.click(); return; }
    if (k !== "r" && k !== "l") return;
    const key = document.activeElement?.closest?.(".box")?.dataset.key || (ui.sel?.kind === "box" ? `${ui.sel.srv}/${ui.sel.name}` : ""), hit = key && find(key);
    if (!hit) { toast(t("keys.none")); return; }
    e.preventDefault();
    if (k === "l") { open(hit[0], "box", hit[1].name, "logs"); return; }
    if (barred(...hit, "restart") || !UP.includes(hit[1].state)) return;
    confirmSimple(t("containers.op.restart"), t("keys.restart_ask", { name: hit[1].name }), t("containers.op.restart")).then((ok) => { const now = ok && find(key); if (now && !barred(...now, "restart")) power(...now, "restart"); });
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !panel.hidden && !document.querySelector("dialog[open]")) close(); });
  new ResizeObserver(() => requestAnimationFrame(wires)).observe(area);
  window.addEventListener("pagehide", () => { stopLogs(); endTail(); });
  let last = 0;   // 가려진 탭은 천천히 읽는다. 탭 제목의 수를 바꾸려고 읽는 것이다
  setInterval(() => { if (!document.hidden || Date.now() - last >= HIDDEN_EVERY) { last = Date.now(); loadAll(); } }, EVERY);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) loadAll(); });

  (async () => {
    servers.push(...(await getJSON("/api/servers")).data.servers.map((s) => ({ ...s, busy: new Map() })));
    drawBar();
    const want = decodeURIComponent(location.hash.slice(1)).match(/^(stack:|new:)?([^/]+)\/(.*)$/);
    const s = want && servers.find((x) => x.id === want[2]), all = loadAll();
    await (s ? load(s) : all);   // 꺼진 서버를 기다리지 않고 상세를 연다
    if (s && want[1] === "new:") open(s, "new", "");
    else if (s && (want[1] ? stackOf(s, want[3]) || membersOf(s, want[3]).length : find(`${want[2]}/${want[3]}`))) open(s, want[1] ? "stack" : "box", want[3]);
  })().catch(showError);
})();
