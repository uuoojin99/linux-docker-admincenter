"use strict";
// 볼륨: 목록, 사용량(따로 읽음), 만들기, 삭제. 쓰는 컨테이너가 있으면 지울 수 없다.
(() => {
  const { t, el, fmt, button, getJSON, send, showError, act, form, confirmTyped } = window.DAC;
  const box = document.getElementById("volumes");
  const run = (op, body) => act(send(`/api/volumes/${op}`, "POST", body), load);

  async function create() {
    const v = await form({ title: t("volumes.create"), submit: t("volumes.create"),
      fields: [{ name: "name", label: t("volumes.name"), required: true, help: t("containers.f.name_help") }] });
    if (v) await run("create", v);
  }
  async function remove(x) {
    const v = await confirmTyped({ title: t("volumes.remove"), message: t("volumes.remove_body"), expect: x.name });
    if (v) await run("remove", { volume: x.name, confirm: v.confirm });
  }

  async function load() {
    const rows = (await getJSON("/api/volumes")).data;
    const cells = new Map(rows.map((x) => [x.name, el("td", { class: "nowrap muted" }, "…")]));
    box.replaceChildren(el("div", { class: "toolbar" }, button(t("volumes.create"), create, "primary")),
      rows.length ? el("section", { class: "card table-wrap" }, el("table", { class: "data-table" },
        el("thead", {}, el("tr", {}, ["name", "size", "used_by"].map((k) => el("th", {}, t(`volumes.${k}`))), el("th", {}, t("common.actions")))),
        el("tbody", {}, rows.map((x) => el("tr", {}, el("td", { class: "wrap-any" }, el("b", {}, x.name)), cells.get(x.name),
          el("td", {}, x.containers.join(", ") || el("span", { class: "muted" }, t("images.unused"))),
          el("td", {}, x.containers.length ? el("span", { class: "muted small" }, t("volumes.in_use")) : button(t("common.delete"), () => remove(x), "small-btn danger")))))))
        : el("section", { class: "card" }, el("p", {}, t("volumes.none"))));
    if (!rows.length) return;
    const sizes = (await getJSON("/api/volumes/sizes")).data;
    for (const [name, td] of cells) { td.textContent = fmt.bytes(sizes[name]); td.classList.remove("muted"); }
  }
  document.getElementById("refresh").addEventListener("click", () => load().catch(showError));
  load().catch(showError);
})();
