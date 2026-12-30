"use strict";
// 노드: 다른 서버를 SSH 로 연결한다. 명령 실행 → 지문 비교 → 추가.
(() => {
  const { t, el, chip, button, getJSON, send, showError, confirmTyped, toast, copyText, fmtTime } = window.DAC;
  const box = document.getElementById("nodes");
  const input = (name, attrs = {}) => el("input", { id: `n-${name}`, type: "text", autocomplete: "off", spellcheck: "false", ...attrs });
  const field = (name, node, help) => el("div", { class: "f" }, el("label", { for: `n-${name}` }, t(`node.${name}`)), node, help ? el("p", { class: "muted small" }, t(help)) : null);
  const command = (text) => el("div", { class: "cmd" }, el("code", { tabindex: "0" }, text), button(t("node.copy"), async (b) => { b.textContent = t(await copyText(text) ? "secret.copied" : "secret.copy_failed"); }));

  function row(n, d) {
    const st = el("div", { "aria-live": "polite" }, el("span", { class: "muted" }, t("common.loading")));
    const check = async () => {
      try {
        const i = (await getJSON(`/api/nodes/${n.name}`)).data;
        st.replaceChildren(chip(i.view ? `! ${t(`node.view.${i.view}`)}` : `✓ ${t("node.ok")}`, i.view ? "warn" : "good"),
          i.view === "version" ? el("div", {}, el("p", {}, t("node.update", { now: i.version || "?", want: d.version })), command(d.update)) : "");
      } catch (err) { st.replaceChildren(chip(`✕ ${t("node.fail")}`, "danger"), el("p", {}, err.message), button(t("box.reconnect"), check)); }
    };
    check();
    return el("section", { class: "card spaced" }, el("div", { class: "svc-card" }, el("h2", {}, n.name), button(t("node.remove"), async () => {
      const v = await confirmTyped({ title: t("node.remove_title", { name: n.name }), message: el("div", {}, el("p", {}, t("node.remove_body")), command("sudo dac node off")), expect: n.name, submit: t("node.remove") });
      if (!v) return;
      await send("/api/nodes/remove", "POST", { name: n.name, confirm: v.confirm });
      toast(t("node.removed", { name: n.name }));
      location.reload();     // 서버 목록이 있는 메뉴도 새로 그린다
    }, "small-btn danger")), st, el("p", { class: "muted small" }, `${n.host}:${n.port} · ${t("node.added", { time: fmtTime(Date.parse(n.added) / 1000) })}`), el("details", {}, el("summary", {}, t("node.fingerprint")), el("code", { class: "wrap" }, n.fingerprint)));
  }

  function addCard(d) {
    const name = input("name", { maxlength: 32, placeholder: "web-1" }), host = input("host", { maxlength: 253 }), port = input("port", { type: "number", min: 1, max: 65535, value: "22" }), out = el("div", { "aria-live": "polite" });
    const at = () => ({ host: host.value.trim(), port: Number(port.value) });
    const clear = () => out.replaceChildren();
    host.addEventListener("input", clear); port.addEventListener("input", clear);
    const next = button(t("node.check"), async (b) => {
      if (!name.reportValidity() || !host.value.trim()) { host.focus(); return; }
      b.disabled = true;
      out.replaceChildren(el("p", { class: "muted" }, t("node.checking")));
      try {
        const where = at(), fp = (await send("/api/nodes/scan", "POST", where)).data.fingerprint;
        const go = button(t("node.same"), async (g) => {
          g.disabled = true;
          try {
            await send("/api/nodes", "POST", { ...where, name: name.value.trim(), fingerprint: fp });
            location.reload();
          } catch (err) { g.disabled = false; out.querySelector(".error")?.remove(); out.append(el("p", { class: "error", role: "alert" }, err.message)); }
        }, "primary");
        out.replaceChildren(el("div", { class: "prob warn" }, el("b", {}, t("node.compare")), el("p", {}, t("node.compare_body")), el("p", {}, el("code", { class: "wrap fp" }, fp)), el("p", { class: "muted small" }, t("node.compare_how"))), el("div", { class: "toolbar spaced-top" }, go));
        go.focus();
      } catch (err) { out.replaceChildren(el("p", { class: "error", role: "alert" }, err.message)); } finally { b.disabled = false; }
    }, "primary");
    return el("section", { class: "card spaced", id: "add" }, el("h2", {}, t("node.add")), el("h3", {}, t("node.step1")), el("p", {}, t("node.step1_body")), command(d.install), el("p", { class: "muted small" }, t("node.step1_readonly")),
      el("h3", { class: "spaced-top" }, t("node.step2")), el("div", { class: "row wrap-row" }, field("name", name), field("host", host), field("port", port)), el("p", { class: "muted small" }, t("node.name_help")), next, out,
      el("p", { class: "muted small spaced-top" }, t("node.risk")));
  }

  getJSON("/api/nodes").then((r) => {
    const d = r.data;
    box.replaceChildren(...(d.nodes.length ? d.nodes.map((n) => row(n, d)) : [el("p", { class: "muted" }, t("node.none"))]), addCard(d));
  }).catch(showError);
})();
