"use strict";
// DAC 밖에서 만든 컨테이너나 묶음을 DAC 로 가져오기: 미리보기 → 확인 → 결과.
// opt: {server, source: {project} 또는 {container}, from: 보일 이름, run(보내는 일) → 끝난 작업, open(이름) 만든 묶음을 연다}
window.DAC.importBox = (at, opt) => {
  const { t, el, fmt, button, getJSON, send, on, confirmSimple, copyText } = window.DAC;
  const u = (p) => on(p, opt.server), LEVELS = ["local", "lan", "internet"];
  const name = el("input", { id: "imp-name", maxlength: "40", autocomplete: "off", spellcheck: "false" }), scope = el("select", { id: "imp-scope" }, LEVELS.map((x) => el("option", { value: x }, t(`box.scope_long.${x}`))));
  const who = el("div", { class: "f ed-name", hidden: "" }, el("label", { for: scope.id }, t("import.scope")), scope), out = el("div", { class: "imp-out" }), yaml = el("div", { class: "imp-yaml" }), status = el("p", { class: "muted small", role: "status" });
  const go = button(t("import.go"), () => start(), "primary");
  let data = null, turn = 0, timer = 0, asked = false;
  name.value = `${opt.from.toLowerCase().replace(/[^a-z0-9-]+/g, "-").replace(/^[^a-z]+|-+$/g, "").slice(0, 36) || "app"}-dac`;
  scope.value = "local";
  const list = (rows) => el("ul", {}, rows.map((x) => el("li", {}, x))), code = (x) => (x.service ? `${x.service}: ` : "");
  const why = (b) => { const own = `import.block.${b.code}`, s = t(own); return s !== own ? s : t(`policy.${b.code}`) !== `policy.${b.code}` ? t(`policy.${b.code}`) : t(`job.error.${b.code}`); };

  async function look() {
    const mine = ++turn;
    go.disabled = true; status.textContent = t("import.looking");
    try {
      const q = new URLSearchParams({ ...opt.source, name: name.value.trim(), exposure: scope.value }), d = (await getJSON(u(`/api/import?${q}`))).data;
      if (mine !== turn) return;
      if (!asked) {   // 이 서버에서만 열었던 것이 아니면 같은 네트워크를 먼저 고른다. 인터넷은 사용자가 직접 고른다
        asked = true;
        who.hidden = !d.ports.length;
        if (d.wide) { scope.value = "lan"; look(); return; }
      }
      data = d; draw(); go.disabled = d.blocked.length > 0; status.textContent = "";
    } catch (err) {
      if (mine !== turn) return;
      data = null; out.replaceChildren(); yaml.replaceChildren(); status.replaceChildren(el("span", { class: "error" }, err.code === "unknown_action" ? t("import.old_node") : err.code === "invalid_param" ? t("import.bad_name") : err.message));
    }
  }
  function draw() {
    const d = data, vols = el("div", {}), pause = el("p", {}, t("import.pause", { n: d.containers.filter((c) => c.running).length }));
    out.replaceChildren(...[
      d.blocked.length ? el("div", { class: "prob bad" }, el("b", {}, `✕ ${t("import.blocked")}`), list(d.blocked.map((b) => `${code(b)}${why(b)}${b.detail ? ` (${b.detail})` : ""}`))) : null,
      scope.value === "internet" && d.ports.some((p) => !p.local) ? el("div", { class: "prob warn" }, el("b", {}, `! ${t("ed.internet")}`)) : null,
      d.dropped.length ? el("div", { class: "prob warn" }, el("b", {}, `! ${t("import.dropped")}`), list(d.dropped.map((x) => `${code(x)}${t(`import.drop.${x.code}`, { v: x.detail })}`))) : null,
      d.notes.length ? el("div", {}, d.notes.map((n) => el("p", { class: "muted small" }, t(`import.note.${n}`)))) : null,
      el("h3", {}, t("import.pause_title")), pause,
      el("h3", {}, t("import.volumes")), vols].filter(Boolean));
    yaml.replaceChildren(el("h3", {}, t("import.yaml")), el("pre", { class: "yaml-ro", tabindex: "0" }, d.text));
    const rows = (sizes) => vols.replaceChildren(d.volumes.length ? list(d.volumes.map((v) => `${v.name} → ${name.value.trim()}_${v.key}${sizes ? ` (${sizes[v.name] == null ? "?" : fmt.bytes(sizes[v.name])})` : ""}`)) : el("p", { class: "muted" }, t("box.none")));
    rows(null);
    const mine = turn;
    if (d.volumes.length) getJSON(u("/api/volumes/sizes")).then((r) => {
      if (mine !== turn) return;
      rows(r.data);
      const total = d.volumes.reduce((n, v) => n + (r.data[v.name] || 0), 0);
      pause.append(" ", t("import.pause_about", { size: fmt.bytes(total), min: Math.max(1, Math.ceil((30 + total / 1e8) / 60)) }));   // 1초에 100MB 로 어림한다
    }, () => {});
  }
  async function start() {
    const d = data, new_ = name.value.trim(), body = { ...opt.source, name: new_, exposure: scope.value, ids: d.containers.map((c) => c.id) };
    if (!await confirmSimple(t("import.confirm", { name: opt.from }), t("import.confirm_body", { names: d.containers.map((c) => c.name).join(", ") }), t("import.go"))) return;
    at.inert = true; status.textContent = t("import.running");
    let j;
    try { j = await opt.run(() => send(u("/api/import"), "POST", body)); } catch (err) { status.replaceChildren(el("span", { class: "error", role: "alert" }, err.message)); return; } finally { at.inert = false; }
    if (j.state !== "success") { status.replaceChildren(el("span", { class: "error", role: "alert" }, t(`job.error.${j.code}`)), j.detail ? el("pre", {}, j.detail) : ""); return; }
    done(j.result, new_);
  }
  // 원래 것은 지우지 않았다. 직접 지우는 방법과 되돌아가는 방법을 알려 준다
  function done(r, new_) {
    const names = r.containers.map((c) => c.name), cmds = (title, lines) => {
      const copy = button(t("import.copy"), async (b) => { b.textContent = t(await copyText(lines.join("\n")) ? "secret.copied" : "secret.copy_failed"); }, "small-btn");
      return el("div", {}, el("h3", {}, title, " ", copy), el("pre", { tabindex: "0" }, lines.join("\n")));
    };
    const head = el("h3", { tabindex: "-1" }, `✓ ${t("import.done", { name: new_ })}`);
    at.replaceChildren(el("div", { class: "imp" }, head, el("p", {}, t("import.kept")), button(t("import.open"), () => opt.open(new_), "primary"),
      cmds(t("import.how_remove"), [`sudo docker rm ${names.join(" ")}`, ...(r.volumes.length ? [`sudo docker volume rm ${r.volumes.join(" ")}`] : [])]), el("p", { class: "muted small" }, t("import.how_remove_help")),
      cmds(t("import.how_back"), [...r.containers.map((c) => `sudo docker update --restart=${c.restart} ${c.name}`), `sudo docker start ${names.slice().reverse().join(" ")}`]), el("p", { class: "muted small" }, t("import.how_back_help", { name: new_ }))));
    head.focus();
  }
  name.addEventListener("input", () => { go.disabled = true; clearTimeout(timer); timer = setTimeout(look, 400); });
  scope.addEventListener("change", look);
  at.replaceChildren(el("div", { class: "imp" }, el("p", {}, t("import.intro")), el("div", { class: "f ed-name" }, el("label", { for: name.id }, t("import.name")), name), who, out, status, el("div", { class: "toolbar" }, go), yaml));
  name.focus();
  look();
};
