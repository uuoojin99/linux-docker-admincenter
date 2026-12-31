"use strict";
// 볼륨의 파일: 보고, 올리고, 받는다. 상세의 '파일' 탭.
// opt: {service: 먼저 보일 서비스, view: 보기만, track(작업) → 끝난 작업}
window.DAC.filesBox = (box, name, server, opt = {}) => {
  const { t, el, fmt, fmtTime, button, request, getJSON, send, on, confirmSimple, form, toast } = window.DAC;
  const at = `/api/stacks/${encodeURIComponent(name)}`, u = (p) => on(p, server), PART = 768 * 1024, FILE = 20 * 2 ** 20, ALL = 100 * 2 ** 20, ZIP = /\.(zip|tar\.gz|tgz)$/i;
  let vols = [], vol = null, path = "", working = false, turn = 0;
  const pick = el("select", { id: `vol-${name}` }), crumbs = el("nav", { class: "crumbs", "aria-label": t("files.where") }), list = el("div", {}), note = el("div", { role: "status", class: "small" }), warn = el("div", {});
  const input = (attrs) => { const i = el("input", { type: "file", multiple: "", hidden: "", ...attrs }); i.addEventListener("change", () => { const got = [...i.files].map((f) => ({ file: f, path: f.webkitRelativePath || f.name })); i.value = ""; if (got.length) put(got); }); return i; };
  const one = input({}), dir = input({ webkitdirectory: "" }), bar = el("div", { class: "toolbar" }, button(t("files.add"), () => one.click(), "primary"), button(t("files.add_dir"), () => dir.click(), ""), one, dir);
  const drop = el("div", { class: "drop" }, crumbs, list, opt.view ? null : el("p", { class: "muted small drop-t" }, t("files.drop")));

  // ------------------------------------------------------------ 목록
  async function load(focus = false) {
    const mine = ++turn;
    crumbs.replaceChildren(...["", ...path.split("/").filter(Boolean)].flatMap((x, i, all) => {
      const to = all.slice(1, i + 1).join("/"), b = button(i ? x : vol.key, () => go(to), "link-btn");
      if (i === all.length - 1) b.setAttribute("aria-current", "page");
      return i ? [" / ", b] : [b];
    }));
    let d;
    try { d = (await getJSON(u(`${at}/files?volume=${encodeURIComponent(vol.key)}&path=${encodeURIComponent(path)}`))).data; } catch (err) { if (mine === turn) list.replaceChildren(el("p", { class: "error" }, err.message), button(t("services.retry"), () => load())); return; }
    if (mine !== turn) return;   // 그사이 다른 폴더를 열었다
    const rows = d.rows.map((f) => {
      const full = path ? `${path}/${f.name}` : f.name;
      const label = f.kind === "dir" ? button(`${f.name}/`, () => go(full), "link-btn") : f.kind === "file" && !opt.view ? button(f.name, () => get(full), "link-btn") : el("span", {}, f.name);
      if (f.kind === "file" && !opt.view) label.setAttribute("aria-label", t("files.get", { name: f.name }));
      return el("tr", {}, el("td", { class: "wrap-any" }, el("span", { "aria-hidden": "true" }, { dir: "▸ ", file: "", link: "↪ ", other: "? " }[f.kind]), label, ["link", "other"].includes(f.kind) ? el("small", { class: "muted" }, ` ${t(`files.${f.kind}`)}`) : null),
        el("td", { class: "n" }, f.size == null ? "" : fmt.bytes(f.size)), el("td", { class: "muted small" }, fmtTime(f.time)));
    });
    list.replaceChildren(rows.length ? el("table", { class: "data-table" }, el("tbody", {}, rows)) : el("p", { class: "muted" }, t("files.empty")), d.total > d.rows.length ? el("p", { class: "muted" }, t("files.more", { n: d.total, shown: d.rows.length })) : "");
    if (focus) crumbs.querySelector("[aria-current]")?.focus();
  }
  const go = (to) => { path = to; note.replaceChildren(); return load(true); };
  async function get(full) {
    note.textContent = t("files.getting");
    try {
      const d = (await send(u(`${at}/files/get`), "POST", { volume: vol.key, path: full })).data, a = el("a", { href: u(`/api/transfer/${d.id}`), download: d.file });
      document.body.append(a); a.click(); a.remove();
      note.textContent = "";
    } catch (err) { note.replaceChildren(el("span", { class: "error" }, err.message)); }
  }

  // ------------------------------------------------------------ 올리기: 조각으로 보내고, 다 보내면 실행기가 검사하고 넣는다
  async function put(got) {
    if (working || opt.view) return;
    const total = got.reduce((n, x) => n + x.file.size, 0);
    let unpack = false;
    if (got.length === 1 && ZIP.test(got[0].path)) {
      const v = await form({ title: got[0].path, submit: t("files.add"), fields: [{ name: "unpack", label: t("files.unpack"), type: "checkbox", value: true, help: t("files.unpack_help") }] });
      if (!v) return;
      unpack = v.unpack;
    }
    const big = got.find((x) => x.file.size > (unpack ? ALL : FILE));
    if (big || total > ALL || got.length > 1000) { note.replaceChildren(el("span", { class: "error", role: "alert" }, t(big ? "job.error.file_too_big" : total > ALL ? "job.error.files_too_big" : "job.error.files_too_many"), big ? ` (${big.path})` : "")); return; }
    const where = { volume: vol.key, path };
    let stop = false, sent = 0;
    const p = el("progress", { max: Math.max(1, total), "aria-label": t("files.sending") }), text = el("span", {}), cancel = button(t("common.cancel"), () => { stop = true; });
    working = true; bar.inert = true;
    note.replaceChildren(p, " ", text, " ", cancel);
    try {
      const id = (await send(u(`${at}/files/begin`), "POST", { ...where, unpack, files: got.map((x) => ({ path: x.path, size: x.file.size })) })).data.id;
      for (const [n, x] of got.entries()) for (let o = 0; o < x.file.size; o += PART) {
        if (stop) { note.textContent = t("files.cancelled"); send(u(`/api/transfer/${id}`), "DELETE").catch(() => {}); return; }
        await request(u(`/api/transfer/${id}/${n}?offset=${o}`), { method: "POST", body: await x.file.slice(o, o + PART).arrayBuffer(), headers: { "Content-Type": "application/octet-stream" } });
        sent += Math.min(PART, x.file.size - o); p.value = sent;
        text.textContent = `${fmt.bytes(sent)} / ${fmt.bytes(total)}`;
      }
      cancel.remove();
      const run = async (replace) => opt.track(await send(u(`${at}/files/put`), "POST", { ...where, id, replace }));
      let j = await run(false);
      if (j.code === "file_exists") {
        if (!await confirmSimple(t("files.replace_title"), el("div", {}, el("p", {}, t("files.replace")), el("pre", {}, j.detail)), t("files.replace_ok"), true)) { note.textContent = t("files.cancelled"); send(u(`/api/transfer/${id}`), "DELETE").catch(() => {}); return; }
        j = await run(true);
      }
      if (j.state === "success") { note.textContent = ""; toast(t("files.done", { n: j.result.files })); }
      else note.replaceChildren(el("span", { class: "error", role: "alert" }, t(`job.error.${j.code}`), j.detail ? ` (${j.detail})` : ""));
    } catch (err) { note.replaceChildren(el("span", { class: "error", role: "alert" }, err.message)); } finally { working = false; bar.inert = false; if (box.isConnected) load(); }
  }
  // 끌어다 놓은 폴더 안까지 모은다
  async function entries(items) {
    const out = [], walk = async (e, at_) => {
      if (e.isFile) out.push({ file: await new Promise((a, b) => e.file(a, b)), path: at_ + e.name });
      else for (const r = e.createReader(); ;) { const l = await new Promise((a, b) => r.readEntries(a, b)); if (!l.length || out.length > 1000) break; for (const x of l) await walk(x, `${at_}${e.name}/`); }
    };
    for (const e of items.map((i) => i.webkitGetAsEntry?.()).filter(Boolean)) await walk(e, "");
    return out;
  }
  if (!opt.view) {
    const over = (yes) => (e) => { if (!e.dataTransfer?.types.includes("Files")) return; e.preventDefault(); drop.classList.toggle("over", yes && !bar.hidden); };
    drop.addEventListener("dragover", over(true));
    drop.addEventListener("dragleave", over(false));
    drop.addEventListener("drop", async (e) => { over(false)(e); if (bar.hidden) return; const got = await entries([...e.dataTransfer.items]); if (got.length) put(got); });
  }

  // ------------------------------------------------------------ 볼륨 고르기
  function show() {
    vol = vols.find((v) => v.key === pick.value); path = "";
    const db = vol.databases;
    bar.hidden = !!opt.view || db.length > 0;
    drop.querySelector(".drop-t")?.toggleAttribute("hidden", bar.hidden);
    warn.replaceChildren(db.length && !opt.view ? el("div", { class: "prob warn" }, el("b", {}, t("files.db", { names: db.join(", ") })), el("p", {}, t("files.db_body"))) : "", opt.view ? el("p", { class: "muted small" }, t("files.view")) : "");
    note.replaceChildren(); list.replaceChildren(el("p", { class: "muted" }, t("common.loading")));
    load();
  }
  (async () => {
    box.replaceChildren(el("p", { class: "muted" }, t("common.loading")));
    try { vols = (await getJSON(u(`${at}/folders`))).data; } catch (err) { box.replaceChildren(el("p", { class: "error" }, err.code === "unknown_action" ? t("files.old_node") : err.message)); return; }
    if (!vols.length) { box.replaceChildren(el("p", { class: "muted" }, t("files.no_volume"))); return; }
    pick.replaceChildren(...vols.map((v) => el("option", { value: v.key }, `${v.key} → ${v.used.map((x) => `${x.service}:${x.target}`).join(", ") || t("box.none")}`)));
    pick.value = (vols.find((v) => v.used.some((x) => x.service === opt.service)) || vols[0]).key;
    pick.addEventListener("change", show);
    box.replaceChildren(el("div", { class: "f ed-name" }, el("label", { for: pick.id }, t("files.volume")), pick), warn, bar, note, drop);
    show();
  })();
};
