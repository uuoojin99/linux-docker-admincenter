"use strict";
// 문제 해결: 문제마다 원인과 고치는 버튼 하나. 모르는 것은 기록 원문을 보여 준다.
(() => {
  const { t, el, button, getJSON, send, showError, watchJob } = window.DAC;
  const box = document.getElementById("problems");
  const again = () => el("div", { class: "toolbar spaced-top" }, button(t("problems.again"), load, "primary"));
  async function fix(p) {
    const j = await watchJob(box, (await send(`/api/stacks/${p.fix}`, "POST", { name: p.name })).data);
    if (j.state === "success") { await load(); return; }
    box.append(await log(p.name), again());
  }
  async function log(name) {
    const d = (await getJSON(`/api/stacks/${encodeURIComponent(name)}/log`)).data;
    return el("section", { class: "card spaced" }, el("h2", {}, t("problems.log", { name })), d.length ? d.map((c) => el("div", {}, el("h3", {}, c.container), el("pre", { class: "job-log" }, c.lines.join("\n") || t("problems.log_empty")))) : el("p", { class: "muted" }, t("problems.log_none")));
  }
  function card(p) {
    const area = el("div", {});
    return el("section", { class: "card spaced" }, el("h2", {}, p.name ? `${p.name}: ` : "", t(`problems.${p.code}.title`)), el("p", {}, t(`problems.${p.code}.body`)),
      el("div", { class: "toolbar" }, p.fix ? button(t(`problems.fix.${p.fix}`), () => fix(p), "primary") : null,
        p.code === "failed" ? el("a", { class: "btn primary", href: "/" }, t("create.home")) : null,
        p.code === "disk_low" ? el("a", { class: "btn primary", href: "/cleanup" }, t("module.cleanup.name")) : null,
        p.code.startsWith("backup_") ? el("a", { class: "btn primary", href: "/backups" }, t("problems.open_backup")) : null,
        p.name && !p.code.startsWith("backup_") ? button(t("problems.show_log"), async () => area.replaceChildren(await log(p.name)), "") : null,
        p.name && !p.code.startsWith("backup_") ? el("a", { class: "btn", href: "/backups" }, t("problems.to_backup")) : null), area);
  }
  async function load() {
    const s = (await getJSON("/api/services")).data;
    if (s.state !== "ready") { location.href = "/"; return; }
    const d = (await getJSON("/api/problems")).data;
    box.replaceChildren(...(d.problems.length ? d.problems.map(card) : [el("section", { class: "card" }, el("h2", {}, t("problems.none")), el("p", {}, t(d.checked ? "problems.none_body" : "problems.no_services")))]),
      ...(s.stacks.length ? [el("section", { class: "card spaced" }, el("h2", {}, t("problems.others")), el("p", { class: "muted" }, t("problems.others_body")),
        el("div", { class: "toolbar" }, s.stacks.map((x) => button(t("problems.log", { name: x.name }), async () => { out.replaceChildren(await log(x.name)); }, ""))))] : []), out);
  }
  const out = el("div", {});
  document.getElementById("refresh").addEventListener("click", () => load().catch(showError));
  load().catch(showError);
})();
