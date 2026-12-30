"use strict";
// 보안 점검 아래쪽: 쓰고 있는 이미지에 알려진 취약점이 있는지 (검사는 작업으로 실행).
(() => {
  const { t, el, chip, button, fmt, fmtTime, getJSON, send, showError, confirmSimple, form, watchJob } = window.DAC;
  const box = document.getElementById("vulns"), jobBox = document.getElementById("job");
  const KIND = { critical: "danger", high: "danger", medium: "warn", low: "muted-chip" };
  const LEVELS = Object.keys(KIND);

  async function run(op, body) {
    await watchJob(jobBox, (await send(`/api/security/${op}`, "POST", body)).data);
    await load();
  }
  async function scan(d, image) {
    if (!d.db && !await confirmSimple(t("vuln.first.title"), t("vuln.first.text", { free: fmt.bytes(d.free_bytes) }), t("vuln.first.ok"))) return;
    await run("scan_images", { image });
  }
  async function clear(d) {
    if (await confirmSimple(t("vuln.clear"), t("vuln.clear_note", { size: fmt.bytes(d.db.bytes) }), t("vuln.clear"), true)) await run("clear", {});
  }
  async function detail(img) {
    const r = (await getJSON(`/api/security/result?image=${encodeURIComponent(img.id)}`)).data;
    await form({ title: img.names.join(", ").slice(0, 80), submit: t("common.close"), noCancel: true, wide: true, fields: [], intro: el("div", {},
      el("p", { class: "muted" }, t("vuln.detail_note")), r.hidden ? el("p", { class: "muted" }, t("vuln.hidden", { n: r.hidden })) : null,
      el("div", { class: "table-wrap log-pre" }, el("table", { class: "data-table" },
        el("thead", {}, el("tr", {}, ["level", "id", "program", "fixed"].map((k) => el("th", {}, t(`vuln.col.${k}`))))),
        el("tbody", {}, r.items.map((v) => el("tr", {}, el("td", { class: "nowrap" }, chip(t(`vuln.level.${v.level}`), KIND[v.level])),
          el("td", { class: "nowrap" }, v.url ? el("a", { href: v.url, target: "_blank", rel: "noopener noreferrer" }, v.id) : v.id),
          el("td", {}, v.packages.map((p) => el("div", {}, `${p.name} ${p.version}`))),
          el("td", {}, v.packages.map((p) => el("div", { class: p.fixed ? "" : "muted" }, p.fixed || t("vuln.no_fix")))))))))) });
  }
  function status(r) {
    if (!r) return el("span", { class: "muted" }, t("vuln.never"));
    if (r.error) return el("span", { class: "error" }, t(`job.error.${r.error}`));
    const total = LEVELS.reduce((n, x) => n + r.counts[x], 0), fix = LEVELS.reduce((n, x) => n + r.fixable[x], 0);
    if (!total) return chip(t("vuln.none"), "good");
    return el("span", {}, LEVELS.filter((x) => r.counts[x]).map((x) => [chip(`${t(`vuln.level.${x}`)} ${r.counts[x]}`, KIND[x]), " "]).flat(),
      el("div", { class: "muted small" }, fix ? t("vuln.fixable", { n: fix }) : t("vuln.nothing_to_fix")));
  }
  async function load() {
    const d = (await getJSON("/api/security/images")).data;
    const row = (i) => el("tr", {}, el("td", {}, el("b", {}, i.used_by.join(", ")), el("div", { class: "muted small mono" }, i.names.map((n) => n.split("@")[0]).join(", "))),
      el("td", {}, status(i.result), i.result ? el("div", { class: "muted small" }, fmtTime(i.result.scanned)) : null,
        el("div", { class: "toolbar spaced-top" }, i.result && i.result.counts && LEVELS.some((x) => i.result.counts[x]) ? button(t("vuln.detail"), () => detail(i)) : null, button(t("vuln.scan_one"), () => scan(d, i.id)))));
    // 고칠 수 있는 심각한 것이 많은 순서
    const weight = (i) => i.result && i.result.counts ? LEVELS.map((x) => i.result.fixable[x]).concat(LEVELS.map((x) => i.result.counts[x])) : [];
    d.images.sort((a, b) => { const x = weight(a), y = weight(b); for (let n = 0; n < 8; n++) if ((x[n] || 0) !== (y[n] || 0)) return (y[n] || 0) - (x[n] || 0); return 0; });
    const found = d.images.some((i) => i.result && i.result.fixable && LEVELS.some((x) => i.result.fixable[x]));
    box.replaceChildren(el("section", { class: "card spaced" }, el("h2", {}, t("vuln.title")), el("p", {}, t("vuln.desc")),
      d.images.length ? el("div", { class: "toolbar" }, button(t("vuln.scan_all"), () => scan(d, null), "primary"), d.db ? button(t("vuln.clear"), () => clear(d)) : null) : el("p", { class: "muted" }, t("vuln.no_images")),
      found ? el("p", { class: "spaced-top" }, t("vuln.how_to_fix"), " ", el("a", { href: "/services" }, t("vuln.open_services"))) : null,
      d.images.length ? el("div", { class: "table-wrap spaced-top" }, el("table", { class: "data-table" }, el("tbody", {}, d.images.map(row)))) : null,
      d.db ? el("p", { class: "muted small" }, t("vuln.db", { time: fmtTime(d.db.built), size: fmt.bytes(d.db.bytes) })) : null));
  }
  document.getElementById("refresh").addEventListener("click", () => load().catch(showError));
  load().catch(showError);
})();
