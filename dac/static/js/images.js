"use strict";
// 이미지: 받기(작업으로 실행), 새 버전 확인, 이름 붙이기, 삭제.
(() => {
  const { t, el, chip, table, button, fmt, fmtTime, getJSON, send, showError, act, form, confirmTyped, confirmSimple, toast, watchJob } = window.DAC;
  const box = document.getElementById("images");
  const jobBox = document.getElementById("job");
  const query = (what, image) => getJSON(`/api/images/${what}?image=${encodeURIComponent(image)}`).then((r) => r.data);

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
      el("p", {}, `${d.platform} · ${fmt.bytes(d.size)}`), el("div", { class: "table-wrap log-pre" }, table([t("images.layer"), t("images.size")], d.layers.map((l) => el("tr", {}, el("td", { class: "mono" }, l.command), el("td", { class: "nowrap" }, fmt.bytes(l.size))))))) });
  }

  function row(img, ref, tagged) {
    const update = el("span", {});
    return el("tr", {}, el("td", {}, tagged ? el("b", {}, ref) : el("span", { class: "muted" }, t("images.untagged"), " ", ref.slice(7, 19)), " ", update),
      el("td", { class: "nowrap" }, fmt.bytes(img.size)), el("td", { class: "nowrap" }, fmtTime(img.created)),
      el("td", {}, img.used_by.length ? img.used_by.join(", ") : el("span", { class: "muted" }, t("images.unused"))),
      el("td", { class: "actions-cell" }, acts(img, ref, tagged, update)));
  }
  // 자주 쓰는 하나만 보이고 나머지는 ⋯ 안에 둔다
  function acts(img, ref, tagged, update) {
    const first = tagged ? button(t("images.check"), async () => {
      const r = (await query("check_update", ref)).update;
      update.replaceChildren(chip(t(r == null ? "images.update_unknown" : r ? "images.update_yes" : "images.update_no"), r ? "warn" : ""));
      if (r) update.append(button(t("images.pull"), () => pull(ref)));
    }) : button(t("images.detail"), () => detail(ref));
    const del = button(t("common.delete"), async () => {
      const v = await confirmTyped({ title: t("images.remove"), message: t("images.remove_body"), expect: ref });
      if (v) await act(send("/api/images/remove", "POST", { image: ref, confirm: ref }), load);
    }, "small-btn danger"), used = img.used_by.length;
    del.disabled = !!used;
    const rest = el("div", { class: "row-actions more-acts", hidden: "" }, tagged ? button(t("images.detail"), () => detail(ref)) : null, button(t("images.tag"), async () => {
      const v = await form({ title: t("images.tag"), intro: ref, fields: [{ name: "tag", label: t("images.new_name"), required: true, placeholder: "my/app:v1" }] });
      if (v) await act(send("/api/images/tag", "POST", { image: ref, tag: v.tag }), load);
    }), del, used ? el("small", { class: "muted" }, t("images.in_use", { names: img.used_by.join(", ") })) : null);
    const more = button("⋯", () => { rest.hidden = !rest.hidden; more.setAttribute("aria-expanded", String(!rest.hidden)); });
    more.title = t("images.more"); more.setAttribute("aria-label", `${ref}: ${t("images.more")}`); more.setAttribute("aria-expanded", "false");
    return [el("div", { class: "row-actions" }, first, more), rest];
  }

  // 레지스트리 로그인. 토큰은 보내기만 하고 다시 받지 않는다. 예전 버전의 노드에는 없다
  const reg = el("section", { class: "card spaced", hidden: "" });
  async function loadReg() {
    let rows;
    try { rows = (await getJSON("/api/registries")).data; } catch { return; }
    reg.hidden = false;
    reg.replaceChildren(el("h2", {}, t("reg.title")), el("p", { class: "muted small" }, t("reg.help")),
      rows.length ? table([t("reg.server"), t("reg.user"), t("common.actions")], rows.map((r) => el("tr", {}, el("td", {}, el("b", {}, r.server)), el("td", {}, r.user), el("td", { class: "actions-cell" }, button(t("common.delete"), async () => {
        if (await confirmSimple(t("reg.remove"), t("reg.remove_body", { server: r.server }), t("common.delete"), true)) await act(send("/api/registries/logout", "POST", { server: r.server }), loadReg);
      }, "small-btn danger"))))) : el("p", { class: "muted" }, t("reg.none")), el("div", { class: "toolbar" }, button(t("reg.add"), addReg, "")));
  }
  async function addReg() {
    const v = await form({ title: t("reg.add"), submit: t("reg.add"), fields: [{ name: "server", label: t("reg.server"), required: true, value: "docker.io", help: t("reg.server_help") }, { name: "user", label: t("reg.user"), required: true },
      { name: "token", label: t("reg.token"), type: "password", required: true, help: t("reg.token_help") }] });
    if (!v) return;
    toast(t("reg.checking"));
    await send("/api/registries/login", "POST", { server: v.server.trim(), user: v.user.trim(), token: v.token.trim() });
    toast(t("reg.saved", { server: v.server.trim() }));
    await loadReg();
  }

  async function load() {
    const rows = (await getJSON("/api/images")).data;
    box.replaceChildren(el("div", { class: "toolbar" }, button(t("images.pull"), () => pull(), "primary")),
      rows.length ? el("section", { class: "card table-wrap" }, table([...["name", "size", "created", "used_by"].map((k) => t(`images.${k}`)), t("common.actions")],
        rows.flatMap((i) => i.tags.length ? i.tags.map((x) => row(i, x, true)) : [row(i, i.id, false)])))
        : el("section", { class: "card" }, el("p", {}, t("images.none"))), reg);
  }
  document.getElementById("refresh").addEventListener("click", () => load().catch(showError));
  load().catch(showError);
  loadReg();
})();
