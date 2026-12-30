"use strict";
// 구성도: 서비스마다 그림 하나. 3초마다 새로 읽고, 달라졌을 때만 다시 그린다.
(() => {
  const { t, el, chip, button, getJSON, send, showError, confirmSimple } = window.DAC;
  const box = document.getElementById("topology");
  const NS = "http://www.w3.org/2000/svg";
  const svg = (tag, attrs = {}, ...kids) => { const n = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v); n.append(...kids); return n; };
  const H = 52, GY = 18, PAD = 10, HEAD = 42;
  let last = "", data = null, picked = null, logs = null, busy = false;
  const maps = el("div", {}), panel = el("div", { "aria-live": "polite" });

  const kind = (c) => c.state === "running" ? c.health === "unhealthy" ? "bad" : c.health === "starting" ? "wait" : "good" : ["restarting", "dead"].includes(c.state) ? "bad" : "off";
  const stateText = (c) => t(c.state === "running" && c.health && c.health !== "healthy" ? `topology.health.${c.health}` : `containers.state.${c.state}`);
  const cut = (s, n) => s.length > n ? `${s.slice(0, n - 1)}…` : s;
  const short = (c) => { const m = /-(\d+)$/.exec(c.name); return c.service ? c.service + (m && data.containers.some((x) => x !== c && x.stack === c.stack && x.service === c.service) ? ` ${m[1]}` : "") : c.name; };

  function draw(title, nodes) {
    const ids = new Set(nodes.map((n) => n.id));
    const cols = [], open = nodes.filter((n) => n.ports.length), vols = [...new Set(nodes.flatMap((n) => n.volumes))];
    if (open.length) cols.push(["user", [...new Set(open.flatMap((n) => n.ports.map((p) => p.scope)))].sort().map((s) => ({ key: `u:${s}`, top: t(`topology.user.${s}`), scope: s }))]);
    for (const tier of ["web", "app", "db"]) {
      const list = nodes.filter((n) => n.tier === tier);
      if (list.length) cols.push([tier, list.map((c) => ({ key: c.id, top: short(c), c }))]);
    }
    if (vols.length) cols.push(["volume", vols.map((v) => ({ key: `v:${v}`, top: v.startsWith(`${title}_`) ? v.slice(title.length + 1) : v, vol: v }))]);
    // 화면 너비에 맞춘다. 그래도 좁으면 옆으로 밀어서 본다
    const n = cols.length, room = (maps.clientWidth || 900) - 60 - PAD * 2;
    const GX = Math.max(38, Math.min(64, (room - n * 168) / Math.max(1, n - 1))), W = Math.floor(Math.max(132, Math.min(168, (room - (n - 1) * GX) / n)));
    const rows = Math.max(...cols.map((c) => c[1].length));
    const w = cols.length * W + (cols.length - 1) * GX + PAD * 2, h = HEAD + rows * (H + GY) + PAD;
    const s = svg("svg", { width: w, height: h, viewBox: `0 0 ${w} ${h}`, class: "topo", role: "group", "aria-label": t("topology.map", { name: title }) });
    const at = {}, back = svg("g"), front = svg("g");
    cols.forEach(([k, list], i) => {
      const x = PAD + i * (W + GX);
      front.append(svg("text", { x: x + W / 2, y: 16, "text-anchor": "middle", class: "topo-head" }, t(`topology.col.${k}`)));
      list.forEach((n, j) => {
        const y = HEAD + (rows - list.length) * (H + GY) / 2 + j * (H + GY);
        at[n.key] = { x, y };
        const c = n.c, g = svg("g", { transform: `translate(${x} ${y})`, class: `node ${c ? `is-${kind(c)}` : "plain"}${c && c.risks.length ? " risk" : ""}${c && c.id === picked ? " picked" : ""}` });
        g.append(svg("rect", { width: W, height: H, rx: 8 }), svg("text", { x: 12, y: c ? 21 : 31, class: "topo-name" }, cut(n.top, Math.floor((W - (c && c.risks.length ? 40 : 20)) / 7.6))));
        if (c) {
          g.append(svg("circle", { cx: 17, cy: 37, r: 4 }), svg("text", { x: 27, y: 41, class: "topo-sub" }, cut(`${stateText(c)}${c.guessed ? ` · ${t("topology.guessed")}` : ""}`, Math.floor((W - 32) / 6))));
          if (c.risks.length) g.append(svg("text", { x: W - 12, y: 21, "text-anchor": "end", class: "topo-risk" }, "⚠"));
          const label = [c.name, t(`topology.col.${c.tier}`), stateText(c), ...c.risks.map((r) => t(`topology.risk.${r}`))].join(", ");
          for (const [a, v] of [["tabindex", "0"], ["role", "button"], ["aria-label", label], ["data-id", c.id]]) g.setAttribute(a, v);
          g.addEventListener("click", () => pick(c.id));
          g.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(c.id); } });
        }
        g.append(svg("title", {}, c ? c.name : n.vol || n.top));
        front.append(g);
      });
    });
    const line = (a, b, cls, tip, text = "") => {
      const p = at[a], q = at[b];
      if (!p || !q || p.x === q.x) return;
      const x1 = p.x + W, y1 = p.y + H / 2, x2 = q.x, y2 = q.y + H / 2, m = Math.min(GX, x2 - x1) / 2;
      // 칸을 건너뛰는 선은 가운데 상자를 가리지 않게 맨 위로 돌아간다
      const far = x2 - x1 > GX + 1, up = HEAD - (cls === "vol" ? 14 : 7);
      const d = far ? `M${x1} ${y1}C${x1 + m} ${y1} ${x1 + m / 2} ${up} ${x1 + m * 1.6} ${up}L${x2 - m * 1.6} ${up}C${x2 - m / 2} ${up} ${x2 - m} ${y2} ${x2} ${y2}` : `M${x1} ${y1}C${x1 + m} ${y1} ${x2 - m} ${y2} ${x2} ${y2}`;
      back.append(svg("path", { d, class: `edge ${cls}` }, svg("title", {}, tip)));
      if (text) back.append(svg("text", { x: x1 + GX / 2, y: far ? y1 + 18 : (y1 + y2) / 2 - 6, "text-anchor": "middle", class: "topo-sub" }, text));
    };
    for (const n of open) for (const sc of new Set(n.ports.map((p) => p.scope))) {
      const ps = n.ports.filter((p) => p.scope === sc).map((p) => p.public);
      line(`u:${sc}`, n.id, n.state === "running" ? "port" : "port off", t("topology.port", { port: ps.join(", ") }), cut([...new Set(ps)].join(","), 9));
    }
    for (const l of data.links) if (ids.has(l.from) && ids.has(l.to)) line(l.from, l.to, "net", t("topology.via", { net: l.networks.join(", ") }));
    for (const n of nodes) for (const v of n.volumes) line(n.id, `v:${v}`, "vol", t("topology.stores"));
    s.append(back, front);
    const byId = (i) => data.containers.find((c) => c.id === i);
    const inner = data.links.filter((l) => ids.has(l.from) && ids.has(l.to));
    return el("section", { class: "card spaced" }, el("h2", {}, title || t("topology.alone")), el("div", { class: "topo-wrap", tabindex: "0" }, s),
      inner.length ? el("details", {}, el("summary", {}, t("topology.list")), el("table", { class: "data-table" }, el("tbody", {}, inner.map((l) => el("tr", {}, el("td", {}, byId(l.from).name), el("td", {}, "↔"), el("td", {}, byId(l.to).name), el("td", { class: "muted" }, l.networks.map((n) => `${n}${data.networks.some((x) => x.name === n && x.internal) ? ` (${t("topology.internal")})` : ""}`).join(", "))))))) : null);
  }

  function pick(id) { picked = id; closeLogs(); render(); showPanel(true); }
  function closeLogs() { if (logs) logs.close(); logs = null; }
  function showPanel(focus = false) {
    const c = data.containers.find((x) => x.id === picked);
    if (!c) { closeLogs(); panel.replaceChildren(); return; }
    const near = data.links.filter((l) => l.from === c.id || l.to === c.id).map((l) => data.containers.find((x) => x.id === (l.from === c.id ? l.to : l.from)).name);
    const out = panel.querySelector("pre.job-log") && logs ? panel.querySelector("pre.job-log") : el("pre", { class: "job-log hidden" });
    const act = (op, cls = "") => button(t(`containers.op.${op}`), async () => {
      if (op !== "start" && !await confirmSimple(`${c.name}: ${t(`containers.op.${op}`)}`, t("topology.stop_note"), t(`containers.op.${op}`), op === "stop")) return;
      await send(`/api/containers/${c.id}/${op}`, "POST", {});
      await load();
    }, cls);
    const row = (k, v) => v && v.length ? [el("dt", {}, t(`topology.f.${k}`)), el("dd", {}, v)] : [];
    const h = el("h2", { tabindex: "-1" }, c.name, " ", chip(stateText(c), { good: "good", bad: "danger", wait: "warn", off: "" }[kind(c)]));
    panel.replaceChildren(el("section", { class: "card spaced" }, h, c.risks.map((r) => el("p", { class: "warn-text" }, "⚠ ", t(`topology.risk.${r}`))),
      el("dl", { class: "kv" }, row("role", t(`topology.col.${c.tier}`) + (c.guessed ? ` (${t("topology.guessed_help")})` : "")), row("image", c.image),
        row("ports", c.ports.map((p) => `${p.public} → ${p.private} (${t(`topology.user.${p.scope}`)})`).join(", ")), row("near", near.join(", ")), row("networks", c.networks.join(", ")), row("volumes", c.volumes.join(", "))),
      el("div", { class: "toolbar spaced-top" }, c.state === "running" ? [act("restart"), act("stop")] : ["exited", "created"].includes(c.state) ? act("start", "primary") : null,
        button(t("problems.show_log"), () => {
          closeLogs();
          out.textContent = "";
          out.classList.remove("hidden");
          logs = new EventSource(`/api/containers/${c.id}/logs?tail=100`);
          logs.onmessage = (e) => {
            const ev = JSON.parse(e.data);
            if (ev.line != null) { out.append(`${ev.line}\n`); while (out.childNodes.length > 1000) out.firstChild.remove(); out.scrollTop = out.scrollHeight; }
            if (ev.event === "closed" || ev.event === "end" || ev.code) { if (ev.error) out.append(ev.error); closeLogs(); }
          };
        }, ""), button(t("common.close"), () => { picked = null; closeLogs(); render(); panel.replaceChildren(); }, "")), out));
    if (focus) { h.focus({ preventScroll: true }); panel.scrollIntoView({ block: "nearest" }); }
  }

  function render() {
    const focus = document.activeElement?.dataset?.id, scroll = [...maps.querySelectorAll(".topo-wrap")].map((x) => x.scrollLeft), opened = [...maps.querySelectorAll("details")].map((x) => x.open);
    const stacks = [...new Set(data.containers.map((c) => c.stack).filter(Boolean))].sort();
    const alone = data.containers.filter((c) => !c.stack);
    maps.replaceChildren(...(data.containers.length ? [...stacks.map((s) => draw(s, data.containers.filter((c) => c.stack === s))), ...(alone.length ? [draw("", alone)] : [])]
      : [el("section", { class: "card" }, el("p", {}, t("topology.empty")), el("a", { class: "btn primary", href: "/compose" }, t("module.compose.name")))]));
    if (data.hidden) maps.append(el("p", { class: "muted" }, t("topology.hidden", { n: data.hidden })));
    maps.querySelectorAll(".topo-wrap").forEach((x, i) => { x.scrollLeft = scroll[i] || 0; });
    maps.querySelectorAll("details").forEach((x, i) => { x.open = !!opened[i]; });
    if (focus) maps.querySelector(`[data-id="${focus}"]`)?.focus({ preventScroll: true });
  }
  async function load() {
    if (busy) return;
    busy = true;
    try {
      const d = (await getJSON("/api/topology")).data, now = JSON.stringify(d);
      if (now !== last) { last = now; data = d; render(); if (picked) showPanel(); }
    } finally { busy = false; }
  }
  box.replaceChildren(el("p", { class: "muted small" }, t("topology.legend")), maps, panel);
  document.getElementById("refresh").addEventListener("click", () => load().catch(showError));
  setInterval(() => { if (!document.hidden) load().catch(() => {}); }, 3000);   // 잠깐 끊긴 것은 다음에 다시 읽는다
  document.addEventListener("visibilitychange", () => { if (!document.hidden) load().catch(() => {}); });
  let wait = null;
  window.addEventListener("resize", () => { clearTimeout(wait); wait = setTimeout(() => { if (data) render(); }, 200); });
  window.addEventListener("pagehide", closeLogs);
  load().catch(showError);
})();
