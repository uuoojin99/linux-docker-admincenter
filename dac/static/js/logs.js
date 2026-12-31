"use strict";
// 로그 화면. 컨테이너 하나와 묶음 전체가 함께 쓴다. 묶음도 실시간 연결은 하나만 쓴다 (중개 서비스가 합쳐서 준다).
window.DAC.logBox = (body, { path, old = null, server, prefix = "" }) => {
  const { t, el, button, on, store, toast, copyText } = window.DAC, KEEP = 5000;
  const pre = el("pre", { class: "logs", tabindex: "0", "aria-label": t("containers.logs") }), note = el("span", { class: "muted small", "aria-live": "polite" }), warn = el("p", { class: "muted small", hidden: "" });
  const q = el("input", { type: "search", placeholder: t("box.log_find"), "aria-label": t("box.log_find") }), follow = el("input", { type: "checkbox" }), times = el("input", { type: "checkbox" });
  const period = el("select", { "aria-label": t("logs.period") }, [["", "logs.recent"], [10, "logs.m10"], [60, "logs.h1"], [1440, "logs.d1"], [10080, "logs.d7"]].map(([v, k]) => el("option", { value: v }, t(k))));
  follow.checked = true;
  times.checked = !!store.get("logtimes", false);
  let lines = [], waiting = [], es = null, legacy = false, tints = new Map();
  const two = (n) => String(n).padStart(2, "0");
  const stamp = (ms) => { const d = new Date(ms); return `${two(d.getMonth() + 1)}-${two(d.getDate())} ${two(d.getHours())}:${two(d.getMinutes())}:${two(d.getSeconds())} `; };
  const short = (n) => (prefix && n.startsWith(prefix) ? n.slice(prefix.length) : n);
  const tint = (n) => { if (!tints.has(n)) tints.set(n, tints.size % 6); return tints.get(n); };
  const hit = (l) => `${l.name || ""} ${l.line}`.toLowerCase().includes(q.value.toLowerCase());
  const plain = (l) => `${times.checked && l.at ? stamp(l.at) : ""}${l.name ? `${short(l.name)} | ` : ""}${l.line}`;
  const row = (l) => el("span", { class: l.stream === "stderr" ? "log-err" : "" }, times.checked && l.at ? el("span", { class: "log-at" }, stamp(l.at)) : null, l.name ? el("b", { class: `log-n n${tint(l.name)}` }, `${short(l.name)} | `) : null, `${l.line}\n`);
  const redraw = () => { pre.replaceChildren(...lines.filter(hit).map(row)); if (follow.checked) pre.scrollTop = pre.scrollHeight; };
  const flush = () => {   // 로그가 쏟아져도 한 화면에 한 번만 그린다
    const add = waiting.slice(-KEEP); waiting = [];
    lines = lines.concat(add).slice(-KEEP);
    pre.append(...add.filter(hit).map(row));
    while (pre.childNodes.length > KEEP) pre.firstChild.remove();
    if (follow.checked) pre.scrollTop = pre.scrollHeight;
  };
  const query = () => (period.value ? `minutes=${period.value}` : "");
  function start() {
    es?.close();
    lines = []; waiting = []; pre.replaceChildren(); warn.hidden = true;
    note.textContent = t("common.loading");
    const mine = es = new EventSource(on(legacy ? `${old}?tail=300` : `${path}?${query() || "tail=300"}`, server));
    es.onopen = () => { lines = []; waiting = []; pre.replaceChildren(); note.textContent = t("containers.logs_live"); };
    es.onmessage = (e) => {
      if (mine !== es) return;
      const ev = JSON.parse(e.data);
      if (ev.event === "line") { if (waiting.push(ev) === 1) requestAnimationFrame(flush); }
      else if (ev.event === "start") { warn.hidden = !ev.skipped?.length; warn.textContent = ev.skipped?.length ? t("logs.skipped", { names: ev.skipped.map(short).join(", ") }) : ""; }
      else if (ev.code === "unknown_action" && !legacy) {   // 예전 버전의 노드: 하나짜리 로그만 예전 방식으로 본다
        mine.close();
        if (!old) { note.textContent = t("logs.old_node"); return; }
        legacy = true;
        for (const x of [period, times, save]) x.disabled = true;
        start();
      } else if (["end", "closed", "error"].includes(ev.event) || ev.ok === false) { mine.close(); note.textContent = ev.error || t("containers.logs_end"); }
    };
    es.onerror = () => { if (mine === es) note.textContent = t(mine.readyState === EventSource.CLOSED ? "containers.logs_failed" : "containers.logs_retry"); };
  }
  const copy = button(t("logs.copy"), async () => { const l = lines.filter(hit); toast(t(await copyText(l.map(plain).join("\n")) ? "logs.copied" : "secret.copy_failed", { n: l.length })); }, "small-btn");
  const save = button(t("logs.save"), () => { const a = el("a", { href: on(`${path}/file${query() ? `?${query()}` : ""}`, server), download: "" }); document.body.append(a); a.click(); a.remove(); }, "small-btn");
  save.title = t("logs.save_help");
  q.addEventListener("input", redraw);
  times.addEventListener("change", () => { store.set("logtimes", times.checked); redraw(); });
  period.addEventListener("change", start);
  body.replaceChildren(el("div", { class: "bar log-bar" }, q, period, el("label", { class: "chk" }, times, t("logs.times")), el("label", { class: "chk" }, follow, t("containers.logs_follow")), copy, save, note), warn, pre);
  return { start, close: () => es?.close(), offline: () => { note.textContent = t("containers.logs_failed"); for (const x of [period, copy, save]) x.disabled = true; } };
};
