"use strict";
// 내 서비스: 준비되지 않았으면 이유와 다음에 할 일을, 준비됐으면 서비스 목록을 보여 준다.
(() => {
  const { t, el, chip, getJSON, send, showError, confirmSimple, confirmTyped, form, button, secretBox, uploadBox, watchJob } = window.DAC;
  const box = document.getElementById("services");
  const KIND = { running: "good", stopped: "", partial: "warn", starting: "", creating: "", unhealthy: "danger", failed: "danger" };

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
    box.firstChild.append(b, " ", el("a", { class: "btn", href: "/problems" }, t("module.problems.name")));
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
    return el("section", { class: "card table-wrap spaced" }, el("h2", {}, t("services.others")), el("table", { class: "data-table" },
      el("thead", {}, el("tr", {}, ["name", "state"].map((k) => el("th", {}, t(`services.col.${k}`))))),
      el("tbody", {}, rows.map((s) => el("tr", {}, el("td", {}, el("b", {}, s.name)),
        el("td", {}, chip(t(`services.state.${s.state}`, s), KIND[s.state])))))),
      el("p", { class: "muted small" }, t("services.external_help")));
  }

  // DAC 로 만든 서비스: 주소, 상태, 다음에 할 수 있는 일
  function card(s) {
    const run = async (op, body = {}) => watch((await send(`/api/stacks/${op}`, "POST", { name: s.name, ...body })).data);
    const up = ["running", "starting", "unhealthy", "partial"].includes(s.state);
    return el("section", { class: "card svc-card" }, el("div", {}, el("h2", {}, s.name, " ", chip(t(`services.state.${s.state}`), KIND[s.state])),
      el("p", {}, t(`template.${s.template}.name`), " · ", t(`create.who.${s.exposure}`)), up && s.address ? el("p", { class: "muted" }, s.address) : null),
      el("div", { class: "row-actions" },
        up && s.web ? el("a", { class: "btn primary", href: s.address, target: "_blank", rel: "noopener noreferrer" }, t("services.open")) : null,
        s.state === "stopped" || s.state === "partial" ? button(t("containers.op.start"), () => run("start"), "primary") : null,
        s.state === "unhealthy" ? button(t("containers.op.restart"), () => run("restart"), "primary") : null,
        s.login && s.state !== "failed" ? button(t("services.login"), () => form({ title: s.name, intro: el("div", {}, el("p", {}, s.address), secretBox(s.name)), fields: [], submit: t("common.close"), noCancel: true }), "") : null,
        up ? button(t("containers.op.stop"), async () => { if (await confirmSimple(t("services.stop_title", { name: s.name }), t("services.stop_body"), t("containers.op.stop"), true)) await run("stop"); }, "") : null,
        s.update ? button(t("services.update"), async () => { if (await confirmSimple(t("services.update_title", { name: s.name }), t("services.update_body"), t("services.update"))) await run("update", { source: null }); }, "") : null,
        s.upload && s.state !== "failed" && s.state !== "creating" ? button(t("services.replace"), () => replace(s), "") : null,
        s.kind === "custom" && s.state !== "creating" ? el("a", { class: "btn", href: `/compose?edit=${encodeURIComponent(s.name)}` }, t("services.edit")) : null,
        s.state === "unhealthy" || s.state === "partial" || s.state === "failed" ? el("a", { class: "btn", href: "/problems" }, t("module.problems.name")) : null,
        s.state !== "creating" ? button(t("common.delete"), async () => {
          const v = await confirmTyped({ title: t("services.remove_title", { name: s.name }), message: t("services.remove_body"), expect: s.name,
            extra: s.has_data ? [{ name: "with_data", label: t("services.remove_data"), type: "checkbox", help: t("services.remove_data_help") }] : [] });
          if (v) await run("remove", { confirm: v.confirm, with_data: !!v.with_data || !s.has_data });
        }, "danger") : null));
  }
  function replace(s) {
    box.replaceChildren(el("h2", {}, t("services.replace_title", { name: s.name })), el("p", {}, t("services.update_body")),
      uploadBox([s.upload], async (source) => watch((await send("/api/stacks/update", "POST", { name: s.name, source })).data)),
      el("div", { class: "toolbar spaced-top" }, button(t("create.back"), load, "")));
  }
  const createButton = () => el("a", { class: "btn primary big", href: "/create" }, `+ ${t("module.create.name")}`);

  function ready(d) {
    const list = d.stacks.map(card);
    if (!d.stacks.length) return [el("section", { class: "card" }, el("h2", {}, t("services.empty.title")), el("p", {}, t("services.empty.body")), createButton()), d.services.length ? table(d.services) : null];
    return [el("div", { class: "toolbar" }, createButton()), ...list, d.services.length ? table(d.services) : null];
  }

  async function load() {
    try {
      const d = (await getJSON("/api/services")).data;
      if (d.state === "docker_missing" || d.state === "docker_stopped" || d.stacks.some((s) => s.state === "creating")) {   // 설치·업그레이드가 진행 중이면 이어서 보여 준다
        const e = (await getJSON("/api/engine")).data;
        if (e.job) { await watch(e.job); return; }
      }
      box.replaceChildren(...(d.state !== "ready" ? [notice(d.state, d.error)] : ready(d)).filter(Boolean));
    } catch (err) { showError(err); }
  }

  document.getElementById("refresh").addEventListener("click", load);
  load();
})();
