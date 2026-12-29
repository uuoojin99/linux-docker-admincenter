"use strict";
// 내 서비스: 준비되지 않았으면 이유와 다음에 할 일을, 준비됐으면 서비스 목록을 보여 준다.
(() => {
  const { t, el, chip, getJSON, showError } = window.DAC;
  const box = document.getElementById("services");
  const KIND = { running: "good", stopped: "", partial: "warn" };

  function notice(key, detail = null) {
    const again = el("button", { type: "button", class: "btn primary" }, t("services.retry"));
    again.addEventListener("click", () => load());
    return el("section", { class: "card" }, el("h2", {}, t(`services.${key}.title`)), el("p", {}, t(`services.${key}.body`)),
      detail ? el("pre", {}, detail) : null, again);
  }

  function table(rows) {
    return el("section", { class: "card table-wrap" }, el("table", { class: "data-table" },
      el("thead", {}, el("tr", {}, ["name", "state", "made_by"].map((k) => el("th", {}, t(`services.col.${k}`))))),
      el("tbody", {}, rows.map((s) => el("tr", {}, el("td", {}, el("b", {}, s.name)),
        el("td", {}, chip(t(`services.state.${s.state}`, s), KIND[s.state])),
        el("td", {}, t(s.managed ? "services.managed" : "services.external")))))),
      rows.some((s) => !s.managed) ? el("p", { class: "muted small" }, t("services.external_help")) : null);
  }

  async function load() {
    try {
      const d = (await getJSON("/api/services")).data;
      box.replaceChildren(d.state !== "ready" ? notice(d.state, d.error) : d.services.length ? table(d.services) : notice("empty"));
    } catch (err) { showError(err); }
  }

  document.getElementById("refresh").addEventListener("click", load);
  load();
})();
