"use strict";
// Audit: 감사 로그 조회·필터·요약·내보내기. 기록을 지우거나 고치는 기능은 없다.
(() => {
  const { t, el, chip, getJSON, showError, fmtTime } = window.DAC;
  const $ = (s) => document.querySelector(s);
  const F = $("#audit-filter");
  let page = 1, pages = 1;

  // 사람이 읽는 이름. 모르는 것(예전 기록)은 원래 이름 그대로
  const actName = (a) => { const k = `audit.action.${a}`, v = t(k); return v === k ? a : v; };
  const modName = (m) => t(`audit.module.${m}`);
  const resultChip = (r) => chip(t(`audit.result.${r}`), r === "success" ? "primary" : r === "denied" ? "supp" : "danger");

  // ------------------------------------------------------------ 필터
  function params() {
    const p = new URLSearchParams();
    const days = F.days.value;
    if (days === "custom") {
      if (F.since.value) p.set("since", F.since.value);
      if (F.until.value) p.set("until", F.until.value);
    } else if (days) p.set("days", days);
    for (const k of ["user", "module", "action", "result", "interface", "q"]) {
      const v = F[k].value.trim();
      if (v) p.set(k, v);
    }
    return p;
  }
  F.days.addEventListener("change", () => document.querySelectorAll(".custom-date").forEach((x) => x.classList.toggle("hidden", F.days.value !== "custom")));
  F.addEventListener("submit", (e) => { e.preventDefault(); page = 1; load().catch(showError); });
  ["user", "module", "action", "result", "interface"].forEach((k) => F[k].addEventListener("change", () => { page = 1; load().catch(showError); }));
  $("#audit-reset").addEventListener("click", () => {
    F.reset(); F.days.value = "7";
    document.querySelectorAll(".custom-date").forEach((x) => x.classList.add("hidden"));
    page = 1; load().catch(showError);
  });
  $("#pg-prev").addEventListener("click", () => { if (page > 1) { page--; load().catch(showError); } });
  $("#pg-next").addEventListener("click", () => { if (page < pages) { page++; load().catch(showError); } });

  function fill(sel, values, label = (v) => v) {
    const cur = sel.value;
    sel.replaceChildren(el("option", { value: "" }, t("audit.any")), ...values.map((v) => el("option", { value: v }, label(v))));
    sel.value = values.includes(cur) ? cur : "";
  }
  async function loadFacets() {
    const f = await getJSON("/api/audit/facets");
    fill(F.user, f.users); fill(F.module, f.modules, modName); fill(F.action, f.actions, actName);
    fill(F.interface, f.interfaces, (v) => t(`audit.iface.${v}`));
    const size = f.files.reduce((a, x) => a + x.size, 0);
    $("#audit-files").textContent = t("audit.files_note", { files: f.files.map((x) => x.name).join(", ") || "-",
      size: window.DAC.fmt.bytes(size), max: window.DAC.fmt.bytes(f.max_bytes), keep: f.rotate_keep });
  }

  // ------------------------------------------------------------ 조회
  async function load() {
    const p = params();
    const [r, s] = await Promise.all([getJSON(`/api/audit?${p}&page=${page}&per_page=50`), getJSON(`/api/audit/summary?${p}`)]);
    page = r.page; pages = r.pages;
    for (const fmt of ["csv", "json"]) $(`#export-${fmt}`).href = `/api/audit/export?format=${fmt}&${p}`;
    $("#audit-count").textContent = t("audit.count", { n: r.total });
    $("#pg-info").textContent = `${r.page} / ${r.pages}`;
    $("#pg-prev").disabled = r.page <= 1; $("#pg-next").disabled = r.page >= r.pages;
    $("#audit-rows").replaceChildren(...(r.entries.length ? r.entries.map((e) => {
      const tr = el("tr", { class: "clickable", tabindex: "0" },
        el("td", { class: "small nowrap" }, fmtTime(e.epoch)),
        el("td", {}, e.user || "-"),
        el("td", { class: "small" }, t(`audit.iface.${e.interface || "web"}`),
          e.source ? el("div", { class: "muted mono" }, e.source) : null),
        el("td", { class: "small" }, modName(e.module)),
        el("td", { class: "small", title: e.action }, actName(e.action)),
        el("td", { class: "mono small" }, e.target || ""),
        el("td", {}, resultChip(e.result)));
      tr.addEventListener("click", () => detail(e));
      tr.addEventListener("keydown", (ev) => { if (ev.key === "Enter") detail(e); });
      return tr;
    }) : [el("tr", {}, el("td", { colspan: "7", class: "muted" }, t("audit.none")))]));
    renderSummary(s);
  }

  function renderSummary(s) {
    $("#audit-summary").replaceChildren(
      el("span", {}, t("audit.total"), " ", el("b", {}, String(s.total))),
      ...["success", "failure", "denied"].map((k) => el("span", {}, resultChip(k), el("b", {}, String(s.by_result[k] || 0)))),
      el("span", { class: s.login_failures ? "error" : "" }, t("audit.login_failures"), " ", el("b", {}, String(s.login_failures))));
    $("#audit-modules").replaceChildren(...Object.entries(s.by_module).map(([m, n]) => {
      const a = el("a", { href: "#", class: "bar-row" }, modName(m), el("b", {}, String(n)));
      a.addEventListener("click", (e) => { e.preventDefault(); F.module.value = m; page = 1; load().catch(showError); });
      return a;
    }));
    $("#audit-problems-wrap").classList.toggle("hidden", !s.problems.length);
    $("#audit-problems").replaceChildren(...s.problems.map((e) => {
      const li = el("li", { class: "clickable" }, fmtTime(e.epoch), " · ", resultChip(e.result), " ",
        el("span", { title: e.action }, actName(e.action)), e.target ? ` · ${e.target}` : "", e.user ? ` · ${e.user}` : "",
        e.message ? el("div", { class: "muted" }, e.message) : null);
      li.addEventListener("click", () => detail(e));
      return li;
    }));
  }

  function detail(e) {
    const kv = [
      ["audit.col.time", e.ts], ["audit.col.user", e.user || "-"], ["audit.d.os_user", e.os_user],
      ["audit.col.source", `${t(`audit.iface.${e.interface || "web"}`)}${e.source ? ` · ${e.source}` : ""}`],
      ["audit.col.module", modName(e.module)], ["audit.col.action", `${actName(e.action)} (${e.action})`], ["audit.col.target", e.target || "-"],
    ];
    const dl = $("#entry-kv");
    dl.replaceChildren();
    for (const [k, v] of kv) dl.append(el("dt", {}, t(k)), el("dd", {}, v ?? "-"));
    dl.append(el("dt", {}, t("audit.col.result")), el("dd", {}, resultChip(e.result)));
    if (e.message) dl.append(el("dt", {}, t("audit.d.message")), el("dd", { class: "entry-cmd" }, e.message));
    if (e.command) dl.append(el("dt", {}, t("audit.d.command")), el("dd", {}, el("pre", { class: "entry-cmd" },
      Array.isArray(e.command) ? (Array.isArray(e.command[0]) ? e.command.map((c) => c.join(" ")).join("\n") : e.command.join(" ")) : String(e.command))));
    if (e.params) dl.append(el("dt", {}, t("audit.d.params")), el("dd", {}, el("pre", { class: "entry-cmd" }, JSON.stringify(e.params, null, 2))));
    $("#entry-title").textContent = `${actName(e.action)} · ${t(`audit.result.${e.result}`)}`;
    $("#entry-dialog").showModal();
  }
  $("#entry-close").addEventListener("click", () => $("#entry-dialog").close());

  loadFacets().catch(showError);
  load().catch(showError);
})();
