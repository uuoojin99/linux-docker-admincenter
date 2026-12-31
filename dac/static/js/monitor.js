"use strict";
// 서버: 알림 → 지금 값 → 그래프 → 최근 이벤트. 10초마다 새로 읽는다 (화면이 가려져 있으면 쉰다).
(() => {
  const { t, el, table: tbl, chip, fmt, fmtTime, button, getJSON, send, showError, chart, pct, rate, link } = window.DAC;
  const box = document.getElementById("monitor"), SERVER = new URLSearchParams(location.search).get("server") || "local";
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
    charts.replaceChildren(...list.map(([k, c, u]) => chart(series, t(`monitor.${k}`), c, u, w, k === "mem" ? series.limit : null)));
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

  const STACK = ["failed", "missing", "address_changed", "no_lan"], OWN = ["disk", "docker_down", "backup_failed", "backup_late"];
  // 묶음의 문제와 위험한 설정은 첫 화면과 같은 문구를 쓴다
  const say = (code, part) => { const k = `alert.${code}.${part}`, v = t(k); return v !== k ? v : t(part === "title" ? `problem.${code}` : `problem.${code}.body`); };
  const go = (a) => OWN.includes(a.code) ? { disk: link("/cleanup"), docker_down: "/" }[a.code] || link("/backups") : `/#${STACK.includes(a.code) ? "stack:" : ""}${SERVER}/${encodeURIComponent(a.name)}`;
  const mark = (a) => a.ended ? null : el("i", { class: `st ${a.level}`, "aria-hidden": "true" }, a.level === "bad" ? "✕" : "!");
  function alertCard(a) {
    const known = t(`alert.${a.code}.title`) !== `alert.${a.code}.title` || STACK.includes(a.code);   // 위험한 설정은 늘 있는 것이라 '확인했음'이 없다
    return el("section", { class: `card alert ${a.ended ? "" : a.level}` }, el("h2", {}, mark(a), " ", a.name ? `${a.name}: ` : "", say(a.code, "title"), " ",
      a.ended ? chip(t("alert.ended"), "good") : chip(t(a.acked ? "alert.acked" : "alert.active"), a.acked ? "" : a.level === "bad" ? "danger" : "warn")),
    a.ended ? null : el("p", {}, say(a.code, "body")), el("p", { class: "muted small" }, t(a.ended ? "alert.from_to" : "alert.since", { from: fmtTime(a.started), to: fmtTime(a.ended) })),
    a.ended ? null : el("div", { class: "toolbar" }, el("a", { class: "btn primary", href: go(a) }, t({ disk: "module.cleanup.name", backup_failed: "module.backups.name", backup_late: "module.backups.name" }[a.code] || "nav.containers")),
      a.acked || !known ? null : button(t("alert.ack"), async () => { await send("/api/alerts/ack", "POST", { id: a.id }); await loadNow(); window.DAC.alertBadge(); }, "")));
  }

  async function loadNow() {
    const d = (await getJSON("/api/monitor")).data;
    const on = d.alerts.filter((a) => !a.ended), old = d.alerts.filter((a) => a.ended);
    const part = (level) => { const of = on.filter((a) => a.level === level); return of.length ? [el("h2", { class: "alert-h" }, t(`alert.${level}_n`, { n: of.length })), ...of.map(alertCard)] : []; };
    alerts.replaceChildren(...(on.length ? [...part("bad"), ...part("warn")] : [el("p", { class: "ok-line" }, chip("✓", "good"), " ", t("alert.none"))]), ...[d.late ? el("p", { class: "error" }, t("monitor.late")) : null,
      old.length ? el("details", { class: "card" }, el("summary", {}, t("alert.old", { n: old.length })), old.map(alertCard)) : null].filter(Boolean));
    const names = ["", ...d.now.map((r) => r.name).filter((n) => n && n !== "@dac"), "@dac"];
    if (!names.includes(target)) names.push(target);
    if (names.join("|") !== [...pick.options].map((o) => o.value).join("|")) { pick.replaceChildren(...names.map((n) => el("option", { value: n }, label(n)))); pick.value = target; }
    const rows = d.now.filter((r) => r.name && r.name !== "@dac").sort((a, b) => (b.cpu || 0) - (a.cpu || 0));
    table.replaceChildren(el("section", { class: "card table-wrap" }, el("h2", {}, t("monitor.now")), rows.length ? tbl(["name", "cpu", "mem", "rx", "tx"].map((k) => t(`monitor.${k}`)),
      rows.map((r) => el("tr", {}, el("td", {}, button(r.name, () => { target = pick.value = r.name; charts.scrollIntoView({ block: "center" }); return loadPoints(); }, "link-btn")), el("td", {}, pct(r.cpu)), el("td", {}, fmt.bytes(r.mem)), el("td", {}, rate(r.rx)), el("td", {}, rate(r.tx)))))
      : el("p", { class: "muted" }, t("monitor.none_running"))));
    events.replaceChildren(el("section", { class: "card table-wrap" }, el("h2", {}, t("monitor.events")), d.events.length ? tbl([], d.events.slice(0, 20).map((e) =>
      el("tr", {}, el("td", {}, fmtTime(e.ts)), el("td", {}, el("b", {}, e.name)), el("td", {}, t(`event.${e.action}`), e.action === "die" && ![0, 137, 143, null].includes(e.code) ? [" ", chip(t("event.exit", { code: e.code }), "danger")] : null))))
      : el("p", { class: "muted" }, t("monitor.no_events"))));
  }
  const load = () => Promise.all([loadNow(), loadPoints()]).catch(showError);

  // 새 버전 확인: 하루 한 번 이미지 저장소에 묻는다. 예전 버전의 노드에는 없다
  const auto = el("section", { class: "card", hidden: "" }), sw = el("input", { type: "checkbox", id: "auto-update" }), told = el("p", { class: "muted small", role: "status" });
  auto.append(el("h2", {}, t("up.auto")), el("label", { class: "chk", for: "auto-update" }, sw, t("up.auto_on")), el("p", { class: "muted small" }, t("up.auto_help")), told);
  async function loadAuto() {
    let d;
    try { d = (await getJSON("/api/updates")).data; } catch { return; }
    auto.hidden = false; sw.checked = d.enabled;
    told.textContent = !d.enabled ? "" : [d.checked ? t("up.checked", { time: fmtTime(d.checked) }) : t("up.not_yet"), d.failed ? t("up.failed", { n: d.failed }) : ""].filter(Boolean).join(" ");
  }
  sw.addEventListener("change", async () => { sw.disabled = true; try { await send("/api/updates", "POST", { enabled: sw.checked }); } catch (err) { showError(err); } finally { sw.disabled = false; await loadAuto(); sw.focus(); } });
  loadAuto();

  // 밖으로 보내는 알림: 이 서버와 연결한 모든 서버의 것을 한곳으로. 저장한 주소는 다시 보여 주지 않는다
  const out = el("section", { class: "card" }), said = el("p", { class: "small", role: "status" });
  function drawNotify(d) {
    const kind = el("select", { id: "nt-kind" }, ["slack", "discord", "json"].map((k) => el("option", { value: k }, t(`notify.kind.${k}`)))), url = el("input", { id: "nt-url", type: "password", autocomplete: "off", spellcheck: "false", placeholder: d.on ? d.url : "https://" });
    kind.value = d.kind || "slack";
    const run = (path, done) => async () => {
      said.className = "small"; said.textContent = t("common.loading");
      try { const r = (await send(`/api/notify${path}`, "POST", { kind: kind.value, url: url.value.trim() })).data; if (path !== "/test") drawNotify(r); said.textContent = done; } catch (err) { said.className = "small error"; said.textContent = err.message + (err.detail && err.code === "notify_refused" ? ` (HTTP ${err.detail})` : ""); }
    };
    out.replaceChildren(el("h2", {}, t("notify.title"), " ", chip(t(d.on ? "notify.on" : "notify.off"), d.on ? "good" : "muted-chip")), el("p", { class: "muted small" }, t("notify.help")),
      el("div", { class: "nt" }, el("div", { class: "f" }, el("label", { for: kind.id }, t("notify.kind")), kind), el("div", { class: "f" }, el("label", { for: url.id }, t("notify.url")), url)),
      el("div", { class: "toolbar" }, button(t("common.save"), run("", t("notify.saved")), "primary"), button(t("notify.test"), run("/test", t("notify.tested")), ""), d.on ? button(t("notify.remove"), run("/remove", t("notify.removed")), "") : null),
      d.failed ? el("p", { class: "error small" }, `✕ ${t("notify.failed", { time: fmtTime(d.failed.at) })} ${t(`broker.${d.failed.code}`)}`) : d.sent ? el("p", { class: "muted small" }, t("notify.last", { time: fmtTime(d.sent) })) : "", said);
  }
  getJSON("/api/notify").then((r) => drawNotify(r.data), () => {});

  box.replaceChildren(alerts, el("div", { class: "toolbar spaced" }, el("label", { for: "m-target" }, t("monitor.target")), pick, seg), note, charts, table, events, out, auto);
  document.getElementById("refresh").addEventListener("click", load);
  let wait = null;
  window.addEventListener("resize", () => { clearTimeout(wait); wait = setTimeout(draw, 200); });
  setInterval(() => { if (!document.hidden) load(); }, 10000);
  load();
})();
