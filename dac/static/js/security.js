"use strict";
// 보안 점검: 점수 → 고칠 것(위험·주의) → 권장 사항은 접어 둔다.
(() => {
  const { t, el, chip, button, getJSON, send, showError, confirmSimple } = window.DAC;
  const box = document.getElementById("security");
  const KIND = { high: "danger", medium: "warn", low: "muted-chip" };
  const item = (f) => el("li", { class: "finding" }, chip(t(`security.level.${f.level}`), KIND[f.level]), " ", el("b", {}, t(`security.${f.code}.title`)),
    f.detail.length ? el("span", { class: "muted" }, ` (${f.detail.join(", ")})`) : null, el("p", {}, t(`security.${f.code}.fix`)));
  const list = (fs) => el("ul", { class: "findings" }, fs.map(item));
  const lows = (fs) => fs.length ? el("details", {}, el("summary", {}, t("security.low_n", { n: fs.length })), list(fs)) : null;

  function stop(c) {
    return button(t("security.stop"), async () => {
      if (!await confirmSimple(`${c.name}: ${t("security.stop")}`, t("topology.stop_note"), t("security.stop"), true)) return;
      await send(`/api/containers/${c.id}/stop`, "POST", {});
      await load();
    }, "");
  }
  function card(c) {
    const main = c.findings.filter((f) => f.level !== "low"), low = c.findings.filter((f) => f.level === "low"), high = main.some((f) => f.level === "high");
    return el("section", { class: `card spaced${high ? " notice alert-on" : ""}` }, el("h2", {}, c.name, " ", c.running ? null : chip(t("security.stopped"), "muted-chip")), main.length ? list(main) : null, lows(low),
      high ? el("div", { class: "toolbar spaced-top" }, el("a", { class: "btn primary", href: "/compose" }, t("security.remake")), c.running ? stop(c) : null) : null);
  }
  async function load() {
    const d = (await getJSON("/api/security")).data, n = d.counts;
    const bad = d.containers.filter((c) => c.findings.some((f) => f.level !== "low")), fine = d.containers.filter((c) => !bad.includes(c));
    const word = n.high ? "bad" : n.medium ? "mid" : "good";
    box.replaceChildren(...[
      el("section", { class: "card" }, el("div", { class: "score-row" }, el("div", { class: "score" }, el("b", {}, String(d.score)), el("span", { class: "muted" }, t("security.of_100"))),
        el("div", {}, el("h2", {}, chip(t(`security.word.${word}`), { bad: "danger", mid: "warn", good: "good" }[word]), " ", t(`security.sum.${word}`, { n: n.high || n.medium })),
          el("p", { class: "muted small" }, t("security.how"))))),
      d.engine.length ? el("section", { class: "card spaced" }, el("h2", {}, t("security.engine")), list(d.engine)) : null,
      ...bad.map(card),
      fine.length ? el("section", { class: "card spaced" }, el("h2", {}, t("security.fine", { n: fine.length })), fine.map((c) => el("details", {}, el("summary", {}, c.name, c.findings.length ? ` · ${t("security.low_n", { n: c.findings.length })}` : ""), c.findings.length ? list(c.findings) : el("p", { class: "muted" }, t("security.nothing"))))) : null,
      d.hidden ? el("p", { class: "muted" }, t("security.hidden", { n: d.hidden })) : null,
      el("p", { class: "muted small" }, t("security.limits")),
    ].filter(Boolean));
  }
  document.getElementById("refresh").addEventListener("click", () => load().catch(showError));
  load().catch(showError);
})();
