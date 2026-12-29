"use strict";
// 컨테이너: 목록·검색, 일괄 작업(미리보기 → 항목별 결과), 상세 정보, 실시간 로그, 만들기.
(() => {
  const { t, el, chip, fmt, getJSON, send, showError, act, form, confirmTyped, confirmSimple } = window.DAC;
  const box = document.getElementById("containers");
  const detailBox = document.getElementById("detail");
  const resultBox = document.getElementById("results");
  const KIND = { running: "good", restarting: "danger", dead: "danger", paused: "warn" };
  const UP = ["running", "paused", "restarting"];
  let rows = [];
  const picked = new Set();
  const filter = { q: "", state: "" };

  const button = (label, fn, cls = "small-btn") => {
    const b = el("button", { type: "button", class: `btn ${cls}` }, label);
    b.addEventListener("click", () => Promise.resolve(fn()).catch(showError));
    return b;
  };
  const stateChip = (c) => [chip(t(`containers.state.${c.state}`), KIND[c.state] || ""),
    c.health ? chip(t(`containers.health.${c.health}`), c.health === "unhealthy" ? "danger" : c.health === "healthy" ? "good" : "") : null];
  const portText = (p) => `${p.ip === "0.0.0.0" || p.ip === "::" || !p.ip ? "*" : p.ip}:${p.public} → ${p.private}/${p.proto}`;
  const portList = (ports) => [...new Set(ports.map(portText))].join(", ");

  // ------------------------------------------------------------ 일괄 작업
  // 실행하지 않을 이유. 없으면 null
  function skip(op, c, d) {
    if (!d) return "gone";
    if (op === "stop" && !UP.includes(c.state)) return "stopped";
    if (op === "start" && c.state === "running") return "running";
    if (op !== "stop" && op !== "remove" && d.restricted.length) return "restricted";
    if (op === "remove" && UP.includes(c.state)) return "must_stop";
    return null;
  }
  // 네 개씩 나눠 실행하고, 하나가 실패해도 나머지를 계속한다
  async function pool(items, fn) {
    const left = items.slice();
    await Promise.all(Array.from({ length: 4 }, async () => { while (left.length) await fn(left.shift()); }));
  }
  async function bulk(op) {
    const list = rows.filter((c) => picked.has(c.id));
    const info = {};
    await pool(list, async (c) => { info[c.id] = await getJSON(`/api/containers/${c.id}`).then((r) => r.data, () => null); });
    const plan = list.map((c) => ({ c, why: skip(op, c, info[c.id]) })).sort((a, b) => !!b.why - !!a.why);   // 건너뛰는 것을 먼저 보여 준다
    const todo = plan.filter((p) => !p.why);
    const effect = (p) => p.why ? t(`containers.skip.${p.why}`)
      : op === "stop" || op === "restart" ? [t(`containers.effect.${op}`), p.c.ports.length ? t("containers.effect.ports", { ports: portList(p.c.ports) }) : "",
        info[p.c.id].restricted.length ? t("containers.effect.no_return") : ""].filter(Boolean).join(" ") : t(`containers.effect.${op}`);
    const table = el("div", { class: "table-wrap log-pre" }, el("table", { class: "data-table" }, el("tbody", {},
      plan.map((p) => el("tr", {}, el("td", {}, el("b", {}, p.c.name)), el("td", { class: p.why ? "muted" : "" }, effect(p)))))));
    const title = t(`containers.bulk.${op}`, { n: todo.length });
    const intro = el("div", {}, plan.length > todo.length ? el("p", {}, t("containers.skipping", { n: plan.length - todo.length })) : null, table);
    if (!todo.length) { await form({ title: t("containers.nothing"), intro, fields: [], submit: t("common.close"), noCancel: true, wide: true }); return; }
    const ok = op === "remove" ? await confirmTyped({ title, message: intro, expect: t("common.delete"), submit: title })
      : await form({ title, intro, fields: [], submit: title, danger: op === "stop", wide: true });
    if (!ok) return;

    const cells = new Map(todo.map((p) => [p.c.id, el("td", {}, t("containers.result.wait"))]));
    const summary = el("p", {});
    let good = 0, failed = 0;
    const count = () => { summary.textContent = t("containers.result.summary", { total: todo.length, ok: good, fail: failed }); };
    count();
    resultBox.replaceChildren(el("section", { class: "card spaced" }, el("h2", {}, title), summary,
      el("div", { class: "table-wrap log-pre" }, el("table", { class: "data-table" }, el("tbody", {},
        todo.map((p) => el("tr", {}, el("td", {}, el("b", {}, p.c.name)), cells.get(p.c.id)))))),
      button(t("common.close"), () => resultBox.replaceChildren())));
    await pool(todo, async ({ c }) => {
      const cell = cells.get(c.id);
      cell.textContent = t("containers.result.run");
      try {
        await send(`/api/containers/${c.id}/${op}`, "POST", op === "remove" ? { confirm: c.name } : {});
        good++; cell.replaceChildren(chip(t("containers.result.ok"), "good"));
      } catch (err) { failed++; cell.replaceChildren(chip(t("containers.result.fail"), "danger"), " ", err.message); }
      count();
    });
    picked.clear();
    await load();
  }

  // ------------------------------------------------------------ 상세 정보와 로그
  let logs = null;
  function closeDetail() { if (logs) logs.close(); logs = null; detailBox.replaceChildren(); }

  function logCard(c) {
    const pre = el("pre", { class: "log-pre", tabindex: "0", "aria-label": t("containers.logs") });
    const status = el("span", { class: "muted small", "aria-live": "polite" });
    const follow = el("input", { type: "checkbox" });
    follow.checked = true;
    logs = new EventSource(`/api/containers/${c.id}/logs?tail=200`);
    logs.onopen = () => { pre.replaceChildren(); status.textContent = t("containers.logs_live"); };
    logs.onmessage = (e) => {
      const ev = JSON.parse(e.data);
      if (ev.event === "line") {
        pre.append(el("span", { class: ev.stream === "stderr" ? "log-err" : "" }, ev.line + "\n"));
        while (pre.childNodes.length > 2000) pre.firstChild.remove();
        if (follow.checked) pre.scrollTop = pre.scrollHeight;
      } else if (ev.event === "end" || ev.event === "closed" || ev.event === "error") {
        e.target.close();
        status.textContent = ev.error || t("containers.logs_end");
      }
    };
    logs.onerror = (e) => { status.textContent = t(e.target.readyState === EventSource.CLOSED ? "containers.logs_failed" : "containers.logs_retry"); };
    return el("section", { class: "card spaced" }, el("h2", {}, t("containers.logs")),
      el("div", { class: "toolbar" }, el("label", {}, follow, " ", t("containers.logs_follow")), button(t("containers.logs_clear"), () => pre.replaceChildren()), status), pre);
  }

  async function detail(id) {
    closeDetail();
    const c = (await getJSON(`/api/containers/${id}`)).data;
    const again = async () => { await load(); await detail(id); };
    const run = (op, body = {}) => act(send(`/api/containers/${c.id}/${op}`, "POST", body), again);
    const running = c.state === "running", stopped = !UP.includes(c.state);
    const kv = (k, v) => v == null || v === "" ? [] : [el("dt", {}, t(`containers.d.${k}`)), el("dd", {}, v)];
    const buttons = [
      stopped && !c.restricted.length ? button(t("containers.op.start"), () => run("start"), "primary") : null,
      running ? button(t("containers.op.stop"), async () => {
        if (await confirmSimple(t("containers.op.stop"), [t("containers.effect.stop"), c.restricted.length ? t("containers.effect.no_return") : ""].join(" "), t("containers.op.stop"), true)) await run("stop");
      }) : null,
      running && !c.restricted.length ? button(t("containers.op.restart"), () => run("restart")) : null,
      running ? button(t("containers.op.pause"), () => run("pause")) : null,
      c.state === "paused" ? button(t("containers.op.unpause"), () => run("unpause"), "primary") : null,
      !stopped ? button(t("containers.op.kill"), async () => { if (await confirmSimple(t("containers.op.kill"), t("containers.kill_body"), t("containers.op.kill"), true)) await run("kill"); }) : null,
      button(t("containers.op.update"), async () => {
        const v = await form({ title: t("containers.op.update"), intro: t("containers.update_body"), submit: t("common.apply"), fields: [
          { name: "memory_mb", label: t("containers.f.memory"), type: "number", value: c.memory ? Math.round(c.memory / 1048576) : "", attrs: { min: "6" } },
          { name: "cpus", label: t("containers.f.cpus"), type: "number", value: c.cpus || "", attrs: { min: "0.01", step: "0.01" } },
          { name: "restart", label: t("containers.f.restart"), type: "select", value: c.restart, options: restartOptions() }] });
        if (v) await run("update", { memory_mb: v.memory_mb ? Number(v.memory_mb) : null, cpus: v.cpus ? Number(v.cpus) : null, restart: v.restart });
      }),
      c.stack ? null : button(t("containers.op.rename"), async () => {
        const v = await form({ title: t("containers.op.rename"), fields: [{ name: "name", label: t("containers.f.name"), value: c.name, required: true }] });
        if (v && v.name !== c.name) await run("rename", v);
      }),
      stopped ? button(t("common.delete"), async () => {
        const v = await confirmTyped({ title: t("containers.op.remove"), message: t("containers.effect.remove"), expect: c.name });
        if (v && await act(send(`/api/containers/${c.id}/remove`, "POST", v))) { closeDetail(); await load(); }
      }, "small-btn danger") : null,
      button(t("common.close"), closeDetail)];
    detailBox.replaceChildren(el("section", { class: "card" }, el("h2", {}, c.name, " ", stateChip(c)),
      c.restricted.length ? el("p", { class: "warn-text" }, t("containers.restricted"), " ", c.restricted.map((r) => t(`policy.${r}`)).join(" ")) : null,
      el("div", { class: "toolbar" }, buttons),
      el("dl", { class: "kv" }, kv("image", c.image), kv("error", c.error), kv("exit_code", stopped && c.exit_code != null ? `${c.exit_code}${c.oom ? ` (${t("containers.oom")})` : ""}` : null),
        kv("started", c.started && !c.started.startsWith("0001") ? new Date(c.started).toLocaleString() : null), kv("restart", t(`containers.restart.${c.restart}`)),
        kv("memory", c.memory ? fmt.bytes(c.memory) : t("containers.unlimited")), kv("cpus", c.cpus || t("containers.unlimited")),
        kv("ports", portList(c.ports)), kv("networks", c.networks.map((n) => n.ip ? `${n.name} (${n.ip})` : n.name).join(", ")),
        kv("mounts", c.mounts.map((m) => `${m.source} → ${m.target}${m.writable ? "" : ` (${t("containers.readonly")})`}`).join(", ")),
        kv("env", c.env.length ? c.env.join(", ") : null), kv("stack", c.stack))), logCard(c));
    detailBox.scrollIntoView({ block: "start" });
  }

  // ------------------------------------------------------------ 만들기
  const restartOptions = () => ["unless-stopped", "always", "on-failure", "no"].map((v) => ({ value: v, label: t(`containers.restart.${v}`) }));
  // 한 줄에 하나씩 적은 값을 나눈다. 모양이 다르면 오류
  function lines(text, regex, map, key) {
    return text.split("\n").map((s) => s.trimEnd()).filter(Boolean).map((s) => {
      const m = regex.exec(s);
      if (!m) throw new Error(t("containers.bad_line", { field: t(`containers.f.${key}`), line: key === "env" ? s.split("=")[0] : s }));
      return map(m);
    });
  }
  const parse = (v) => ({ name: v.name, image: v.image, exposure: v.exposure, restart: v.restart,
    ports: lines(v.ports, /^\s*(\d+):(\d+)(?:\/(tcp|udp))?$/, (m) => ({ host: Number(m[1]), container: Number(m[2]), proto: m[3] || "tcp" }), "ports"),
    env: lines(v.env, /^([A-Za-z_]\w*)=(.*)$/, (m) => ({ name: m[1], value: m[2] }), "env"),
    volumes: lines(v.volumes, /^\s*([a-z0-9][a-z0-9_-]*):(\/\S+)$/, (m) => ({ key: m[1], target: m[2] }), "volumes"),
    memory_mb: v.memory_mb ? Number(v.memory_mb) : null, cpus: null });

  async function create() {
    const tags = (await getJSON("/api/images")).data.flatMap((i) => i.tags).sort();
    if (!tags.length) {
      if (await confirmSimple(t("containers.create"), t("containers.no_images"), t("module.images.name"))) location.href = "/images";
      return;
    }
    const v = await form({ title: t("containers.create"), submit: t("containers.create"),
      validate: (x) => { try { parse(x); return null; } catch (err) { return err.message; } },
      fields: [
        { name: "name", label: t("containers.f.name"), required: true, help: t("containers.f.name_help") },
        { name: "image", label: t("containers.f.image"), type: "select", options: tags.map((x) => ({ value: x })) },
        { name: "ports", label: t("containers.f.ports"), type: "textarea", placeholder: "8080:80", help: t("containers.f.ports_help") },
        { name: "exposure", label: t("containers.f.exposure"), type: "select", value: "local", options: ["local", "internet"].map((x) => ({ value: x, label: t(`containers.exposure.${x}`) })) },
        { name: "volumes", label: t("containers.f.volumes"), type: "textarea", placeholder: "data:/var/lib/data", help: t("containers.f.volumes_help") },
        { name: "env", label: t("containers.f.env"), type: "textarea", placeholder: "TZ=Asia/Seoul", help: t("containers.f.env_help") },
        { name: "memory_mb", label: t("containers.f.memory"), type: "number", value: "512", attrs: { min: "6" } },
        { name: "restart", label: t("containers.f.restart"), type: "select", value: "unless-stopped", options: restartOptions() }] });
    if (!v) return;
    const body = parse(v);
    if (body.exposure === "internet" && body.ports.length && !await confirmSimple(t("containers.public_title"), t("containers.public_body"), t("containers.create"), true)) return;
    const r = await act(send("/api/containers", "POST", body), load);
    if (r) await detail(r.data.id);
  }

  // ------------------------------------------------------------ 목록
  const bulkBar = el("div", { class: "toolbar" });
  const tableBox = el("div", {});
  function renderBulk() {
    bulkBar.replaceChildren(el("span", { class: "muted" }, t("containers.picked", { n: picked.size })),
      ...["start", "stop", "restart", "remove"].map((op) => {
        const b = button(op === "remove" ? t("common.delete") : t(`containers.op.${op}`), () => bulk(op), op === "remove" ? "small-btn danger" : "small-btn");
        b.disabled = !picked.size;
        return b;
      }));
  }
  function renderTable() {
    const q = filter.q.toLowerCase();
    const shown = rows.filter((c) => (!filter.state || (filter.state === "unhealthy" ? c.health === "unhealthy" : filter.state === "running" ? c.state === "running" : c.state !== "running"))
      && [c.name, c.image, c.stack || ""].some((s) => s.toLowerCase().includes(q)));
    const all = el("input", { type: "checkbox", "aria-label": t("containers.pick_all") });
    all.checked = shown.length > 0 && shown.every((c) => picked.has(c.id));
    all.addEventListener("change", () => { shown.forEach((c) => all.checked ? picked.add(c.id) : picked.delete(c.id)); renderTable(); });
    tableBox.replaceChildren(shown.length ? el("section", { class: "card table-wrap" }, el("table", { class: "data-table" },
      el("thead", {}, el("tr", {}, el("th", {}, all), ["name", "state", "image", "ports", "stack"].map((k) => el("th", {}, t(`containers.d.${k}`))))),
      el("tbody", {}, shown.map((c) => {
        const cb = el("input", { type: "checkbox", "aria-label": c.name });
        cb.checked = picked.has(c.id);
        cb.addEventListener("change", () => { if (cb.checked) picked.add(c.id); else picked.delete(c.id); renderBulk(); all.checked = shown.every((x) => picked.has(x.id)); });
        return el("tr", {}, el("td", {}, cb), el("td", {}, button(c.name, () => detail(c.id), "link-btn")), el("td", {}, stateChip(c)),
          el("td", {}, c.image), el("td", {}, portList(c.ports)), el("td", {}, c.stack || ""));
      })))) : el("section", { class: "card" }, el("p", {}, t(rows.length ? "containers.no_match" : "containers.none"))));
    renderBulk();
  }
  async function load() {
    rows = (await getJSON("/api/containers")).data.sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
    for (const id of [...picked]) if (!rows.some((c) => c.id === id)) picked.delete(id);
    renderTable();
  }

  const search = el("input", { type: "search", placeholder: t("containers.search"), "aria-label": t("containers.search") });
  search.addEventListener("input", () => { filter.q = search.value; renderTable(); });
  const states = el("select", { "aria-label": t("containers.d.state") }, ["", "running", "stopped", "unhealthy"].map((s) => el("option", { value: s }, t(`containers.filter.${s || "all"}`))));
  states.addEventListener("change", () => { filter.state = states.value; renderTable(); });
  box.replaceChildren(el("div", { class: "toolbar" }, button(t("containers.create"), create, "primary"), search, states), bulkBar, tableBox);
  document.getElementById("refresh").addEventListener("click", () => load().catch(showError));
  window.addEventListener("pagehide", closeDetail);
  load().catch(showError);
})();
