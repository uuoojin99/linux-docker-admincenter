"use strict";
// 네트워크: 목록, 만들기, 컨테이너 연결·해제, 삭제.
(() => {
  const { t, el, chip, button, getJSON, send, showError, act, form, confirmTyped } = window.DAC;
  const box = document.getElementById("networks");
  const run = (op, body) => act(send(`/api/networks/${op}`, "POST", body), load);

  async function create() {
    const v = await form({ title: t("networks.create"), submit: t("networks.create"), fields: [
      { name: "name", label: t("networks.name"), required: true, help: t("containers.f.name_help") },
      { name: "subnet", label: t("networks.subnet"), placeholder: "10.10.0.0/24", help: t("networks.subnet_help") },
      { name: "internal", label: t("networks.internal"), type: "checkbox", help: t("networks.internal_help") }] });
    if (v) await run("create", { ...v, subnet: v.subnet || null });
  }
  async function connect(n) {
    const free = (await getJSON("/api/containers")).data.map((c) => c.name).filter((x) => !n.containers.includes(x)).sort();
    if (!free.length) { await form({ title: t("networks.connect"), intro: t("networks.no_containers"), fields: [], submit: t("common.close"), noCancel: true }); return; }
    const v = await form({ title: t("networks.connect"), intro: n.name, submit: t("networks.connect"),
      fields: [{ name: "container", label: t("module.containers.name"), type: "select", options: free.map((x) => ({ value: x })) }] });
    if (v) await run("connect", { network: n.name, container: v.container });
  }
  async function disconnect(n) {
    const v = await form({ title: t("networks.disconnect"), intro: t("networks.disconnect_body"), submit: t("networks.disconnect"), danger: true,
      fields: [{ name: "container", label: t("module.containers.name"), type: "select", options: n.containers.map((x) => ({ value: x })) }] });
    if (v) await run("disconnect", { network: n.name, container: v.container });
  }
  async function remove(n) {
    const v = await confirmTyped({ title: t("networks.remove"), message: t("networks.remove_body"), expect: n.name });
    if (v) await run("remove", { network: n.name, confirm: v.confirm });
  }

  async function load() {
    const rows = (await getJSON("/api/networks")).data;
    box.replaceChildren(el("div", { class: "toolbar" }, button(t("networks.create"), create, "primary")),
      el("section", { class: "card table-wrap" }, el("table", { class: "data-table" },
        el("thead", {}, el("tr", {}, ["name", "subnet", "used_by"].map((k) => el("th", {}, t(`networks.${k}`))), el("th", {}, t("common.actions")))),
        el("tbody", {}, rows.map((n) => el("tr", {}, el("td", {}, el("b", {}, n.name), " ", n.system ? chip(t("networks.system"), "") : null, n.internal ? chip(t("networks.internal_chip"), "") : null),
          el("td", {}, n.subnets.join(", ")), el("td", {}, n.containers.join(", ") || el("span", { class: "muted" }, t("images.unused"))),
          el("td", {}, el("div", { class: "row-actions" }, n.driver === "bridge" ? button(t("networks.connect"), () => connect(n)) : null,
            n.containers.length ? button(t("networks.disconnect"), () => disconnect(n)) : null,
            !n.system && !n.containers.length ? button(t("common.delete"), () => remove(n), "small-btn danger") : null))))))));
  }
  document.getElementById("refresh").addEventListener("click", () => load().catch(showError));
  load().catch(showError);
})();
