"use strict";
// 백업: 서비스마다 지금 백업하고, 고른 때로 되돌린다.
(() => {
  const { t, el, chip, fmt, fmtTime, button, getJSON, send, showError, confirmSimple, confirmTyped, watchJob } = window.DAC;
  const box = document.getElementById("backups");
  const run = async (op, body) => {
    const j = await watchJob(box, (await send(`/api/backups/${op}`, "POST", body)).data);
    if (j.state === "success") return load();
    box.append(el("div", { class: "toolbar spaced-top" }, button(t("backup.back"), load, "primary")));
    return null;
  };
  function row(b, latest) {
    return el("tr", {}, el("td", {}, fmtTime(b.created), " ", latest ? chip(t("backup.latest"), "good") : null), el("td", {}, t(`backup.reason.${b.reason}`)), el("td", {}, fmt.bytes(b.bytes)),
      el("td", { class: "row-actions" }, button(t("backup.restore"), async () => {
        const v = await confirmTyped({ title: t("backup.restore_title", { name: b.name }), message: t("backup.restore_body", { time: fmtTime(b.created) }), expect: b.name, submit: t("backup.restore") });
        if (v) await run("restore", { name: b.name, id: b.id, confirm: v.confirm });
      }), button(t("common.delete"), async () => {
        if (await confirmSimple(t("backup.remove_title"), t("backup.remove_body", { time: fmtTime(b.created) }), t("common.delete"), true)) await run("remove", { name: b.name, id: b.id });
      }, "small-btn danger")));
  }
  function card(name, stack, list) {
    return el("section", { class: "card spaced" }, el("div", { class: "svc-card" }, el("h2", {}, name, " ", stack ? null : chip(t("backup.deleted"), "")),
      stack && stack.state !== "failed" && stack.state !== "creating" ? button(t("backup.now"), async () => {
        if (await confirmSimple(t("backup.now_title", { name }), t("backup.now_body"), t("backup.now"))) await run("create", { name });
      }, "primary") : null),
    list.length ? el("div", { class: "table-wrap" }, el("table", { class: "data-table" }, el("tbody", {}, list.map((b, i) => row(b, i === 0))))) : el("p", { class: "muted" }, t("backup.none")));
  }
  async function load() {
    const d = (await getJSON("/api/backups")).data;
    const names = [...new Set([...d.stacks.map((s) => s.name), ...d.backups.map((b) => b.name)])];
    box.replaceChildren(...(names.length ? names.map((n) => card(n, d.stacks.find((s) => s.name === n), d.backups.filter((b) => b.name === n)))
      : [el("section", { class: "card" }, el("p", {}, t("backup.empty")), el("a", { class: "btn primary", href: "/create" }, t("module.create.name")))]));
  }
  document.getElementById("refresh").addEventListener("click", () => load().catch(showError));
  load().catch(showError);
})();
