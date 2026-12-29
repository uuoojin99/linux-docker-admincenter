"use strict";
// 서비스 만들기: 무엇을 → 내용 → 누가 접속 → 확인 → 완료. 이름·포트·비밀번호는 자동으로 정한다.
(() => {
  const { t, el, fmt, button, getJSON, send, showError, watchJob, secretBox, uploadBox } = window.DAC;
  const box = document.getElementById("create");
  const steps = [...document.querySelectorAll("#steps li")];
  const BASE = { site: "my-site", blog: "my-blog", app: "my-app", db: "my-db" };
  let opt = null;
  let pick = {};   // kind, template, exposure, name, port, domain

  function show(n, title, ...nodes) {
    steps.forEach((li, i) => { li.className = i < n ? "done" : i === n ? "on" : ""; if (i === n) li.setAttribute("aria-current", "step"); else li.removeAttribute("aria-current"); });
    const h = el("h2", { tabindex: "-1" }, title);
    box.replaceChildren(h, ...nodes.filter(Boolean));
    h.focus();
    window.scrollTo(0, 0);
  }
  const choice = (title, desc, fn) => {
    const b = el("button", { type: "button", class: "choice" }, el("b", {}, title), desc ? el("span", {}, desc) : null);
    b.addEventListener("click", fn);
    return b;
  };
  const back = (fn) => el("div", { class: "toolbar spaced-top" }, button(t("create.back"), fn, ""));
  const template = (kind, exposure) => opt.templates.find((x) => x.kind === kind && !x.upload_required && x.exposures.includes(exposure));

  // 1. 무엇을 만들까요?
  function stepKind() {
    pick = {};
    show(0, t("create.what"), el("div", { class: "choices" }, ["site", "blog", "app", "db"].map((k) =>
      choice(t(`create.kind.${k}`), t(`create.kind.${k}_desc`), () => { pick = { kind: k }; if (k === "db") stepDb(); else if (k === "blog") stepWho(); else stepContent(); }))));
  }
  function stepDb() {
    show(0, t("create.which_db"), el("div", { class: "choices" }, ["db-postgres", "db-mysql", "db-redis"].map((x) =>
      choice(t(`template.${x}.name`), t(`create.${x}_desc`), () => { pick.template = x; stepWho(); }))), back(stepKind));
  }

  // 2. 내용은 어디 있나요?
  function stepContent() {
    const area = el("div", { class: "spaced-top" });
    show(1, t("create.content"), el("div", { class: "choices" },
      choice(t("create.content.example"), t(`create.content.example_${pick.kind}`), () => { pick.source = null; pick.example = null; stepWho(); }),
      ...(pick.kind === "app" ? ["app-scale", "app-java"].map((x) => choice(t(`template.${x}.name`), t(`create.${x}_desc`), () => { pick.source = null; pick.example = x; stepWho(); })) : []),
      choice(t("create.content.mine"), t(`create.content.mine_${pick.kind}`), () => area.replaceChildren(uploadBox(pick.kind === "site" ? ["static"] : ["python", "node", "java"], (source, lang) => {
        pick.source = source;
        pick.lang = lang;
        stepWho();
      })))), area, back(stepKind));
  }

  // 3. 누가 접속하나요?
  function stepWho() {
    const can = (x) => x === "lan" ? !!opt.lan_ip : x === "local" || !!template(pick.kind, x);
    show(2, t("create.who"), el("div", { class: "choices" }, ["local", "lan", "internet"].filter(can).map((x) =>
      choice(t(`create.who.${x}`), t(`create.who.${x}_desc`), () => {
        pick.exposure = x;
        if (pick.kind !== "db") pick.template = pick.kind === "app" && pick.source ? `app-${pick.lang}` : pick.example || template(pick.kind, x).id;
        if (x === "internet") stepDomain(); else stepReview();
      }))), back({ db: stepDb, blog: stepKind }[pick.kind] || stepContent));
  }
  function stepDomain() {
    const input = el("input", { type: "text", id: "domain", placeholder: "www.example.com", autocomplete: "off", spellcheck: "false" });
    input.value = pick.domain || "";
    const err = el("p", { class: "error", role: "alert" });
    const f = el("form", { class: "card" }, el("label", { for: "domain" }, t("create.domain")), input, el("p", { class: "muted" }, t("create.domain_help")),
      el("ol", {}, ["dns", "router", "make"].map((k) => el("li", {}, t(`create.domain_${k}`)))), err, el("div", { class: "toolbar" }, el("button", { class: "btn primary", type: "submit" }, t("common.next"))));
    f.addEventListener("submit", (e) => {
      e.preventDefault();
      const v = input.value.trim().toLowerCase().replace(/^https?:\/\//, "").replace(/\/$/, "");
      if (!/^([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]$/.test(v)) { err.textContent = t("create.domain_bad"); return; }
      pick.domain = v;
      stepReview();
    });
    show(2, t("create.domain_title"), f, back(stepWho));
  }

  // 4. 확인하고 만들기
  const freeName = (base) => { let n = base; for (let i = 2; opt.names.includes(n); i++) n = `${base}-${i}`; return n; };
  const freePort = (from) => { let p = from; while (opt.ports.includes(p)) p++; return p; };
  function address() {
    const tpl = opt.templates.find((x) => x.id === pick.template);
    if (pick.domain) return `https://${pick.domain}`;
    return `${tpl.scheme ? tpl.scheme + "://" : ""}${pick.exposure === "lan" ? opt.lan_ip : "127.0.0.1"}:${pick.port}`;
  }
  function stepReview(message = null) {
    const tpl = opt.templates.find((x) => x.id === pick.template);
    pick.name = pick.name || freeName(BASE[pick.kind]);
    if (!tpl.extra_ports) pick.port = pick.port || freePort(tpl.port);
    const mem = tpl.memory_mb * 1048576;
    const addr = el("b", {}, address());
    const name = el("input", { type: "text", id: "s-name", maxlength: "40", autocomplete: "off", spellcheck: "false" });
    name.value = pick.name;
    const port = el("input", { type: "number", id: "s-port", min: "1024", max: "65535" });
    port.value = pick.port || "";
    port.addEventListener("input", () => { pick.port = Number(port.value); addr.textContent = address(); });
    const err = el("p", { class: "error", role: "alert" }, message);
    const go = button(t("create.make"), async (b) => {
      const n = name.value.trim(), p = tpl.extra_ports ? null : Number(port.value);
      const bad = !/^[a-z0-9][a-z0-9_-]*$/.test(n) ? "create.name_bad" : opt.names.includes(n) && n !== pick.retry ? "create.name_used"
        : p !== null && !(p >= 1024 && p <= 65535) ? "create.port_bad" : null;
      if (bad) { err.textContent = t(bad); adv.open = true; return; }
      Object.assign(pick, { name: n, port: p });
      b.disabled = true;
      try { await make(); } catch (e) { b.disabled = false; err.textContent = e.message; }
    }, "primary big");
    const adv = el("details", { class: "card spaced" }, el("summary", {}, t("create.advanced")),
      el("div", { class: "field" }, el("label", { for: "s-name" }, t("create.name")), name, el("small", { class: "muted" }, t("containers.f.name_help"))),
      tpl.extra_ports ? null : el("div", { class: "field" }, el("label", { for: "s-port" }, t("create.port")), port, el("small", { class: "muted" }, t("create.port_help"))));
    const row = (k, v) => [el("dt", {}, t(`create.r.${k}`)), el("dd", {}, v)];
    show(3, t("create.review"), el("section", { class: "card" }, el("h3", {}, t(`template.${pick.template}.name`)),
      el("div", { class: "diagram" }, tpl.diagram.flatMap((b, i) => [i ? el("span", { class: "arrow", "aria-hidden": "true" }, "→") : null, el("span", { class: "box" }, t(`create.box.${b}`))])),
      el("dl", { class: "kv" }, row("address", addr), row("who", t(`create.who.${pick.exposure}`)),
        row("memory", t("create.memory", { need: fmt.bytes(mem), free: fmt.bytes(opt.mem_available) })),
        pick.kind === "db" ? row("password", t("create.password_auto")) : []),
      opt.mem_available && mem > opt.mem_available ? el("p", { class: "warn-text" }, t("create.memory_low")) : null), adv, err,
      el("div", { class: "toolbar spaced-top" }, button(t("create.back"), pick.domain ? stepDomain : stepWho, ""), go));
  }

  async function make() {
    const body = { name: pick.name, template: pick.template, exposure: pick.exposure, port: pick.port ?? null, domain: pick.domain || null, source: pick.source || null };
    const job = (await send("/api/stacks/create", "POST", body)).data;
    show(3, t("create.making", { name: pick.name }));
    const area = el("div", {});
    box.append(area);
    const j = await watchJob(area, job);
    if (j.state === "success") { stepDone(); return; }
    box.querySelector("h2").textContent = t("create.failed", { name: pick.name });
    const old = pick.port;
    opt = (await getJSON("/api/create")).data;
    pick.retry = pick.name;   // 실패한 서비스는 같은 이름으로 다시 만들 수 있다
    const bar = el("div", { class: "toolbar spaced-top" });
    if (j.code === "port_in_use" && old) {
      const p = freePort(old + 1);
      bar.append(button(t("create.use_port", { port: p }), async () => { pick.port = p; await make(); }, "primary"));
    } else bar.append(button(t("create.retry"), make, "primary"));
    bar.append(button(t("create.change"), () => stepReview(), ""));
    box.append(bar);
  }

  // 5. 완료
  function stepDone() {
    const tpl = opt.templates.find((x) => x.id === pick.template), addr = address();
    show(4, t("create.finished"), el("section", { class: "card" }, el("p", {}, t("create.finished_body", { name: pick.name })), el("p", { class: "addr" }, addr),
      tpl.scheme ? el("a", { class: "btn primary big", href: addr, target: "_blank", rel: "noopener noreferrer" }, t("create.open")) : null,
      pick.kind === "db" ? secretBox(pick.name) : null, el("p", { class: "muted" }, t(pick.domain ? "create.note_domain" : `create.note_${pick.exposure}`)),
      pick.kind === "blog" ? el("p", {}, t("create.note_blog")) : null),
      el("div", { class: "toolbar spaced-top" }, el("a", { class: "btn", href: "/" }, t("create.home"))));
  }

  async function start() {
    const s = (await getJSON("/api/services")).data;
    if (s.state !== "ready") { location.href = "/"; return; }   // 도커가 없으면 첫 화면이 설치를 안내한다
    opt = (await getJSON("/api/create")).data;
    stepKind();
  }
  start().catch(showError);
})();
