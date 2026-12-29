"use strict";
// 대시보드: 10초마다 새로 읽는다 (화면이 가려져 있으면 쉰다).
(() => {
  const { t, el, chip, fmt, getJSON, showError } = window.DAC;
  const box = document.getElementById("dashboard");

  const stat = (label, value, sub, percent = null) => el("div", { class: "stat" }, el("span", { class: "stat-label" }, label),
    el("span", { class: "stat-value" }, value), percent == null ? null : el("meter", { min: "0", max: "100", high: "85", value: String(percent), "aria-label": label }),
    el("span", { class: "stat-sub muted" }, sub));

  function render(d) {
    const h = d.host, mem = 100 * h.mem_used / h.mem_total, disk = 100 * h.disk_used / h.disk_total;
    const state = d.engine.running ? "running" : d.engine.reason === "not_found" ? "missing" : "stopped";
    box.replaceChildren(
      el("div", { class: "stat-grid" },
        stat(t("dashboard.engine"), t(`dashboard.engine.${state}`), d.engine.engine ? `Docker ${d.engine.engine}` : ""),
        stat(t("dashboard.containers"), `${d.counts.running} / ${d.counts.total}`, t("dashboard.containers_sub")),
        stat("CPU", fmt.pct(h.cpu), t("dashboard.cores", { n: h.cores }), h.cpu),
        stat(t("dashboard.memory"), fmt.pct(mem), `${fmt.bytes(h.mem_used)} / ${fmt.bytes(h.mem_total)}`, mem),
        stat(t("dashboard.disk"), fmt.pct(disk), `${fmt.bytes(h.disk_used)} / ${fmt.bytes(h.disk_total)}`, disk)),
      el("section", { class: "card spaced" }, el("h2", {}, t("dashboard.problems")),
        d.problems.length ? el("ul", {}, d.problems.map((p) => el("li", {}, el("b", {}, p.name), " ", chip(t(`containers.state.${p.why}`), "danger"))))
          : el("p", { class: "muted" }, t("dashboard.no_problems"))),
      el("section", { class: "card spaced" }, el("h2", {}, t("dashboard.open_ports")), el("p", { class: "muted small" }, t("dashboard.open_ports_help")),
        d.open_ports.length ? el("ul", {}, d.open_ports.map((p) => el("li", {}, el("b", {}, `${p.port}/${p.proto}`), ` ${p.name}`)))
          : el("p", { class: "muted" }, t("dashboard.no_open_ports"))));
  }
  const load = () => getJSON("/api/dashboard").then((r) => render(r.data)).catch(showError);
  document.getElementById("refresh").addEventListener("click", load);
  setInterval(() => { if (!document.hidden) load(); }, 10000);
  load();
})();
