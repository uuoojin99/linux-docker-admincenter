"use strict";
// 모니터링: 알림 → 지금 값 → 그래프 → 최근 이벤트. 10초마다 새로 읽는다 (화면이 가려져 있으면 쉰다).
(() => {
  const { t, el, chip, fmt, fmtTime, button, getJSON, send, showError } = window.DAC;
  const box = document.getElementById("monitor");
  const NS = "http://www.w3.org/2000/svg";
  const svg = (tag, attrs = {}, ...kids) => { const n = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v); n.append(...kids); return n; };
  const rate = (v) => v == null ? "-" : `${fmt.bytes(v)}/s`, pct = (v) => v == null ? "-" : `${v > 0 && v < 10 ? v.toFixed(1) : Math.round(v)}%`;
  const label = (n) => n === "" ? t("monitor.server") : n === "@dac" ? t("monitor.self") : n;
  let period = "hour", target = "", series = null;
  const alerts = el("div", {}), charts = el("div", { class: "chart-grid" }), table = el("div", {}), events = el("div", {}), note = el("p", { class: "muted small", role: "status" });
  const pick = el("select", { id: "m-target" });
  pick.addEventListener("change", () => { target = pick.value; loadPoints().catch(showError); });
  const seg = el("div", { class: "seg", role: "group", "aria-label": t("monitor.period") }, ["hour", "day", "week", "quarter"].map((p) => {
    const b = el("button", { type: "button", class: "seg-item", "data-p": p }, t(`monitor.period.${p}`));
    b.addEventListener("click", () => { period = p; loadPoints().catch(showError); });
    return b;
  }));

  // ---------- 그래프 하나 = 값 하나. 값이 없는 때는 선을 잇지 않는다
  const nice = (v) => { if (!(v > 0)) return 1; const p = 10 ** Math.floor(Math.log10(v)); return [1, 2, 2.5, 5, 10].find((x) => x * p >= v) * p; };
  function top(max, unit) {
    if (unit === "pct") return Math.min(100, Math.max(5, nice(max)));
    let k = 1;   // 바이트는 1024 단위로 눈금을 맞춘다
    while (max / k >= 1024) k *= 1024;
    return nice(max / k) * k;
  }
  const when = (ts, full = false) => new Date(ts * 1000).toLocaleString(document.documentElement.lang === "ko" ? "ko-KR" : "en-US",
    full ? { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false } : period === "hour" || period === "day" ? { hour: "2-digit", minute: "2-digit", hour12: false } : { month: "numeric", day: "numeric" });

  function chart(title, col, unit) {
    const d = series, show = unit === "pct" ? pct : unit === "rate" ? rate : fmt.bytes;
    const pts = d.points.map((r) => [r[0], r[col]]).filter((p) => p[1] != null);
    const card = el("section", { class: "card chart" }, el("div", { class: "chart-head" }, el("h3", {}, title), el("span", { class: "chart-now" }, pts.length ? show(pts[pts.length - 1][1]) : "")));
    if (!pts.length) { card.append(el("p", { class: "muted" }, t("monitor.no_data"))); return card; }
    const area = el("div", { class: "chart-area" });
    card.append(area);
    const W = Math.max(240, (charts.clientWidth || 600) / (charts.clientWidth > 700 ? 2 : 1) - 60), H = 150, L = 62, B = 20, T = 8;
    const max = top(Math.max(...pts.map((p) => p[1])), unit);
    const x = (ts) => L + (W - L - 6) * (ts - d.from) / (d.to - d.from), y = (v) => T + (H - T - B) * (1 - v / max);
    const s = svg("svg", { width: W, height: H, viewBox: `0 0 ${W} ${H}`, role: "img", tabindex: "0", "aria-label": t("monitor.chart_label", { title, min: show(Math.min(...pts.map((p) => p[1]))), max: show(Math.max(...pts.map((p) => p[1]))), now: show(pts[pts.length - 1][1]) }) });
    for (const f of [0, 0.5, 1]) {
      s.append(svg("line", { class: "grid", x1: L, x2: W - 6, y1: y(max * f), y2: y(max * f) }), svg("text", { x: L - 6, y: y(max * f) + 4, "text-anchor": "end" }, show(max * f)));
    }
    for (let i = 0; i <= 3; i++) {
      const ts = d.from + (d.to - d.from) * i / 3;
      s.append(svg("text", { x: x(ts), y: H - 4, "text-anchor": i === 0 ? "start" : i === 3 ? "end" : "middle" }, when(ts)));
    }
    let path = "", prev = null;
    pts.forEach(([ts, v], i) => {
      const joined = prev && ts - prev <= d.step * 2.5, next = pts[i + 1] && pts[i + 1][0] - ts <= d.step * 2.5;
      path += `${joined ? "L" : "M"}${x(ts).toFixed(1)} ${y(v).toFixed(1)}`;
      if (!joined && !next) s.append(svg("circle", { class: "dot", cx: x(ts), cy: y(v), r: 2 }));   // 혼자 떨어진 값
      prev = ts;
    });
    const cross = svg("line", { class: "cross hidden", y1: T, y2: H - B }), dot = svg("circle", { class: "dot hidden", r: 4 });
    s.append(svg("path", { class: "line", d: path }), cross, dot);
    const tip = el("div", { class: "chart-tip", "aria-live": "polite" });
    let at = pts.length - 1;
    const point = (i) => {
      at = Math.max(0, Math.min(pts.length - 1, i));
      const [ts, v] = pts[at];
      for (const n of [cross, dot]) n.classList.remove("hidden");
      cross.setAttribute("x1", x(ts)); cross.setAttribute("x2", x(ts));
      dot.setAttribute("cx", x(ts)); dot.setAttribute("cy", y(v));
      tip.replaceChildren(el("b", {}, show(v)), ` ${when(ts, true)}`);
    };
    const clear = () => { cross.classList.add("hidden"); dot.classList.add("hidden"); tip.replaceChildren(); };
    s.addEventListener("pointermove", (e) => {
      const ts = d.from + (e.offsetX - L) / (W - L - 6) * (d.to - d.from);
      let best = 0;
      pts.forEach((p, i) => { if (Math.abs(p[0] - ts) < Math.abs(pts[best][0] - ts)) best = i; });
      point(best);
    });
    s.addEventListener("pointerleave", clear);
    s.addEventListener("blur", clear);
    s.addEventListener("keydown", (e) => { const m = { ArrowLeft: -1, ArrowRight: 1 }[e.key]; if (m) { e.preventDefault(); point(at + m); } });
    area.append(s, tip);
    return card;
  }
  function draw() {
    if (!series || charts.contains(document.activeElement) || charts.matches(":hover")) return;   // 보고 있는 값을 지우지 않는다
    const list = [["cpu", 1, "pct"], ["mem", 2, "bytes"], ...(target === "" ? [["disk", 5, "pct"]] : [["rx", 3, "rate"], ["tx", 4, "rate"]])];
    charts.replaceChildren(...list.map(([k, c, u]) => chart(t(`monitor.${k}`), c, u)));
  }

  async function loadPoints() {
    seg.querySelectorAll("button").forEach((b) => { const on = b.dataset.p === period; b.classList.toggle("on", on); b.setAttribute("aria-pressed", String(on)); });
    const want = [target, period].join("|");
    const d = (await getJSON(`/api/monitor/points?name=${encodeURIComponent(target)}&period=${period}`)).data;
    if (want !== [target, period].join("|")) return;   // 그사이 다른 것을 골랐다
    series = d;
    note.textContent = d.collected < 6 ? t("monitor.just_started") : period === "week" || period === "quarter" ? t("monitor.averaged") : "";
    draw();
  }

  function alertCard(a) {
    return el("section", { class: `card notice alert-${a.ended ? "old" : "on"}` }, el("h2", {}, a.name ? `${a.name}: ` : "", t(`alert.${a.code}.title`), " ",
      a.ended ? chip(t("alert.ended"), "good") : chip(t(a.acked ? "alert.acked" : "alert.active"), a.acked ? "" : "danger")),
    a.ended ? null : el("p", {}, t(`alert.${a.code}.body`)), el("p", { class: "muted small" }, t(a.ended ? "alert.from_to" : "alert.since", { from: fmtTime(a.started), to: fmtTime(a.ended) })),
    a.ended ? null : el("div", { class: "toolbar" }, el("a", { class: "btn primary", href: { disk: "/cleanup", docker_down: "/", backup_failed: "/backups", backup_late: "/backups" }[a.code] || "/problems" }, t({ disk: "module.cleanup.name", docker_down: "module.services.name", backup_failed: "problems.open_backup", backup_late: "problems.open_backup" }[a.code] || "module.problems.name")),
      a.acked ? null : button(t("alert.ack"), async () => { await send("/api/alerts/ack", "POST", { id: a.id }); await loadNow(); window.DAC.alertBadge(); }, "")));
  }

  async function loadNow() {
    const d = (await getJSON("/api/monitor")).data;
    const on = d.alerts.filter((a) => !a.ended), old = d.alerts.filter((a) => a.ended);
    alerts.replaceChildren(...(on.length ? on.map(alertCard) : [el("p", { class: "ok-line" }, chip("✓", "good"), " ", t("alert.none"))]), ...[d.late ? el("p", { class: "error" }, t("monitor.late")) : null,
      old.length ? el("details", { class: "card" }, el("summary", {}, t("alert.old", { n: old.length })), old.map(alertCard)) : null].filter(Boolean));
    const names = ["", ...d.now.map((r) => r.name).filter((n) => n && n !== "@dac"), "@dac"];
    if (!names.includes(target)) names.push(target);
    if (names.join("|") !== [...pick.options].map((o) => o.value).join("|")) { pick.replaceChildren(...names.map((n) => el("option", { value: n }, label(n)))); pick.value = target; }
    const rows = d.now.filter((r) => r.name && r.name !== "@dac").sort((a, b) => (b.cpu || 0) - (a.cpu || 0));
    table.replaceChildren(el("section", { class: "card table-wrap" }, el("h2", {}, t("monitor.now")), rows.length ? el("table", { class: "data-table" },
      el("thead", {}, el("tr", {}, ["name", "cpu", "mem", "rx", "tx"].map((k) => el("th", {}, t(`monitor.${k}`))))),
      el("tbody", {}, rows.map((r) => el("tr", {}, el("td", {}, button(r.name, () => { target = pick.value = r.name; charts.scrollIntoView({ block: "center" }); return loadPoints(); }, "link-btn")), el("td", {}, pct(r.cpu)), el("td", {}, fmt.bytes(r.mem)), el("td", {}, rate(r.rx)), el("td", {}, rate(r.tx))))))
      : el("p", { class: "muted" }, t("monitor.none_running"))));
    events.replaceChildren(el("section", { class: "card table-wrap" }, el("h2", {}, t("monitor.events")), d.events.length ? el("table", { class: "data-table" }, el("tbody", {}, d.events.slice(0, 20).map((e) =>
      el("tr", {}, el("td", {}, fmtTime(e.ts)), el("td", {}, el("b", {}, e.name)), el("td", {}, t(`event.${e.action}`), e.action === "die" && ![0, 137, 143, null].includes(e.code) ? [" ", chip(t("event.exit", { code: e.code }), "danger")] : null)))))
      : el("p", { class: "muted" }, t("monitor.no_events"))));
  }
  const load = () => Promise.all([loadNow(), loadPoints()]).catch(showError);

  box.replaceChildren(alerts, el("div", { class: "toolbar spaced" }, el("label", { for: "m-target" }, t("monitor.target")), pick, seg), note, charts, table, events);
  document.getElementById("refresh").addEventListener("click", load);
  let wait = null;
  window.addEventListener("resize", () => { clearTimeout(wait); wait = setTimeout(draw, 200); });
  setInterval(() => { if (!document.hidden) load(); }, 10000);
  load();
})();
