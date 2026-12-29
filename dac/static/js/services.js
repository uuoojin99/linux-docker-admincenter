"use strict";
// 내 서비스: 준비되지 않았으면 이유와 다음에 할 일을, 준비됐으면 서비스 목록을 보여 준다.
(() => {
  const { t, el, chip, getJSON, send, showError, confirmSimple, watchJob } = window.DAC;
  const box = document.getElementById("services");
  const KIND = { running: "good", stopped: "", partial: "warn" };

  // 도커가 없거나 멈췄으면 이 화면에서 바로 고친다. 이미 진행 중인 작업이 있으면 이어서 보여 준다.
  async function fix(kind) {
    const e = (await getJSON("/api/engine")).data;
    if (e.job) return watch(e.job);
    let body = {};
    if (kind === "install") {
      if (!e.supported) { box.replaceChildren(notice("unsupported")); return null; }
      if (e.conflicts.length && !await confirmSimple(t("engine.conflicts_title"), t("engine.conflicts_body", { names: e.conflicts.join(", ") }),
        t("engine.conflicts_ok"), true)) return null;
      body = { version: null, remove_conflicts: e.conflicts };
    }
    return watch((await send(`/api/engine/${kind}`, "POST", body)).data);
  }
  const watch = (job) => watchJob(box, job, (j) => {
    if (j.state === "success") return new Promise((r) => setTimeout(r, 1200)).then(load);
    const b = el("button", { type: "button", class: "btn primary" }, t("services.retry"));
    b.addEventListener("click", load);
    box.firstChild.append(b);
    return null;
  });

  function notice(key, detail = null) {
    const kind = { docker_missing: "install", docker_stopped: "start" }[key];
    const act = kind && el("button", { type: "button", class: "btn primary" }, t(`services.${key}.button`));
    if (act) act.addEventListener("click", () => { act.disabled = true; fix(kind).catch(showError).finally(() => { act.disabled = false; }); });
    const again = el("button", { type: "button", class: act ? "btn" : "btn primary" }, t("services.retry"));
    again.addEventListener("click", () => load());
    return el("section", { class: "card" }, el("h2", {}, t(`services.${key}.title`)), el("p", {}, t(`services.${key}.body`)),
      detail ? el("pre", {}, detail) : null, el("div", { class: "toolbar" }, act, again));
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
      if (d.state === "docker_missing" || d.state === "docker_stopped") {   // 설치·업그레이드가 진행 중이면 이어서 보여 준다
        const e = (await getJSON("/api/engine")).data;
        if (e.job) { await watch(e.job); return; }
      }
      box.replaceChildren(d.state !== "ready" ? notice(d.state, d.error) : d.services.length ? table(d.services) : notice("empty"));
    } catch (err) { showError(err); }
  }

  document.getElementById("refresh").addEventListener("click", load);
  load();
})();
