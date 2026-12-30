"use strict";
// 도커 관리: 버전, 설정, 제거. 바꾸는 일은 모두 작업으로 실행하고 진행 상황을 보여 준다.
(() => {
  const { t, el, chip, getJSON, send, showError, form, confirmTyped, watchJob } = window.DAC;
  const box = document.getElementById("engine");
  const jobBox = document.getElementById("job");
  const short = (v) => v.replace(/^\d+:/, "").replace(/-.*/, "");
  const button = (label, fn, cls = "") => {
    const b = el("button", { type: "button", class: `btn ${cls}` }, label);
    b.addEventListener("click", () => fn().catch(showError));
    return b;
  };

  async function watch(job) {
    box.replaceChildren();   // 작업 중에는 다른 버튼을 숨긴다
    await watchJob(jobBox, job);
    await load();
  }
  const run = async (name, body) => watch((await send(`/api/engine/${name}`, "POST", body)).data);
  const running = (e) => el("p", {}, e.running.length ? t("engine.running", { n: e.running.length, names: e.running.join(", ") }) : t("engine.running_none"));

  function versionCard(e) {
    const newer = e.versions.slice(0, Math.max(0, e.versions.indexOf(e.current)));
    const parts = [el("h2", {}, t("engine.version_title")), el("p", {}, t("engine.current"), ": ", el("b", {}, short(e.current)))];
    if (e.held) parts.push(el("p", { class: "muted small" }, t("engine.held")));
    if (!newer.length) return el("section", { class: "card" }, ...parts, el("p", {}, t("engine.latest")));
    return el("section", { class: "card" }, ...parts, button(t("engine.upgrade"), async () => {
      const v = await form({ title: t("engine.upgrade_title"), submit: t("engine.upgrade"), danger: true,
        intro: el("div", {}, el("p", {}, t("engine.upgrade_body", { from: short(e.current), to: short(newer[0]) })), running(e)),
        fields: [{ name: "version", label: t("engine.choose"), type: "select", value: newer[0], options: newer.map((x) => ({ value: x, label: short(x) })) }] });
      if (v) await run("upgrade", { version: v.version });
    }, "primary"));
  }

  function configCard(e) {
    const c = e.config;
    if (!c) return el("section", { class: "card spaced" }, el("h2", {}, t("engine.config_title")), el("p", { class: "error" }, t("engine.config_unreadable")));
    const row = (k, v) => [el("dt", {}, t(k)), el("dd", {}, v ?? "-")];
    return el("section", { class: "card spaced" }, el("h2", {}, t("engine.config_title")),
      el("dl", { class: "kv" }, ...row("engine.live_restore", t(c.live_restore ? "common.yes" : "common.no")),
        ...row("engine.log_size", c.log_max_size), ...row("engine.log_files", c.log_max_file)),
      c.other_keys.length ? el("p", { class: "muted small" }, t("engine.other_keys", { names: c.other_keys.join(", ") })) : null,
      button(t("common.edit"), async () => {
        const sizes = [...new Set([c.log_max_size || "10m", "10m", "50m", "100m"])];
        const v = await form({ title: t("engine.config_title"), submit: t("common.apply"),
          intro: el("div", {}, el("p", {}, t("engine.config_confirm")), running(e)),
          fields: [{ name: "live_restore", label: t("engine.live_restore"), type: "checkbox", value: c.log_max_size ? c.live_restore : true, help: t("engine.live_restore_help") },
            { name: "log_max_size", label: t("engine.log_size"), type: "select", value: sizes[0], options: sizes.map((x) => ({ value: x })) },
            { name: "log_max_file", label: t("engine.log_files"), type: "number", value: c.log_max_file || 3, required: true, help: t("engine.log_help"), attrs: { min: "1", max: "100" } }] });
        if (v) await run("configure", { ...v, log_max_file: Number(v.log_max_file) });
      }));
  }

  const removeCard = (e) => el("section", { class: "card spaced" }, el("h2", {}, t("engine.remove_title")), el("p", {}, t("engine.remove_body")),
    button(t("engine.remove"), async () => {
      const v = await confirmTyped({ title: t("engine.remove_title"), expect: "docker", submit: t("engine.remove"),
        message: el("div", {}, el("p", { class: "warn-text" }, t("engine.remove_body")), running(e)) });
      if (v) await run("remove", { confirm: v.confirm });
    }, "danger"));

  // 도커 자체의 위험한 설정. 없으면 보이지 않는다
  function safety(list) {
    return list.length ? el("section", { class: "card spaced" }, el("h2", {}, t("security.engine")), el("ul", { class: "findings" }, list.map((f) => el("li", { class: "finding" },
      chip(t(`security.level.${f.level}`), f.level === "high" ? "danger" : "warn"), " ", el("b", {}, t(`security.${f.code}.title`)), f.detail.length ? el("span", { class: "muted" }, ` (${f.detail.join(", ")})`) : null, el("p", {}, t(`security.${f.code}.fix`)))))) : null;
  }

  async function load() {
    const e = (await getJSON("/api/engine")).data;
    if (e.job) return watch(e.job);
    const safeBox = el("div", {});
    if (e.current) getJSON("/api/engine/security").then((r) => safeBox.replaceChildren(safety(r.data.findings) ?? ""), () => {});   // 도커가 멈춰 있으면 점검할 수 없다
    box.replaceChildren(...(e.current ? [versionCard(e), configCard(e), safeBox, removeCard(e)]
      : [el("section", { class: "card" }, el("p", {}, t("engine.not_installed")), el("a", { class: "btn primary", href: "/" }, t("nav.containers")))]));
    return null;
  }

  document.getElementById("refresh").addEventListener("click", () => load().catch(showError));
  load().catch(showError);
})();
