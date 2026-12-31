"use strict";
// 변경 이력: 누가, 언제, 바뀐 줄, 결과. 비밀값은 서버가 *** 로 가려 보낸다.
// opt: {load() → 줄들, pick(id) 이전 설정을 편집기에 불러온다. 없으면 보기만}
window.DAC.historyBox = (opt) => {
  const { t, el, chip, fmtTime, button, showError } = window.DAC;
  const title = el("summary", {}, t("hist.title")), list = el("div", {}), node = el("details", { class: "hist", hidden: "" }, title, list);
  const DONE = { update_undone: ["warn", "hist.undone"], undo_failed: ["danger", "hist.undo_failed"] };
  function row(h, first) {
    const [cls, key] = DONE[h.result] || ["good", "hist.done"], images = Object.values(h.images), what = h.kind === "update" ? t("hist.update") : t("hist.edit");
    const more = (sign, text) => sign === "…" ? el("span", { class: "muted" }, t("hist.more", { n: text })) : el("span", { class: sign === "+" ? "add" : "del" }, `${sign} ${text}\n`);
    const d = el("details", { class: "hist-r" }, el("summary", {}, el("b", {}, what), " ", chip(t(key), cls), el("small", { class: "muted" }, ` ${fmtTime(h.created)} · ${h.by || t("hist.nobody")}`)),
      images.length ? el("p", {}, t("hist.images", { names: images.join(", ") })) : null,
      h.lines.length ? el("pre", { class: "diff", tabindex: "0", "aria-label": t("hist.lines") }, h.lines.map(([a, b]) => more(a, b))) : null,
      h.secrets.length ? el("p", { class: "small" }, t("hist.secrets", { names: h.secrets.join(", ") })) : null,
      !h.lines.length && !h.secrets.length && !images.length ? el("p", { class: "muted small" }, t("hist.blank")) : null,
      h.revert && opt.pick ? button(t("hist.revert"), () => opt.pick(h.id)) : h.kind === "update" && h.result === "updated" ? el("p", { class: "muted small" }, t("hist.by_backup")) : null);
    d.open = first;
    return d;
  }
  async function load() {
    let rows;
    try { rows = await opt.load(); } catch (err) { if (err.code !== "unknown_action") showError(err); return; }   // 예전 버전의 노드에는 없다
    node.hidden = false;
    title.textContent = `${t("hist.title")} (${rows.length})`;
    list.replaceChildren(...(rows.length ? rows.map((h, i) => row(h, i === 0)) : [el("p", { class: "muted small" }, t("hist.none"))]));
  }
  return { node, load };
};
