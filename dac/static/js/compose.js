"use strict";
// Compose 직접 작성: 이름, 접속 범위, 내용. 규칙에 맞지 않으면 어느 줄기가 왜 안 되는지 알려 준다.
(() => {
  const { t, el, button, getJSON, send, showError, watchJob, takeParam } = window.DAC;
  const box = document.getElementById("compose");
  const EXAMPLE = "services:\n  web:\n    image: nginxinc/nginx-unprivileged:1.30-alpine\n    ports:\n      - \"8088:8080\"\n    mem_limit: 128m\n    restart: unless-stopped\n";
  async function start() {
    const s = (await getJSON("/api/overview")).data;
    if (s.state !== "ready") { location.href = "/"; return; }
    const lan = (await getJSON("/api/compose/options")).data.lan_ip;
    const edit = takeParam("edit");
    const old = edit ? (await getJSON(`/api/stacks/${encodeURIComponent(edit.value)}/source`)).data : null;
    const name = el("input", { type: "text", id: "c-name", maxlength: "40", autocomplete: "off", spellcheck: "false" });
    name.value = old ? old.name : "";
    name.disabled = !!old;
    const who = el("select", { id: "c-who" }, ["local", "lan", "internet"].filter((x) => x !== "lan" || lan).map((x) => el("option", { value: x }, t(`create.who.${x}`))));
    if (old) who.value = old.exposure;
    const text = el("textarea", { id: "c-text", rows: "18", class: "code", spellcheck: "false" });
    text.value = old ? old.text : EXAMPLE;
    const out = el("div", { class: "spaced-top" });
    const go = button(t(old ? "compose.save" : "compose.make"), async (b) => {
      out.replaceChildren();
      if (!/^[a-z0-9][a-z0-9_-]*$/.test(name.value.trim())) { out.append(el("p", { class: "error", role: "alert" }, t("create.name_bad"))); return; }
      b.disabled = true;
      try {
        const j = await watchJob(out, (await send("/api/compose", "POST", { name: name.value.trim(), text: text.value, exposure: who.value, create: !old, secrets: {}, version: null, backup: false })).data);
        if (j.state === "success") out.append(el("div", { class: "toolbar spaced-top" }, el("a", { class: "btn primary", href: "/" }, t("create.home"))));
        else if (j.code === "policy_denied") {
          const items = (j.detail || "").split(", ").map((x) => x.split(": "));
          out.querySelector("pre")?.replaceWith(el("ul", {}, items.map(([s, c]) => el("li", {}, s === "-" ? "" : `${s}: `, t(`policy.${c}`)))));
        }
      } finally { b.disabled = false; }
    }, "primary");
    box.replaceChildren(el("section", { class: "card" }, el("div", { class: "field" }, el("label", { for: "c-name" }, t("create.name")), name),
      el("div", { class: "field" }, el("label", { for: "c-who" }, t("create.who")), who, el("small", { class: "muted" }, t("compose.who_help"))),
      el("div", { class: "field" }, el("label", { for: "c-text" }, t("compose.text")), text, el("small", { class: "muted" }, t("compose.text_help"))),
      old ? el("p", { class: "muted" }, t("compose.edit_note")) : null, el("div", { class: "toolbar" }, go)), out);
  }
  start().catch(showError);
})();
