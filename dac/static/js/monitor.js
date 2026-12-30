"use strict";
// 서버: 알림 → 지금 값 → 그래프 → 최근 이벤트. 10초마다 새로 읽는다 (화면이 가려져 있으면 쉰다).
(() => {
  const { t, el, chip, fmt, fmtTime, button, getJSON, send, showError, chart, pct, rate, link } = window.DAC;
  const box = document.getElementById("monitor");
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

  function draw() {
    if (!series || charts.contains(document.activeElement) || charts.matches(":hover")) return;   // 보고 있는 값을 지우지 않는다
    const list = [["cpu", 1, "pct"], ["mem", 2, "bytes"], ...(target === "" ? [["disk", 5, "pct"]] : [["rx", 3, "rate"], ["tx", 4, "rate"]])];
    const wide = charts.clientWidth || 600, w = wide / Math.max(1, Math.min(list.length, Math.floor((wide + 12) / 364))) - 60;
    charts.replaceChildren(...list.map(([k, c, u]) => chart(series, t(`monitor.${k}`), c, u, w)));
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
    a.ended ? null : el("div", { class: "toolbar" }, el("a", { class: "btn primary", href: { disk: link("/cleanup"), backup_failed: link("/backups"), backup_late: link("/backups") }[a.code] || "/" }, t({ disk: "module.cleanup.name", backup_failed: "module.backups.name", backup_late: "module.backups.name" }[a.code] || "nav.containers")),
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
