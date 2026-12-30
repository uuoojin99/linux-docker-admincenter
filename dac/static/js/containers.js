"use strict";
// 첫 화면: 서버마다 컨테이너 상자를 늘어놓고, 누르면 오른쪽에서 상세를 연다. 4초마다 새로 읽는다.
// 서버마다 따로 읽으므로 한 서버가 느리거나 끊겨도 나머지는 그대로다.
(() => {
  const { t, el, chip, fmt, fmtTime, button, pool, getJSON, send, showError, toast, form, confirmTyped, confirmSimple, secretBox, watchJob, chart, svg, pct, editor, backupBox, on } = window.DAC;
  const $ = (id) => document.getElementById(id);
  const bar = $("bar"), area = $("servers"), panel = $("panel"), layout = panel.parentElement;
  const EVERY = 4000, NO_LINK = ["bridge", "host", "none"], UP = ["running", "paused", "restarting"];
  const servers = [];   // {id, name, data, seen, lost, busy: Map(이름 → 문구), loading}
  const ui = { q: "", srv: "", st: "", lines: false, sel: null, hover: null, folded: new Set() };   // sel: {srv, kind: "box" | "stack", name, tab}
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
  const FOLD = "dac_term_fold", foldTerm = (v) => { localStorage.setItem(FOLD, v ? "1" : ""); showTerm(); };
  const foldBtn = button("", () => foldTerm(!dock.classList.contains("fold")), "small-btn");
  dock.append(el("div", { class: "term-h" }, el("b", {}, t("term.title")), state, foldBtn, button(t("common.close"), () => { dock.hidden = true; document.body.classList.remove("term", "term-fold"); }, "small-btn")), screen);
  document.body.append(dock);
  function showTerm() {
    const f = !!localStorage.getItem(FOLD);
    dock.hidden = false;
    dock.classList.toggle("fold", f);
    document.body.classList.toggle("term", !f);
    document.body.classList.toggle("term-fold", f);
    foldBtn.textContent = t(f ? "term.open" : "term.fold");
    foldBtn.setAttribute("aria-expanded", String(!f));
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
    showTerm();
    print(`── ${who} · ${new Date().toLocaleTimeString()}`, "dim-l");
    return { out: print, end(ok, why = "") {
      const text = `${ok ? "✓" : "✕"} ${who}: ${t(ok ? "term.ok" : "term.fail", { sec: ((Date.now() - from) / 1000).toFixed(1) })}`;
      print(why ? `${text}\n${why}` : text, ok ? "ok-l" : "bad-l");
      state.className = ok ? "ok" : "bad"; state.textContent = text;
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
  const ago = (iso) => { const sec = (Date.now() - new Date(iso)) / 1000; return !iso || iso.startsWith("0001") || !(sec >= 0) ? "" : sec < 60 ? t("box.just_now") : fmt.duration(sec); };
  const joined = (a, b) => a !== b && a.networks.some((n) => !NO_LINK.includes(n) && b.networks.includes(n));
  const meter = (value, max) => { const p = Math.min(100, value / max * 100), bar_ = el("span", {}); bar_.style.width = `${p}%`; return el("span", { class: `meter ${p > 90 ? "critical" : p > 80 ? "warning" : ""}` }, bar_); };
  function spark(h) {
    const v = h.slice(-24), m = Math.max(5, ...v);
    return svg("svg", { class: "spark", viewBox: "0 0 72 18", width: 72, height: 18, "aria-hidden": "true" }, svg("polyline", { points: v.map((x, i) => `${(72 - (v.length - 1 - i) * 72 / 23).toFixed(1)},${(16 - x / m * 14).toFixed(1)}`).join(" ") }));
  }

  // 상자에는 네 가지만: 상태와 이름, CPU·메모리, 접속 포트, 문제
  function inner(s, c) {
    const st = status(s, c), run = c.state === "running", since = !run && !s.busy.has(c.name) ? ago(c.since) : "";
    return [el("span", { class: "c-top" }, mark(st), el("b", {}, c.name)),
      st[0] === "ok" ? el("span", { class: "sr" }, st[2]) : el("span", { class: `c-msg ${st[0]}` }, st[2]),
      since ? el("small", { class: "muted" }, since) : null, solo(s, c) && stackBad(s, c.stack) ? el("span", { class: "c-msg warn" }, `! ${t(`problem.${stackBad(s, c.stack)}`)}`) : null,
      run && c.cpu != null ? el("span", { class: "c-row" }, el("span", {}, "CPU ", el("b", { class: "n" }, pct(c.cpu))), c.history.length > 1 ? spark(c.history) : null) : null,
      run && c.mem != null ? el("span", { class: "c-row" }, el("span", {}, `${t("box.mem")} `, el("b", { class: "n" }, fmt.bytes(c.mem)), c.limit ? ` / ${fmt.bytes(c.limit)}` : "")) : null,
      run && c.mem != null && c.limit ? meter(c.mem, c.limit) : null,
      el("span", { class: "c-ports" }, c.ports.length ? c.ports.map((p) => el("span", { class: `port-tag ${p.scope}` }, `:${p.public} `, el("small", {}, t(`box.scope.${p.scope}`)))) : el("small", { class: "muted" }, t("box.no_ports")))].filter(Boolean);
  }
  const sign = (s, c) => JSON.stringify([status(s, c), solo(s, c) && stackBad(s, c.stack), c.cpu, c.mem, c.limit, c.history, c.ports, c.state === "running" ? 0 : ago(c.since)]);
  function box(s, c) {
    const b = el("button", { type: "button", class: `box ${status(s, c)[0]}`, "data-key": keyOf(s, c.name) }, inner(s, c));
    b.sign = sign(s, c);
    return b;
  }

  // ------------------------------------------------------------ 목록
  function shown(s, c) {
    if (ui.srv && s.id !== ui.srv) return false;
    if (ui.st === "run" && c.state !== "running" || ui.st === "stop" && c.state === "running" || ui.st === "prob" && !c.problem && !(solo(s, c) && stackBad(s, c.stack))) return false;
    const q = ui.q.toLowerCase();
    return !q || [c.name, c.stack || "", c.image].some((x) => x.toLowerCase().includes(q));
  }
  const solo = (s, c) => c.stack === c.name && !!stackOf(s, c.stack) && membersOf(s, c.stack).length === 1;   // 하나짜리 묶음은 상자 하나로 보인다
  const stackBad = (s, name) => { const x = stackOf(s, name); return x && (x.problem || x.backup); };
  const problems = () => servers.filter((s) => !s.lost && s.data).reduce((n, s) => n + (s.data.containers || []).filter((c) => c.problem).length + (s.data.stacks || []).filter((x) => x.problem || x.backup).length, 0);

  function group(s, name, cs) {
    const x = stackOf(s, name), f = ui.folded.has(keyOf(s, name)), all = membersOf(s, name), up = all.some((c) => UP.includes(c.state)), bad = stackBad(s, name);
    const fold = el("button", { type: "button", class: "fold", "aria-expanded": String(!f), "aria-label": t(f ? "box.unfold" : "box.fold", { name }), "data-fold": keyOf(s, name) }, f ? "▸" : "▾");
    fold.addEventListener("click", () => { if (f) ui.folded.delete(keyOf(s, name)); else ui.folded.add(keyOf(s, name)); draw(); });
    const title = el("button", { type: "button", class: "grp-n", "data-stack": keyOf(s, name) }, name, " ", el("small", { class: "muted" }, String(all.length)), bad ? el("span", { class: "c-msg warn" }, ` ! ${t(`problem.${bad}`)}`) : null);
    title.addEventListener("click", () => open(s, "stack", name));
    const op = up ? "stop" : "start";
    const b = fixed(s) || !all.length ? null : button(t(up ? "box.stop_all" : "box.start_all"), () => powerAll(s, name, op));
    if (b && all.some((c) => s.busy.has(c.name))) b.disabled = true;
    return el("div", { class: "grp", role: "group", "aria-label": t("box.group", { name }) }, el("div", { class: "grp-h" }, el("span", { class: "grp-t" }, fold, title), b), f || !cs.length ? null : el("div", { class: "cards" }, cs.map((c) => box(s, c))));
  }
  const TIER = { web: 0, app: 1, db: 2 };
  function section(s) {
    if (!s.data) return s.lost ? el("section", { class: "srv" }, el("div", { class: "srv-h" }, el("h2", {}, s.name), el("span", { class: "lost-t" }, `✕ ${s.why || t("box.lost_first")}`), button(t("box.reconnect"), () => load(s)))) : null;
    if (s.data.state !== "ready") return el("section", { class: "srv" }, el("div", { class: "srv-h" }, el("h2", {}, s.name)), notice(s));
    const all = s.data.containers, cs = all.filter((c) => shown(s, c)), names = new Set(cs.filter((c) => c.stack && !solo(s, c)).map((c) => c.stack));
    for (const x of s.data.stacks) if (!membersOf(s, x.name).length && (!ui.q || x.name.includes(ui.q.toLowerCase())) && ui.st !== "run" && (!ui.srv || ui.srv === s.id)) names.add(x.name);   // 컨테이너가 없어진 묶음
    if (!cs.length && !names.size && (ui.q || ui.st)) return null;
    const h = s.data.host, run = all.filter((c) => c.state === "running").length, loose = cs.filter((c) => !c.stack || solo(s, c));
    const num = (label, value) => el("span", { class: "srv-m" }, `${label} `, el("b", { class: "n" }, value));
    const head = el("div", { class: "srv-h" }, el("h2", {}, s.name), s.data.view && !s.lost ? el("a", { class: "c-msg warn", href: "/nodes" }, `! ${t(`node.view.${s.data.view}`)}`) : null,
      ...(s.lost ? [el("span", { class: "lost-t" }, `✕ ${s.why || ""} ${t("box.lost", { time: fmtTime(s.seen / 1000) })}`), button(t("box.reconnect"), () => load(s))]
        : [num("CPU", pct(h.cpu)), num(t("monitor.mem"), h.mem == null ? "-" : `${fmt.bytes(h.mem)} / ${fmt.bytes(h.mem_total)}`), num(t("monitor.disk"), pct(h.disk)), el("span", { class: "muted" }, t("box.counts", { run, stop: all.length - run })),
          ...h.warnings.map((w) => el("a", { class: "c-msg warn", href: `${w === "disk_low" ? "/cleanup" : "/servers"}${s.id === "local" ? "" : `?server=${s.id}`}` }, `! ${t(`problem.${w}`)}`))]));
    if (!all.length && !names.size) return el("section", { class: "srv" }, head, el("div", { class: "card" }, el("h2", {}, t("box.empty")), el("p", {}, t("box.empty_body")), fixed(s) ? null : makeLink(s)));
    return el("section", { class: `srv${s.lost ? " lost" : ""}` }, head, el("div", { class: "area" }, svg("svg", { class: "wires", "aria-hidden": "true" }),
      [...names].sort().map((n) => group(s, n, cs.filter((c) => c.stack === n).sort((a, b) => TIER[a.tier] - TIER[b.tier] || a.name.localeCompare(b.name, undefined, { numeric: true })))),
      loose.length ? el("div", { class: "cards loose" }, loose.map((c) => box(s, c))) : null), s.data.hidden ? el("p", { class: "muted" }, t("box.hidden", { n: s.data.hidden })) : null);
  }
  const ready = (s) => s.data?.state === "ready" && !fixed(s);
  const makeLink = (s = null) => button(`+ ${t("box.make")}`, () => { const can = servers.filter(ready), at = s || can.find((x) => x.id === ui.srv) || can[0]; if (at) open(at, "new", ""); }, "primary");

  // 상자의 구성이 그대로면 바뀐 상자의 속만 바꾼다. 누르려던 상자가 사라지지 않게
  let shape = "";
  function draw(force = true) {
    const now = JSON.stringify(servers.map((s) => [s.lost, s.why, s.data?.view, s.data?.state, s.data?.hidden, s.data?.host?.warnings, [...s.busy.keys()], (s.data?.stacks || []).map((x) => [x.name, x.problem, x.backup]), (s.data?.containers || []).map((c) => [c.name, c.stack, c.tier, c.networks, UP.includes(c.state), shown(s, c)])]));
    if (force || now !== shape) {
      const f = document.activeElement?.dataset || {}, pick = f.key ? `[data-key="${CSS.escape(f.key)}"]` : f.fold ? `[data-fold="${CSS.escape(f.fold)}"]` : f.stack ? `[data-stack="${CSS.escape(f.stack)}"]` : null;
      const out = servers.map(section).filter(Boolean);
      area.replaceChildren(...(out.length ? out : [el("p", { class: servers.some((s) => s.data || s.lost) ? "card muted" : "muted" }, t(servers.some((s) => s.data || s.lost) ? "box.no_match" : "common.loading"))]));
      if (pick) area.querySelector(pick)?.focus({ preventScroll: true });
      shape = now;
      wires();
    } else {
      for (const b of area.querySelectorAll(".box")) {
        const [s, c] = find(b.dataset.key) || [];
        if (!c || b.sign === sign(s, c)) continue;
        b.sign = sign(s, c);
        b.replaceChildren(...inner(s, c));
        for (const k of ["ok", "bad", "warn", "stop", "off", "busy"]) b.classList.toggle(k, status(s, c)[0] === k);
      }
      for (const [i, sec] of [...area.querySelectorAll(".srv-h")].entries()) {   // 서버의 숫자
        const s = servers.filter((x) => section_visible(x))[i], v = sec.querySelectorAll(".srv-m b");
        if (!s?.data?.host || v.length !== 3) continue;
        v[0].textContent = pct(s.data.host.cpu); v[1].textContent = s.data.host.mem == null ? "-" : `${fmt.bytes(s.data.host.mem)} / ${fmt.bytes(s.data.host.mem_total)}`; v[2].textContent = pct(s.data.host.disk);
      }
    }
    const n = problems(), p = bar.querySelector('[data-st="prob"]');
    if (p) p.textContent = t("box.st.prob", { n });
  }

  // ------------------------------------------------------------ 연결선: 같은 네트워크라 연결할 수 있는 것
  function wires() {
    const sel = ui.sel?.kind === "box" ? `${ui.sel.srv}/${ui.sel.name}` : null, f = find(ui.hover || sel)?.[1];
    for (const b of area.querySelectorAll(".box")) {
      const c = find(b.dataset.key)?.[1];
      b.classList.toggle("near", !!f && !!c && joined(f, c) && b.dataset.key.split("/")[0] === (ui.hover || sel).split("/")[0]);
      b.classList.toggle("sel", b.dataset.key === sel);
      b.setAttribute("aria-pressed", String(b.dataset.key === sel));
    }
    for (const l of area.querySelectorAll(".loose")) l.classList.toggle("beside", l.offsetTop === 0 && !!l.parentElement.querySelector(".grp"));
    for (const a of area.querySelectorAll(".area")) {
      const root = a.querySelector(".wires"), o = a.getBoundingClientRect(), boxes = [...a.querySelectorAll(".box")].map((e) => ({ c: find(e.dataset.key)?.[1], e })).filter((x) => x.c);
      if (!ui.lines && !boxes.some((x) => x.c === f)) { root.replaceChildren(); continue; }
      for (const x of boxes) { const r = x.e.getBoundingClientRect(); Object.assign(x, { l: r.left - o.left, r: r.right - o.left, t: r.top - o.top, b: r.bottom - o.top, x: (r.left + r.right) / 2 - o.left }); }
      const out = [];
      boxes.forEach((p, i) => boxes.slice(i + 1).forEach((q) => {
        const hot = !!f && (p.c === f || q.c === f);
        if (!hot && !ui.lines || !joined(p.c, q.c)) return;
        let [A, B] = p.l > q.l ? [q, p] : [p, q], d;
        if (Math.abs(A.t - B.t) < 4 && B.l - A.r < 60) d = `M${A.r} ${A.t + 24}H${B.l}`;
        else if (Math.abs(A.t - B.t) < 4) { const y = Math.max(A.b, B.b) + 7; d = `M${A.x} ${A.b}V${y - 5}q0 5 5 5H${B.x - 5}q5 0 5 -5V${B.b}`; }
        else { if (A.t > B.t) [A, B] = [B, A]; const y = (A.b + B.t) / 2; d = `M${A.x} ${A.b}C${A.x} ${y + 8} ${B.x} ${y - 8} ${B.x} ${B.t}`; }
        out.push([hot, d]);
      }));
      root.replaceChildren(...out.sort((x, y) => x[0] - y[0]).map(([hot, d]) => svg("path", { d, class: hot ? "hot" : "" })));
    }
  }

  // ------------------------------------------------------------ 시작·중지·재시작
  const DOING = { start: "box.doing.start", unpause: "box.doing.start", stop: "box.doing.stop", restart: "box.doing.restart", apply: "box.doing.apply", remove: "box.doing.remove" };
  async function busy(s, names, op, fn) {
    names.forEach((n) => s.busy.set(n, t(DOING[op])));
    refresh();
    try { return await fn(); } finally { names.forEach((n) => s.busy.delete(n)); await load(s, true); }
  }
  async function power(s, c, op) {
    if (op === "stop" && c.restricted && !await confirmSimple(`${c.name}: ${t("containers.op.stop")}`, t("containers.effect.no_return"), t("containers.op.stop"), true)) return;
    await busy(s, [c.name], op, () => direct(s, c, op)).then(() => toast(t(`box.did.${op}`, { name: c.name })), (err) => toast(`${c.name}: ${t("common.failed")}`, "fail", err.message));
  }
  // DAC 로 만든 묶음은 실행기가 순서대로 하고 끝날 때까지 지켜본다
  async function stackJob(s, name, op, body = {}) {
    const j = await busy(s, membersOf(s, name).map((c) => c.name), op, async () => track(s, el("div"), await send(u(`/api/stacks/${op}`, s), "POST", { name, ...body }), name)).catch((err) => { toast(`${name}: ${t("common.failed")}`, "fail", err.message); return null; });
    if (j?.state === "success") toast(t(`box.did.${op}`, { name }));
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
      return;
    }
    if (edit?.key === key) { edit.ed?.pick(svc); body.replaceChildren(edit.node); return; }
    const mine = edit = { key, ed: null, node: el("div", { class: "ed-box" }, el("p", { class: "muted" }, t("common.loading"))) };
    body.replaceChildren(mine.node);
    source().then((data) => {
      mine.ed = editor(data, { svc, reload: source,
        reveal: async (service, k) => (await send(u(`${at}/reveal`, s), "POST", { service, key: k })).data.value,
        version: async (id) => (await getJSON(u(`${at}/versions/${id}`, s))).data,
        apply: async (b, redo, out) => {
          const j = await busy(s, membersOf(s, name).filter((c) => !redo || redo.includes(c.service)).map((c) => c.name), "apply", async () => track(s, out, await send(u("/api/compose", s), "POST", b), name));
          if (j.state === "success") toast(`${name}: ${t(`ed.did.${j.result.applied}`)}`);
          return j;
        } });
      mine.node.replaceChildren(mine.ed.node);
    }).catch((err) => { if (edit === mine) edit = null; mine.node.replaceChildren(el("p", { class: "error" }, err.message)); });
  }
  // ------------------------------------------------------------ 만들기: 이미지 이름만 넣으면 나머지는 기본값을 채워 편집기를 연다
  const NEEDS = { postgres: "POSTGRES_PASSWORD", mysql: "MYSQL_ROOT_PASSWORD", mariadb: "MARIADB_ROOT_PASSWORD" };   // 없으면 켜지지 않는 이미지
  const DB_PORTS = [1433, 1521, 3306, 5432, 6379, 9042, 9200, 11211, 27017];
  const randomText = () => { const a = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"; return Array.from(crypto.getRandomValues(new Uint32Array(20)), (x) => a[x % a.length]).join(""); };
  function starter(image, hints, o) {
    const base = image.split("@")[0].split("/").pop().split(":")[0].toLowerCase().replace(/[^a-z0-9_-]/g, "-").replace(/^[^a-z0-9]+/, "").slice(0, 30) || "app";
    let name = base, n = 1;
    while (o.names.includes(name) || o.kept.includes(name)) name = `${base}-${++n}`;
    const used = new Set(o.ports), free = (p) => { let h = p < 1024 ? 8080 : p; while (used.has(h)) h++; used.add(h); return h; };
    const ports = hints.ports.filter((p) => !DB_PORTS.includes(p)).slice(0, 2).map((p) => `      - "127.0.0.1:${free(p)}:${p}"`), keys = [];
    const vols = hints.volumes.map((v) => { const k = v.split("/").pop().toLowerCase().replace(/[^a-z0-9_-]/g, "") || "data"; let key = k, i = 1; while (keys.includes(key)) key = k + ++i; keys.push(key); return `      - ${key}:${v}`; });
    const need = NEEDS[base], part = (k, rows) => rows.length ? [`    ${k}:`, ...rows] : [];
    return { name, secrets: need ? { [base]: { [need]: randomText() } } : {},
      text: ["services:", `  ${base}:`, `    image: ${image}`, `    container_name: ${name}`, ...part("ports", ports), ...part("environment", need ? [`      ${need}: "***"`] : []), ...part("volumes", vols), "    restart: unless-stopped", ...(keys.length ? ["", "volumes:", ...keys.map((k) => `  ${k}:`)] : []), ""].join("\n") };
  }
  function newTab(s, body) {
    const out = el("div", {}), list = el("datalist", { id: "new-images" }), img = el("input", { type: "text", id: "new-image", list: "new-images", placeholder: "nginx:1.30", autocomplete: "off", spellcheck: "false" });
    const edits = async (make) => {
      const o = (await getJSON(u("/api/compose/options", s))).data, d = make(o);
      const mine = edit = { key: "new", ed: null, node: null };
      mine.ed = editor({ name: d.name, text: d.text, exposure: "local", auto: "local", lan_ip: o.lan_ip, ports: o.ports, versions: [] }, { create: { names: o.names, kept: o.kept, secrets: d.secrets },
        apply: async (b, _redo, at) => {
          const j = await track(s, at, await send(u("/api/compose", s), "POST", b), b.name);
          if (j.state !== "success") return j;
          if (edit === mine) edit = null;
          await load(s, true);
          toast(t("ed.did.created", { name: b.name }));
          if (ui.sel?.kind === "new") { const c = membersOf(s, b.name); open(s, c.length === 1 ? "box" : "stack", c.length === 1 ? c[0].name : b.name); }
          return j;
        } });
      layout.classList.add("wide");
      body.replaceChildren(mine.ed.node);
    };
    const next = button(t("new.next"), async (b) => {
      const image = img.value.trim();
      if (!image) { img.focus(); return; }
      b.disabled = true;
      try {
        const hints = async () => (await getJSON(u(`/api/images/hints?image=${encodeURIComponent(image)}`, s))).data;
        let h = await hints();
        if (!h.found) {
          const j = await track(s, out, await send(u("/api/images/pull", s), "POST", { image }), image);
          if (j.state !== "success") return;
          h = await hints();
        }
        if (ui.sel?.kind === "new") await edits((o) => starter(image, h, o));
      } finally { b.disabled = false; }
    }, "primary");
    img.addEventListener("keydown", (e) => { if (e.key === "Enter") next.click(); });
    getJSON(u("/api/images", s)).then((r) => list.append(...r.data.flatMap((i) => i.tags).map((x) => el("option", { value: x })))).catch(() => {});
    const can = servers.filter(ready), srv = el("select", { id: "new-server" }, can.map((x) => el("option", { value: x.id }, x.name)));
    srv.value = s.id;
    srv.addEventListener("change", () => open(can.find((x) => x.id === srv.value), "new", ""));
    body.replaceChildren(can.length > 1 ? el("div", { class: "f" }, el("label", { for: "new-server" }, t("new.server")), srv) : "", el("div", { class: "f" }, el("label", { for: "new-image" }, t("new.image")), el("div", { class: "row" }, img, next), list, el("p", { class: "muted small" }, t("new.image_help"))), out,
      el("div", { class: "f spaced-top" }, el("p", {}, t("new.or")), button(t("new.paste"), () => edits(() => ({ name: "", text: "", secrets: {} })), "")));
    img.focus();
  }
  function yamlTab(s, c, body) {   // DAC 묶음이 아닌 것: 보기만
    const pre = el("pre", { class: "yaml-ro", tabindex: "0" }, t("common.loading"));
    body.replaceChildren(el("p", { class: "muted" }, t(c.managed ? "ed.readonly_single" : "ed.readonly")), pre);
    getJSON(u(`/api/containers/${c.id}/yaml`, s)).then((r) => { pre.textContent = r.data.text; }, (err) => { pre.textContent = err.message; });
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
    else if (was) area.querySelector(`[data-${was.kind === "box" ? "key" : "stack"}="${CSS.escape(`${was.srv}/${was.name}`)}"]`)?.focus();
  }
  function head(title, st, note, actions) {
    const h = el("h2", { tabindex: "-1" }, title), x = el("button", { type: "button", class: "x", "aria-label": t("common.close") }, "✕");
    x.addEventListener("click", close);
    return [el("div", { class: "p-h" }, el("div", {}, h, el("span", { class: "p-st" }, st ? [mark(st), " ", st[2], " · "] : null, note)), x), el("div", { class: "p-act" }, actions.filter(Boolean))];
  }
  const act = (label, fn, cls = "", off = false, why = "") => { const b = button(label, fn, cls); if (off) b.disabled = true; if (why) b.title = why; return b; };
  // 브라우저에서 열 주소. 서버 안에서만 열린 것은 DAC 와 같은 방법(SSH 터널 등)으로만 닿고, 노드의 것은 여기서 열 수 없다
  function webAddress(s, c) {
    const p = c.tier !== "db" && c.ports.find((x) => x.proto === "tcp"), host = p && (p.scope !== "local" ? s.data.host.lan_ip : s.id === "local" ? "127.0.0.1" : null);
    return host ? `${[443, 8443, 9443].includes(p.private) ? "https" : "http"}://${host}:${p.public}` : null;
  }
  const openLink = (href) => href ? el("a", { class: "btn", href, target: "_blank", rel: "noopener noreferrer" }, `${t("services.open")} ↗`) : null;

  function drawPanel() {
    const sel = ui.sel, s = sel && servers.find((x) => x.id === sel.srv);
    if (!s?.data?.containers) return;
    if (sel.kind === "new") {
      if (drawn === "new") return;
      drawn = "new"; stopLogs(); panel.hidden = false; layout.classList.add("open"); layout.classList.remove("wide");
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
    const sig = JSON.stringify(c ? [status(s, c), c.id, c.state, c.ports, c.networks, c.limit, c.problem, sel.tab, s.data.view] : [x, ms.map((m) => [m.name, status(s, m)]), sel.tab, s.data.view]);
    if (sig === drawn) { if (c && sel.tab === "sum") live(s, c); return; }
    const keep = panel.contains(document.activeElement) ? document.activeElement.dataset.tab || (document.activeElement.tagName === "BUTTON" ? document.activeElement.textContent : null) : null;
    const same = JSON.parse(drawn || "[]"), old = panel.querySelector(".p-body");
    const stay = old?.dataset.of === `${sel.kind}/${sel.name}/${sel.tab}` && (["edit", "backup"].includes(sel.tab) || sel.tab === "logs" && logs && same[1] === c?.id && same[2] === c?.state) ? old : null;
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
    tabs(["sum", "logs", "edit", ...(x && !fixed(s) ? ["backup"] : [])])];
    if (fresh) ({ sum: summary, logs: logTab, edit: x ? () => editTab(s, c.stack, c.service, body) : yamlTab, backup: () => backupTab(s, c.stack, body) })[ui.sel.tab](s, c, body);
    return top;
  }

  const finding = (f) => el("li", { class: "finding" }, chip(t(`security.level.${f.level}`), { high: "danger", medium: "warn" }[f.level] || "muted-chip"), " ", el("b", {}, t(`security.${f.code}.title`)), f.detail.length ? el("span", { class: "muted" }, ` (${f.detail.join(", ")})`) : null, el("p", {}, t(`security.${f.code}.fix`)));
  function summary(s, c, body) {
    const kv = (k, v) => v == null || v === "" || Array.isArray(v) && !v.length ? [] : [el("dt", {}, k), el("dd", {}, v)];
    const br = (list) => list.flatMap((v, i) => i ? [el("br"), v] : [v]), near = s.data.containers.filter((o) => joined(c, o)), p = c.problem;
    const more = el("div", {}), nums = el("div", { class: "p-nums" });
    body.replaceChildren(...[...(solo(s, c) ? stackProblems(s, c.stack, stackOf(s, c.stack), fixed(s)) : []), p ? el("div", { class: `prob ${p.level}` }, el("b", {}, t(`problem.${p.code}`, { code: c.exit })), el("p", {}, t(`problem.${p.code}.body`)), p.level === "bad" ? el("div", { class: "toolbar" }, button(t("box.see_logs"), () => { ui.sel.tab = "logs"; drawPanel(); }, "")) : null) : null,
      c.state === "running" ? nums : null,
      el("dl", { class: "kv" }, kv(t("containers.d.image"), el("code", {}, c.image)),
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
      show = [chart(d, "CPU", 1, "pct", panel.clientWidth - 70), chart(d, t("monitor.mem"), 2, "bytes", panel.clientWidth - 70)];
    } catch (err) { show = [el("p", { class: "muted" }, err.message)]; }
    if (seg.isConnected) nums.replaceChildren(seg, ...show);   // 그사이 다른 기간을 골랐으면 버린다
  }

  function logTab(s, c, body) {
    const pre = el("pre", { class: "logs", tabindex: "0", "aria-label": t("containers.logs") }), note = el("span", { class: "muted small", "aria-live": "polite" });
    const q = el("input", { type: "search", placeholder: t("box.log_find"), "aria-label": t("box.log_find") }), follow = el("input", { type: "checkbox" });
    follow.checked = true;
    body.replaceChildren(el("div", { class: "bar" }, q, el("label", { class: "chk" }, follow, t("containers.logs_follow")), note), pre);
    if (s.lost) { note.textContent = t("containers.logs_failed"); return; }
    let lines = [], waiting = [];
    const hit = (l) => l.line.toLowerCase().includes(q.value.toLowerCase());
    const row = (l) => el("span", { class: l.stream === "stderr" ? "log-err" : "" }, l.line + "\n");
    q.addEventListener("input", () => { pre.replaceChildren(...lines.filter(hit).map(row)); pre.scrollTop = pre.scrollHeight; });
    const flush = () => {   // 로그가 쏟아져도 한 화면에 한 번만 그린다
      const add = waiting; waiting = [];
      lines = lines.concat(add).slice(-2000);
      pre.append(...add.filter(hit).map(row));
      while (pre.childNodes.length > 2000) pre.firstChild.remove();
      if (follow.checked) pre.scrollTop = pre.scrollHeight;
    };
    const es = logs = new EventSource(u(`/api/containers/${c.id}/logs?tail=300`, s));
    es.onopen = () => { lines = []; waiting = []; pre.replaceChildren(); note.textContent = t("containers.logs_live"); };
    es.onmessage = (e) => {
      const ev = JSON.parse(e.data);
      if (ev.event === "line") { if (waiting.push(ev) === 1) requestAnimationFrame(flush); }
      else if (["end", "closed", "error"].includes(ev.event)) { es.close(); note.textContent = ev.error || t("containers.logs_end"); }
    };
    es.onerror = () => { note.textContent = t(es.readyState === EventSource.CLOSED ? "containers.logs_failed" : "containers.logs_retry"); };
  }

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
      x && x.state !== "creating" ? act(t("common.delete"), () => removeStack(s, x), "danger", off) : null]), ...(x && x.state !== "creating" ? [tabs(["sum", "edit", ...(fixed(s) ? [] : ["backup"])])] : [])];
    if (!fresh) return top;
    if (ui.sel.tab === "edit" && x) { editTab(s, name, null, body); return top; }
    if (ui.sel.tab === "backup" && x) { backupTab(s, name, body); return top; }
    body.replaceChildren(...[...stackProblems(s, name, x, off),
      el("h3", {}, t("nav.containers")), el("div", { class: "near-l" }, ms.map((c) => { const b = button("", () => open(s, "box", c.name), ""), st = status(s, c); b.replaceChildren(mark(st), ` ${c.name}`, st[0] === "ok" ? "" : el("small", { class: "muted" }, ` ${st[2]}`)); return b; })),
      x ? el("dl", { class: "kv spaced-top" }, x.address ? [el("dt", {}, t("box.address")), el("dd", {}, x.address, " ", el("small", { class: "muted" }, t(`box.scope_long.${x.exposure}`)))] : null) : null,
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
  const section_visible = (s) => s.data?.state === "ready" ? !((ui.q || ui.st) && !s.data.containers.some((c) => shown(s, c))) : !!s.data || s.lost;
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
    const q = el("input", { type: "search", placeholder: t("box.find"), "aria-label": t("box.find") });
    q.addEventListener("input", () => { ui.q = q.value.trim(); draw(); });
    const srv = el("select", { "aria-label": t("nav.servers") }, el("option", { value: "" }, t("box.all_servers")), servers.map((s) => el("option", { value: s.id }, s.name)));
    srv.addEventListener("change", () => { ui.srv = srv.value; draw(); });
    const seg = el("div", { class: "seg", role: "group", "aria-label": t("containers.d.state") }, ["", "run", "stop", "prob"].map((k) => {
      const b = el("button", { type: "button", class: `seg-item${k ? "" : " on"}`, "data-st": k, "aria-pressed": String(!k) }, t(`box.st.${k || "all"}`, { n: 0 }));
      b.addEventListener("click", () => { ui.st = k; for (const o of seg.children) { o.classList.toggle("on", o === b); o.setAttribute("aria-pressed", String(o === b)); } draw(); });
      return b;
    }));
    const lines = el("input", { type: "checkbox" });
    lines.addEventListener("change", () => { ui.lines = lines.checked; wires(); });
    bar.replaceChildren(q, ...(servers.length > 1 ? [srv] : []), seg, el("label", { class: "chk lines-t", title: t("box.near_help") }, lines, t("box.lines")), makeLink());
  }

  // ------------------------------------------------------------ 누르기와 키보드
  area.addEventListener("click", (e) => {
    const key = e.target.closest(".box")?.dataset.key, hit = key && find(key);
    if (!hit) return;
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
    best?.focus();
  });
  panel.addEventListener("keydown", (e) => {
    const tabs = [...panel.querySelectorAll("[role=tab]")], i = tabs.indexOf(e.target);
    if (i >= 0 && /Arrow(Left|Right)/.test(e.key)) tabs[(i + (e.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length].click();
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !panel.hidden && !document.querySelector("dialog[open]")) close(); });
  new ResizeObserver(() => requestAnimationFrame(wires)).observe(area);
  window.addEventListener("pagehide", () => { stopLogs(); endTail(); });
  setInterval(() => { if (!document.hidden) loadAll(); }, EVERY);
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
