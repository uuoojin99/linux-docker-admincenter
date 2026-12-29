"use strict";
// 이미지: 받기(작업으로 실행), 새 버전 확인, 이름 붙이기, 삭제.
(() => {
  const { t, el, chip, fmt, fmtTime, getJSON, send, showError, act, form, confirmTyped, watchJob } = window.DAC;
  const box = document.getElementById("images");
  const jobBox = document.getElementById("job");
  const query = (what, image) => getJSON(`/api/images/${what}?image=${encodeURIComponent(image)}`).then((r) => r.data);
  const button = (label, fn, cls = "small-btn") => {
    const b = el("button", { type: "button", class: `btn ${cls}` }, label);
    b.addEventListener("click", () => { b.disabled = true; Promise.resolve(fn(b)).catch(showError).finally(() => { b.disabled = false; }); });
    return b;
  };

  async function pull(image = "") {
    const v = await form({ title: t("images.pull"), submit: t("images.pull"), fields: [
      { name: "image", label: t("images.name"), value: image, required: true, placeholder: "nginx:1.27", help: t("images.name_help") }] });
    if (!v) return;
    await watchJob(jobBox, (await send("/api/images/pull", "POST", v)).data);
    await load();
  }

  async function detail(ref) {
    const d = await query("inspect", ref);
    await form({ title: ref.slice(0, 80), submit: t("common.close"), noCancel: true, wide: true, fields: [], intro: el("div", {},
      el("p", {}, `${d.platform} · ${fmt.bytes(d.size)}`), el("div", { class: "table-wrap log-pre" }, el("table", { class: "data-table" },
        el("thead", {}, el("tr", {}, el("th", {}, t("images.layer")), el("th", {}, t("images.size")))),
        el("tbody", {}, d.layers.map((l) => el("tr", {}, el("td", { class: "mono" }, l.command), el("td", { class: "nowrap" }, fmt.bytes(l.size)))))))) });
  }

  function row(img, ref, tagged) {
    const update = el("span", {});
    return el("tr", {}, el("td", {}, tagged ? el("b", {}, ref) : el("span", { class: "muted" }, t("images.untagged"), " ", ref.slice(7, 19)), " ", update),
      el("td", { class: "nowrap" }, fmt.bytes(img.size)), el("td", { class: "nowrap" }, fmtTime(img.created)),
      el("td", {}, img.used_by.length ? img.used_by.join(", ") : el("span", { class: "muted" }, t("images.unused"))),
      el("td", { class: "actions-cell" }, el("div", { class: "row-actions" }, button(t("images.detail"), () => detail(ref)),
        tagged ? button(t("images.check"), async () => {
          const r = (await query("check_update", ref)).update;
          update.replaceChildren(chip(t(r == null ? "images.update_unknown" : r ? "images.update_yes" : "images.update_no"), r ? "warn" : ""));
          if (r) update.append(button(t("images.pull"), () => pull(ref)));
        }) : null,
        button(t("images.tag"), async () => {
          const v = await form({ title: t("images.tag"), intro: ref, fields: [{ name: "tag", label: t("images.new_name"), required: true, placeholder: "my/app:v1" }] });
          if (v) await act(send("/api/images/tag", "POST", { image: ref, tag: v.tag }), load);
        }),
        button(t("common.delete"), async () => {
          const v = await confirmTyped({ title: t("images.remove"), message: t("images.remove_body"), expect: ref });
          if (v) await act(send("/api/images/remove", "POST", { image: ref, confirm: ref }), load);
        }, "small-btn danger"))));
  }

  async function load() {
    const rows = (await getJSON("/api/images")).data;
    box.replaceChildren(el("div", { class: "toolbar" }, button(t("images.pull"), () => pull(), "primary")),
      rows.length ? el("section", { class: "card table-wrap" }, el("table", { class: "data-table" },
        el("thead", {}, el("tr", {}, ["name", "size", "created", "used_by"].map((k) => el("th", {}, t(`images.${k}`))), el("th", {}, t("common.actions")))),
        el("tbody", {}, rows.flatMap((i) => i.tags.length ? i.tags.map((x) => row(i, x, true)) : [row(i, i.id, false)]))))
        : el("section", { class: "card" }, el("p", {}, t("images.none"))));
  }
  document.getElementById("refresh").addEventListener("click", () => load().catch(showError));
  load().catch(showError);
})();
