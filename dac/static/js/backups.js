"use strict";
// 백업: 묶음마다 지금 백업하고, 고른 때로 되돌린다. 백업 화면(전체)과 상세의 백업 탭(only 하나)이 함께 쓴다.
window.DAC.backupBox = (box, only = null, server = undefined) => {
  const u = (path) => window.DAC.on(path, server);
  const { t, el, chip, fmt, fmtTime, button, getJSON, send, showError, confirmSimple, confirmTyped, form, toast, watchJob } = window.DAC;
  const run = async (op, body) => {
    const j = await watchJob(box, { ...(await send(u(`/api/backups/${op}`), "POST", body)).data, server });
    if (j.state === "success") return load();
    box.append(el("div", { class: "toolbar spaced-top" }, button(t("backup.back"), load, "primary")));
    return null;
  };
  // 백업에는 비밀번호가 들어 있어 관리자 비밀번호를 다시 묻는다
  async function fetchOne(b) {
    const v = await form({ title: t("backup.fetch_title", { name: b.name }), submit: t("backup.fetch"), intro: el("div", {}, el("div", { class: "prob warn" }, el("b", {}, `! ${t("backup.fetch_warn")}`), el("p", {}, t("backup.fetch_body"))), el("p", { class: "muted small" }, t("backup.no_upload"))),
      fields: [{ name: "my_password", label: t("backup.my_password"), type: "password", required: true, attrs: { autocomplete: "current-password" } }] });
    if (!v) return;
    const d = (await send(u("/api/backups/fetch"), "POST", { name: b.name, id: b.id, my_password: v.my_password })).data, a = el("a", { href: u(`/api/transfer/${d.id}`), download: d.file });
    document.body.append(a); a.click(); a.remove();
    toast(t("backup.fetching", { size: fmt.bytes(d.size) }));
  }
  function row(b, latest) {
    return el("tr", {}, el("td", {}, fmtTime(b.created), " ", latest ? chip(t("backup.latest"), "good") : null), el("td", {}, t(`backup.reason.${b.reason}`)), el("td", {}, fmt.bytes(b.bytes)),
      el("td", { class: "row-actions" }, button(t("backup.restore"), async () => {
        const v = await confirmTyped({ title: t("backup.restore_title", { name: b.name }), message: t("backup.restore_body", { time: fmtTime(b.created) }), expect: b.name, submit: t("backup.restore") });
        if (v) await run("restore", { name: b.name, id: b.id, confirm: v.confirm });
      }), button(t("backup.fetch"), () => fetchOne(b)), button(t("common.delete"), async () => {
        if (await confirmSimple(t("backup.remove_title"), t("backup.remove_body", { time: fmtTime(b.created) }), t("common.delete"), true)) await run("remove", { name: b.name, id: b.id });
      }, "small-btn danger")));
  }
  // 자동 백업: 기본값(매일 새벽 3시, 7개)으로 바로 켤 수 있다
  const hourText = (h) => new Date(2027, 0, 1, h).toLocaleTimeString(document.documentElement.lang === "ko" ? "ko-KR" : "en-US", { hour: "numeric" });
  const whenText = (s) => (s.every === "day" ? t("backup.auto.day") : t(`backup.auto.week${s.weekday}`));
  async function setAuto(name, s) {
    const range = (n) => [...Array(n).keys()];
    const v = await form({ title: t("backup.auto.title", { name }), intro: t("backup.auto.intro"), submit: t(s ? "common.save" : "backup.auto.on"), fields: [
      { name: "when", label: t("backup.auto.when"), type: "select", value: s && s.every === "week" ? s.weekday : "day", options: [{ value: "day", label: t("backup.auto.day") }, ...range(7).map((d) => ({ value: d, label: t(`backup.auto.week${d}`) }))] },
      { name: "hour", label: t("backup.auto.time"), type: "select", value: s ? s.hour : 3, options: range(24).map((h) => ({ value: h, label: hourText(h) })), help: t("backup.auto.time_help") },
      { name: "keep", label: t("backup.auto.keep"), type: "select", value: s ? s.keep : 7, options: [...new Set([3, 7, 14, 30, ...(s ? [s.keep] : [])])].sort((a, b) => a - b).map((n) => ({ value: n, label: t("backup.auto.count", { n }) })), help: t("backup.auto.keep_help") }] });
    if (!v) return;
    await send(u("/api/backups/schedule"), "POST", { name, every: v.when === "day" ? "day" : "week", weekday: v.when === "day" ? null : Number(v.when), hour: Number(v.hour), keep: Number(v.keep) });
    await load();
  }
  function auto(name, s) {
    if (!s) return el("div", { class: "toolbar" }, el("span", { class: "muted" }, t("backup.auto.none")), button(t("backup.auto.on"), () => setAuto(name, null)));
    return el("div", {}, el("div", { class: "toolbar" }, chip(t("backup.auto.is_on"), "good"), el("span", {}, `${whenText(s)} ${hourText(s.hour)} · ${t("backup.auto.count", { n: s.keep })} · ${t("backup.auto.next", { time: fmtTime(s.next) })}`),
      button(t("backup.auto.change"), () => setAuto(name, s)), button(t("backup.auto.off"), async () => {
        if (!await confirmSimple(t("backup.auto.off"), t("backup.auto.off_body", { name }), t("backup.auto.off"), true)) return;
        await send(u("/api/backups/unschedule"), "POST", { name });
        await load();
      })),
    s.warning ? el("div", { class: "spaced-top" }, el("p", { class: "error", role: "alert" }, t(`problem.${s.warning}`), s.warning === "backup_failed" ? ` (${fmtTime(s.at)})` : ""),
      el("p", {}, s.warning === "backup_failed" ? t(`job.error.${s.code}`) : t("problem.backup_late.body")), s.warning === "backup_failed" && s.detail ? el("pre", {}, s.detail) : null) : null);
  }
  function card(name, stack, list, s) {
    return el("section", { class: only ? "" : "card spaced" }, el("div", { class: "svc-card" }, only ? el("p", { class: "muted" }, t("backup.tab_help")) : el("h2", {}, name, " ", stack ? null : chip(t("backup.deleted"), "")),
      stack && stack.state !== "failed" && stack.state !== "creating" ? button(t("backup.now"), async () => {
        if (await confirmSimple(t("backup.now_title", { name }), t("backup.now_body"), t("backup.now"))) await run("create", { name });
      }, "primary") : null),
    stack && (s || stack.state !== "failed" && stack.state !== "creating") ? auto(name, s) : null,
    list.length ? el("div", { class: "table-wrap" }, el("table", { class: "data-table" }, el("tbody", {}, list.map((b, i) => row(b, i === 0)))), el("p", { class: "muted small" }, t("backup.no_upload"))) : el("p", { class: "muted" }, t("backup.none")));
  }
  async function load() {
    const d = (await getJSON(u("/api/backups"))).data;
    const names = [...new Set([...d.stacks.map((s) => s.name), ...d.backups.map((b) => b.name)])].filter((n) => !only || n === only);
    box.replaceChildren(...(names.length ? names.map((n) => card(n, d.stacks.find((s) => s.name === n), d.backups.filter((b) => b.name === n), d.schedules.find((s) => s.name === n)))
      : [el("section", { class: "card" }, el("p", {}, t("backup.empty")), el("a", { class: "btn primary", href: "/" }, t("nav.containers"), " →"))]));
  }
  load().catch(showError);
  return load;
};
if (document.getElementById("backups")) {
  const load = window.DAC.backupBox(document.getElementById("backups"));
  document.getElementById("refresh").addEventListener("click", () => load().catch(window.DAC.showError));
}
