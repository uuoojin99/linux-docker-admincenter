/* 첫 화면(상자·묶음·연결선), 상세 패널, 만들기. 모두 가짜 동작이다. */
"use strict";
const $ = s => document.querySelector(s), page = $("#page"), panel = $("#panel");
const ui = { q: "", srv: "", st: "", lines: false, sel: null, tab: "sum", hover: null, page: "boxes", dirty: false, ed: null, folded: new Set(), log: [["10:41", "admin", "home-server", "blog-web", "재시작"], ["10:32", "-", "nas", "-", "연결 끊김"]] };
const byId = id => BOX.find(c => c.id === id), srvOf = id => SERVERS.find(s => s.id === id);
const now = () => new Date().toTimeString().slice(0, 5);
const record = (c, what) => ui.log.unshift([now(), "admin", c.srv, c.name, what]);

function toast(msg, bad) { const d = document.createElement("div"); d.className = "toast" + (bad ? " fail" : ""); d.textContent = msg; $("#toasts").append(d); setTimeout(() => d.remove(), 5000); }

/* 상태: 모양 + 글자 + 색 */
function status(c) {
  if (c.busy) return ["busy", "◌", c.busy];
  if (!srvOf(c.srv).on) return ["off", "?", "알 수 없음"];
  if (c.state !== "running") return c.problem ? ["bad", "✕", c.problem[0]] : ["stop", "■", "중지됨"];
  if (c.problem) return [c.health === "unhealthy" ? "bad" : "warn", c.health === "unhealthy" ? "✕" : "!", c.problem[0]];
  return ["ok", "●", "실행 중"];
}
const LAB = { local: "서버 안", lan: "같은 망", internet: "인터넷" };
const spark = (h, w, H) => { const v = h.slice(-24), m = Math.max(5, ...v); return `<svg class="spark" viewBox="0 0 ${w} ${H}" width="${w}" height="${H}" aria-hidden="true"><polyline points="${v.map((x, i) => `${(i * w / 23).toFixed(1)},${(H - 2 - x / m * (H - 4)).toFixed(1)}`).join(" ")}"/></svg>`; };
const joined = (a, b) => a.id !== b.id && a.srv === b.srv && a.nets.some(n => b.nets.includes(n) && n !== "bridge");

function cardInner(c) {
  const [cls, ic, txt] = status(c), run = c.state === "running", pct = c.lim ? Math.min(100, c.mem / c.lim * 100) : 0;
  return `<span class="c-top"><i class="st ${cls}" aria-hidden="true">${ic}</i><b>${esc(c.name)}</b></span>
  ${cls === "ok" ? `<span class="sr">실행 중</span>` : `<span class="c-msg ${cls}">${esc(txt)}</span>${!run && !c.busy ? `<small class="muted">${c.since === "방금" ? c.since : c.since + " 전"}</small>` : ""}`}
  ${run ? `<span class="c-row"><span>CPU <b class="n">${c.cpu.toFixed(1)}%</b></span>${spark(c.hist, 72, 18)}</span>
  <span class="c-row"><span>메모리 <b class="n">${Math.round(c.mem)}</b>${c.lim ? ` / ${mb(c.lim)}` : "MB"}</span></span>${c.lim ? `<span class="meter ${pct > 90 ? "critical" : pct > 80 ? "warning" : ""}"><span style="width:${pct}%"></span></span>` : ""}` : ""}
  <span class="c-ports">${c.ports.length ? c.ports.map(p => `<span class="port-tag ${p[2]}">:${p[0]} <small>${LAB[p[2]]}</small></span>`).join("") : `<small class="muted">외부 접속 없음</small>`}</span>`;
}
const card = c => `<button type="button" class="box ${status(c)[0]}" data-id="${c.id}" aria-pressed="${ui.sel === c.id}">${cardInner(c)}</button>`;

function shown(c) {
  if (ui.srv && c.srv !== ui.srv) return false;
  if (ui.st === "run" && c.state !== "running" || ui.st === "stop" && c.state === "running" || ui.st === "prob" && !c.problem) return false;
  return !ui.q || (c.name + c.proj + (c.image || c.yaml)).toLowerCase().includes(ui.q.toLowerCase());
}
function drawBoxes() {
  const probs = BOX.filter(c => c.problem && srvOf(c.srv).on).length;
  page.innerHTML = `<div class="bar"><input type="search" id="q" placeholder="이름, 이미지 찾기" aria-label="컨테이너 찾기" value="${esc(ui.q)}">
    <select id="f-srv" aria-label="서버"><option value="">모든 서버</option>${SERVERS.map(s => `<option ${ui.srv === s.id ? "selected" : ""}>${s.id}</option>`).join("")}</select>
    <div class="seg" role="group" aria-label="상태">${[["", "전체"], ["run", "실행"], ["stop", "중지"], ["prob", `문제 ${probs}`]].map(([k, t]) => `<button type="button" class="seg-item ${ui.st === k ? "on" : ""}" data-st="${k}" aria-pressed="${ui.st === k}">${t}</button>`).join("")}</div>
    <label class="chk lines-t" title="선은 같은 네트워크라 연결할 수 있다는 뜻입니다"><input type="checkbox" id="lines" ${ui.lines ? "checked" : ""}> 연결선 모두 보기</label>
    <button type="button" class="btn primary" id="new">+ 만들기</button></div><div id="servers"></div>`;
  drawServers();
}
function drawServers() {
  const el = $("#servers"); if (!el) return;
  el.innerHTML = SERVERS.filter(s => !ui.srv || s.id === ui.srv).map(s => {
    const all = BOX.filter(c => c.srv === s.id), cs = all.filter(shown); if (!cs.length && (ui.q || ui.st)) return "";
    const run = all.filter(c => c.state === "running").length, groups = [...new Set(cs.filter(c => c.proj).map(c => c.proj))];
    const g = p => { const m = cs.filter(c => c.proj === p).sort((a, b) => a.tier - b.tier), up = m.some(c => c.state === "running"), f = ui.folded.has(s.id + p);
      return `<div class="grp" role="group" aria-label="묶음 ${esc(p)}"><div class="grp-h"><button type="button" class="fold" data-fold="${s.id + p}" aria-expanded="${!f}">${f ? "▸" : "▾"} ${esc(p)} <small class="muted">${m.length}</small></button>${s.on ? `<button type="button" class="btn small-btn" data-grp="${esc(p)}" data-srv="${s.id}" data-op="${up ? "stop" : "start"}">${up ? "모두 중지" : "모두 시작"}</button>` : ""}</div>${f ? "" : `<div class="cards">${m.map(card).join("")}</div>`}</div>`; };
    return `<section class="srv ${s.on ? "" : "lost"}" data-srv="${s.id}"><div class="srv-h"><h2>${s.id}</h2>${s.on ? `<span class="srv-m">CPU <b class="n">${s.cpu}%</b></span><span class="srv-m">메모리 <b class="n">${s.mem} / ${s.memMax}GB</b></span><span class="srv-m">디스크 <b class="n">${s.disk}%</b></span><span class="muted">실행 ${run} · 중지 ${all.length - run}</span>`
      : `<span class="lost-t">✕ 연결 끊김 · 아래는 ${s.seen}에 마지막으로 본 모습입니다</span><button type="button" class="btn small-btn" data-re="${s.id}">다시 연결</button>`}</div>
      <div class="area"><svg class="wires" aria-hidden="true"></svg>${groups.map(g).join("")}${cs.some(c => !c.proj) ? `<div class="cards loose">${cs.filter(c => !c.proj).map(card).join("")}</div>` : ""}</div></section>`;
  }).join("") || `<p class="card muted">조건에 맞는 컨테이너가 없습니다.</p>`;
  wires();
}

/* 연결선: 상자 뒤로 지나가고, 고른 상자의 것만 보여 준다 */
function wires() {
  const foc = ui.hover || ui.sel, f = foc && byId(foc);
  document.querySelectorAll(".box").forEach(b => { const c = byId(b.dataset.id); b.classList.toggle("near", !!f && joined(f, c)); b.classList.toggle("sel", c.id === ui.sel); });
  document.querySelectorAll(".loose").forEach(l => l.classList.toggle("beside", l.offsetTop === 0 && l.parentElement.querySelector(".grp") !== null));
  document.querySelectorAll(".area").forEach(a => {
    const svg = a.querySelector(".wires"), o = a.getBoundingClientRect(), els = [...a.querySelectorAll(".box")], out = [];
    if (!ui.lines && (!f || !els.some(e => e.dataset.id === f.id))) { svg.innerHTML = ""; return; }
    const R = new Map(els.map(e => { const r = e.getBoundingClientRect(); return [e.dataset.id, { l: r.left - o.left, r: r.right - o.left, t: r.top - o.top, b: r.bottom - o.top, x: (r.left + r.right) / 2 - o.left, y: (r.top + r.bottom) / 2 - o.top }]; }));
    els.forEach((e, i) => els.slice(i + 1).forEach(e2 => {
      const c1 = byId(e.dataset.id), c2 = byId(e2.dataset.id); if (!joined(c1, c2)) return;
      const hot = f && (f === c1 || f === c2); if (!hot && !ui.lines) return;
      let A = R.get(c1.id), B = R.get(c2.id); if (A.l > B.l) [A, B] = [B, A];
      const same = Math.abs(A.t - B.t) < 4; let d;
      if (same && B.l - A.r < 60) d = `M${A.r} ${A.t + 24}H${B.l}`;
      else if (same) { const y = Math.max(A.b, B.b) + 7; d = `M${A.x} ${A.b}V${y - 5}q0 5 5 5H${B.x - 5}q5 0 5 -5V${B.b}`; }
      else { if (A.t > B.t) [A, B] = [B, A]; const y = (A.b + B.t) / 2; d = `M${A.x} ${A.b}C${A.x} ${y + 8} ${B.x} ${y - 8} ${B.x} ${B.t}`; }
      out.push([hot, d]);
    }));
    svg.innerHTML = out.sort((a, b) => a[0] - b[0]).map(([h, d]) => `<path d="${d}" class="${h ? "hot" : ""}"/>`).join("");
  });
}

/* ---------------- 상세 ---------------- */
const TABS = { sum: "요약", logs: "로그", edit: "편집", bk: "백업" };
function openPanel(id, tab) { leave(() => { ui.sel = id; ui.tab = tab || (ui.sel === id ? ui.tab : "sum"); if (ui.tab === "edit" && !tab) ui.tab = "sum"; ui.dirty = false; drawPanel(); wires(); }); }
function closePanel() { leave(() => { const id = ui.sel; ui.sel = null; ui.dirty = false; panel.hidden = true; document.body.classList.remove("open", "wide"); wires(); document.querySelector(`.box[data-id="${id}"]`)?.focus(); }); }
function leave(fn) { if (!ui.dirty) return fn(); ask("고치던 내용이 있습니다", "적용하지 않은 내용은 사라집니다.", "버리고 이동", fn); }
function ask(title, body, yes, fn, need) {
  const d = $("#dlg"); d.innerHTML = `<form method="dialog"><h2>${esc(title)}</h2><div>${body}</div>${need ? `<label class="field"><span>확인하려면 <b>${esc(need)}</b> 을(를) 입력하세요</span><input id="need" autocomplete="off"></label>` : ""}<div class="ed-btns"><button class="btn" value="no">취소</button><button class="btn ${need ? "danger-solid" : "primary"}" value="yes" ${need ? "disabled" : ""}>${esc(yes)}</button></div></form>`;
  if (need) $("#need").oninput = e => d.querySelector("[value=yes]").disabled = e.target.value !== need;
  d.returnValue = ""; d.onclose = () => { if (d.returnValue === "yes") { ui.dirty = false; fn(d); } }; d.showModal();
}
function drawPanel() {
  const c = byId(ui.sel); if (!c) return; const s = srvOf(c.srv), [cls, ic, txt] = status(c), run = c.state === "running", dis = !s.on || c.busy ? "disabled" : "";
  panel.hidden = false; document.body.classList.add("open"); document.body.classList.toggle("wide", ui.tab === "edit" && !c.ext);
  panel.innerHTML = `<div class="p-h"><div><h2>${esc(c.name)}</h2><span class="p-st"><i class="st ${cls}" aria-hidden="true">${ic}</i> ${esc(txt)} · ${c.srv}${c.ext ? ' · <span title="편집은 DAC로 만든 컨테이너만 됩니다">DAC 밖에서 만듦</span>' : ""}</span></div><button type="button" class="x" id="p-x" aria-label="닫기">✕</button></div>
    <div class="p-act">${run ? `<button type="button" class="btn" data-op="restart" ${dis || (c.restricted ? "disabled" : "")}>↻ 재시작</button><button type="button" class="btn" data-op="stop" ${dis}>■ 중지</button>` : `<button type="button" class="btn primary" data-op="start" ${dis || (c.restricted ? "disabled" : "")}>▶ 시작</button>`}${c.ports.length && run && s.on ? `<button type="button" class="btn" data-op="open">열기 ↗</button>` : ""}<button type="button" class="btn danger" data-op="del" ${dis || (run || c.ext ? "disabled" : "")} title="${c.ext ? "DAC로 만든 컨테이너만 지울 수 있습니다" : run ? "먼저 중지하세요" : ""}">삭제</button></div>
    <div class="tabs" role="tablist">${Object.entries(TABS).map(([k, t]) => `<button type="button" role="tab" data-tab="${k}" aria-selected="${ui.tab === k}" tabindex="${ui.tab === k ? 0 : -1}">${t}</button>`).join("")}</div><div class="p-body" role="tabpanel"></div>`;
  clearInterval(ui.timer); ui.ed = null;
  ({ sum: tabSum, logs: tabLogs, edit: tabEdit, bk: tabBk })[ui.tab](c, panel.querySelector(".p-body"));
}
function tabSum(c, el) {
  const near = BOX.filter(b => joined(c, b)), img = c.image || c.yaml.match(/image: (.*)/)[1];
  const fix = { mem: `<button type="button" class="btn primary" data-fix="mem">메모리를 256MB로 늘리기</button>`, restart: `<button type="button" class="btn primary" data-op="restart">재시작</button>` }[c.problem?.[2]] || "";
  el.innerHTML = `${c.problem ? `<div class="prob ${status(c)[0]}"><b>${esc(c.problem[0])}</b><p>${esc(c.problem[1])}</p><div>${fix}<button type="button" class="btn" data-tab="logs">로그 보기</button></div></div>` : ""}
    ${c.state === "running" ? `<div class="g2"><div><span class="muted">CPU</span> <b class="n" id="g-cpu">${c.cpu.toFixed(1)}%</b><div class="big" id="gc"></div></div><div><span class="muted">메모리</span> <b class="n" id="g-mem">${Math.round(c.mem)}MB</b> <small class="muted">/ ${mb(c.lim)}</small><div class="meter" style="margin-top:22px"><span style="width:${c.lim ? c.mem / c.lim * 100 : 8}%"></span></div></div></div>` : ""}
    <dl class="kv"><dt>이미지</dt><dd><code>${esc(img)}</code></dd><dt>포트</dt><dd>${c.ports.map(p => `${p[0]} → ${p[1]} <small class="muted">${SCOPES[p[2]]}</small>`).join("<br>") || "외부 접속 없음"}</dd><dt>볼륨</dt><dd>${c.vols.map(esc).join(", ") || "없음"}</dd><dt>네트워크</dt><dd>${c.nets.map(esc).join(", ")}</dd><dt>${c.state === "running" ? "켜진 지" : "멈춘 지"}</dt><dd>${c.since}</dd></dl>
    <h3>연결할 수 있는 컨테이너</h3><div class="near-l">${near.map(b => `<button type="button" class="btn" data-go="${b.id}"><i class="st ${status(b)[0]}" aria-hidden="true">${status(b)[1]}</i> ${esc(b.name)}</button>`).join("") || `<span class="muted">없음</span>`}</div>${near.length ? `<p class="muted small">같은 네트워크에 있다는 뜻이며, 실제로 통신하는지는 알 수 없습니다.</p>` : ""}`;
  graph(c);
}
function graph(c) {
  const g = $("#gc"); if (!g) return; const v = c.hist, m = Math.max(5, ...v) * 1.15, W = 220, H = 56, P = v.map((x, i) => [i * W / (v.length - 1), H - x / m * H]);
  g.innerHTML = `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="최근 CPU 사용량"><path class="a" d="M0 ${H}L${P.map(p => p.map(n => n.toFixed(1)).join(" ")).join("L")}L${W} ${H}Z"/><polyline points="${P.map(p => p.map(n => n.toFixed(1)).join(",")).join(" ")}"/></svg><span class="gt" hidden></span>`;
  g.onpointermove = e => { const r = g.getBoundingClientRect(), i = Math.max(0, Math.min(v.length - 1, Math.round((e.clientX - r.left) / r.width * (v.length - 1)))), t = g.querySelector(".gt"); t.hidden = false; t.style.left = i / (v.length - 1) * 100 + "%"; t.textContent = `${(v.length - 1 - i) * 2}초 전 ${v[i].toFixed(1)}%`; };
  g.onpointerleave = () => g.querySelector(".gt").hidden = true;
}
function tabLogs(c, el) {
  const S = c.problem?.[2] === "mem" ? ["loading model cache", "worker started", "Killed (out of memory)"] : ["GET / 200 12ms", "GET /static/app.css 200 1ms", "health check ok", "POST /login 302 41ms", "GET /favicon.ico 404 0ms"];
  el.innerHTML = `<div class="bar"><input type="search" id="lq" placeholder="로그에서 찾기" aria-label="로그에서 찾기"><label class="chk"><input type="checkbox" id="lf" checked> 따라가기</label></div><pre class="logs" tabindex="0"></pre>`;
  const L = Array.from({ length: 24 }, (_, i) => S[c.state === "running" ? i % S.length : Math.min(i, S.length - 1)]).slice(0, c.state === "running" ? 24 : S.length), box = el.querySelector(".logs");
  const draw = () => { const k = $("#lq").value; box.innerHTML = L.filter(l => l.includes(k)).map(l => `<span class="${/404|Killed/.test(l) ? "bad" : ""}">${esc(l)}</span>`).join("\n"); if ($("#lf").checked) box.scrollTop = box.scrollHeight; };
  $("#lq").oninput = draw; draw(); let n = 0;
  if (c.state === "running" && srvOf(c.srv).on) ui.timer = setInterval(() => { if (!$("#lq")) return; L.push(S[n++ * 3 % S.length]); if (L.length > 300) L.shift(); draw(); }, 1200);
}
function tabEdit(c, el) {
  if (c.ext) { el.innerHTML = `<div class="prob off"><b>보기만 할 수 있습니다</b><p>DAC 밖에서 만든 컨테이너입니다. 시작·중지·재시작과 로그는 쓸 수 있습니다.</p></div><pre>services:\n  ${esc(c.svc)}:\n    image: ${esc(c.image)}${c.ports.length ? `\n    ports:${c.ports.map(p => `\n      - "${p[0]}:${p[1]}"`).join("")}` : ""}</pre>`; return; }
  if (!srvOf(c.srv).on) { el.innerHTML = `<p class="muted">서버가 연결되면 편집할 수 있습니다.</p>`; return; }
  el.innerHTML = `<div class="ver"><label>설정 버전 <select id="ver"><option value="">지금 쓰는 설정</option>${c.versions.map((v, i) => `<option value="${i}">${v.at} 이전 설정</option>`).join("")}</select></label><label class="chk demo"><input type="checkbox" id="fail"> 시안용: 적용이 실패하는 경우 보기</label></div><div id="ed"></div>`;
  const ed = ui.ed = Editor($("#ed"), { text: c.yaml, svc: c.svc, ip: srvOf(c.srv).ip, secrets: c.secrets, busy: p => busyPort(c.srv, p, c.id), onReveal: k => { record(c, `환경변수 ${k} 값 보기`); toast(`${k} 값을 본 것이 기록에 남았습니다`); },
    onChange: (_, d) => { ui.dirty = d; }, onApply: (e, ch) => apply(c, e, ch, $("#fail").checked) });
  $("#ver").onchange = e => ed.load(e.target.value === "" ? c.yaml : c.versions[e.target.value].text);
}
function busyPort(srv, p, not) { const u = BOX.find(b => b.srv === srv && b.id !== not && b.ports.some(x => x[0] === p)); return u ? `${u.name} 이(가) 쓰고 있습니다. 다른 번호를 고르세요.` : ""; }
const wait = ms => new Promise(r => setTimeout(r, ms));
function sync(c, m) { c.lim = m.memory; if (c.lim) c.mem = Math.min(c.mem || c.lim * .4, c.lim * .9); c.ports = m.ports.filter(p => p.host).map(p => [+p.host, +p.cont, p.scope === "auto" ? "internet" : p.scope]); c.vols = m.vols.map(v => v.name); }
async function apply(c, ed, ch, fail) {
  const foot = panel.querySelector(".ed-foot"), live = ed.live, form = panel.querySelector(".ed"); form.inert = true; ui.dirty = false;
  const steps = live ? ["실행 중인 컨테이너에 적용"] : [...(ch.some(x => x[0] === "image") && ed.model.vols.length && ed.backup ? ["볼륨 백업"] : []), "이미지 확인", "이전 컨테이너 보관", "새 컨테이너 시작", "정상으로 켜졌는지 확인"];
  foot.querySelectorAll(".rolled, .steps").forEach(x => x.remove()); foot.classList.add("working"); foot.insertAdjacentHTML("beforeend", `<ol class="steps"></ol>`);
  const draw = (n, bad) => foot.querySelector(".steps").innerHTML = `${steps.map((s, i) => `<li class="${i < n ? "ok" : i === n ? bad ? "bad" : "now" : ""}">${i < n ? "✓" : i === n ? bad ? "✕" : "◌" : "·"} ${s}</li>`).join("")}`;
  c.busy = "적용 중"; drawServers();
  for (let i = 0; i < steps.length; i++) { draw(i); await wait(700); if (fail && i === steps.length - 1) { draw(i, true); await wait(700); c.busy = null; record(c, "설정 적용 실패, 이전 것으로 되돌림"); drawServers(); if (ui.sel !== c.id || ui.ed !== ed) return toast(`${c.name}: 적용에 실패해 이전 컨테이너로 되돌렸습니다`, true);
    form.inert = false; foot.classList.remove("working"); foot.querySelector(".steps").remove(); ed.load(ed.text); foot.insertAdjacentHTML("afterbegin", `<div class="prob bad rolled"><b>적용하지 못해 이전 컨테이너로 되돌렸습니다</b><p>지금 ${esc(c.name)}은(는) 이전 설정으로 실행 중입니다. 고친 내용은 위에 그대로 있습니다.</p><pre>새 컨테이너가 바로 꺼졌습니다 (종료 코드 1)</pre></div>`); return; } }
  c.versions.unshift({ at: new Date().toTimeString().slice(0, 8), text: c.yaml }); c.versions.length = Math.min(5, c.versions.length);
  c.yaml = ed.text; Object.assign(c.secrets, ed.newSecrets); sync(c, ed.model); c.busy = null; if (c.problem?.[2] === "mem" && c.lim > 64) { c.problem = null; c.state = "running"; c.cpu = 1.5; c.mem = 90; } if (!live) c.since = "방금";
  record(c, `설정 변경: ${ch.map(x => NAMES[x[0]]).join(", ")}`); toast(`${c.name}: 적용했습니다`); drawServers(); if (ui.sel === c.id) drawPanel();
}
function tabBk(c, el) {
  el.innerHTML = c.ext || !c.vols.length ? `<p class="muted">${c.ext ? "DAC 밖에서 만든 컨테이너는 백업하지 않습니다." : "볼륨이 없어 백업할 데이터가 없습니다. 설정은 편집 탭에서 되돌릴 수 있습니다."}</p>`
    : `<div class="bar"><button type="button" class="btn primary" data-bk>지금 백업</button><label>자동 <select><option>매일 03:00</option><option>매주 일요일</option><option>하지 않음</option></select></label></div><table><tr><th>언제</th><th>크기</th><th></th></tr>${["오늘 03:00", "어제 03:00", "12월 28일 03:00"].map((d, i) => `<tr><td>${d}</td><td class="n">${182 - i * 3}MB</td><td class="num"><button type="button" class="btn small-btn" data-rs="${d}">되돌리기</button></td></tr>`).join("")}</table>`;
}

async function power(c, op) {
  if (op === "open") return toast(`실제로는 http://${srvOf(c.srv).ip}:${c.ports[0][0]} 을(를) 엽니다`);
  if (op === "del") return ask(`${c.name} 삭제`, `<p>컨테이너를 지웁니다. 볼륨 ${c.vols.length}개의 데이터는 남습니다.</p>`, "삭제", () => { BOX.splice(BOX.indexOf(c), 1); record(c, "삭제"); ui.sel = null; panel.hidden = true; document.body.classList.remove("open", "wide"); drawServers(); toast(`${c.name} 을(를) 지웠습니다`); }, c.name);
  c.busy = { start: "시작하는 중", stop: "중지하는 중", restart: "재시작하는 중" }[op]; refresh(c); await wait(1000);
  c.busy = null; c.state = op === "stop" ? "exited" : "running"; c.since = "방금"; if (op === "stop") c.cpu = c.mem = 0; else { c.mem = c.mem || (c.lim || 128) * .4; c.cpu = c.cpu || 1; if (c.health === "unhealthy") { c.health = "healthy"; c.problem = null; } }
  record(c, { start: "시작", stop: "중지", restart: "재시작" }[op]); refresh(c);
}
function refresh(c) { drawServers(); if (ui.sel === c.id && !ui.dirty) drawPanel(); }

/* ---------------- 만들기 ---------------- */
function create() {
  leave(() => {
    ui.sel = null; panel.hidden = false; document.body.classList.add("open", "wide");
    const live = SERVERS.filter(s => s.on);
    panel.innerHTML = `<div class="p-h"><h2>컨테이너 만들기</h2><button type="button" class="x" id="p-x" aria-label="닫기">✕</button></div><div class="p-body"><div class="bar new-bar"><label>서버 <select id="n-srv">${live.map(s => `<option ${ui.srv === s.id ? "selected" : ""}>${s.id}</option>`).join("")}</select></label><label>이름 <input id="n-name" value="my-app" maxlength="40"></label><label>묶음 <input id="n-proj" placeholder="없음" list="projs"><datalist id="projs">${[...new Set(BOX.map(c => c.proj).filter(Boolean))].slice(0, 20).map(p => `<option value="${esc(p)}">`).join("")}</datalist></label><button type="button" class="btn" id="n-paste">Compose 붙여 넣기 예</button></div><div id="ed"></div></div>`;
    const start = n => `services:\n  ${n}:\n    image: nginx:1.30\n    ports:\n      - "127.0.0.1:8081:80"\n    mem_limit: 256m\n    restart: unless-stopped`;
    const opt = { text: start("my-app"), svc: "my-app", create: true, ip: live[0].ip, busy: p => busyPort($("#n-srv").value, p), onChange: (e, d) => ui.dirty = d, onApply: ed => {
      const srv = $("#n-srv").value, proj = $("#n-proj").value.trim() || (ed.list.length > 1 ? $("#n-name").value : ""), made = [];
      for (const s of ed.list) { const m = Y.read(ed.text, s), name = proj ? `${proj}-${s}` : s; if (BOX.some(b => b.srv === srv && b.name === name)) return toast(`${name} 이름은 이미 있습니다`, true);
        const c = C(srv, proj, s, { tier: m.ports.length ? 0 : m.vols.length ? 2 : 1, since: "방금", mem: 20, cpu: 1, hist: [], secrets: { ...ed.newSecrets } }); c.yaml = ed.list.length > 1 ? Y.topVolumes(`services:\n${ed.text.split("\n").slice(blockOf(ed.text, s)[0], blockOf(ed.text, s)[1]).join("\n")}`) : ed.text; c.hist = Array(40).fill(1); sync(c, m); made.push(c); }
      BOX.push(...made); made.forEach(c => record(c, "만들기")); ui.dirty = false; toast(`${made.map(c => c.name).join(", ")} 을(를) 만들었습니다`); ui.srv = ui.srv && srv; ui.q = ui.st = ""; drawBoxes(); openPanel(made[0].id, "sum"); document.querySelector(`.box[data-id="${made[0].id}"]`)?.scrollIntoView({ block: "center" }); } };
    let ed = Editor($("#ed"), opt);
    $("#n-srv").onchange = e => { opt.ip = srvOf(e.target.value).ip; ed.load(ed.text); };
    $("#n-name").onchange = e => { const v = e.target.value = e.target.value.toLowerCase().replace(/[^a-z0-9_-]/g, "-") || "my-app"; if (ed.list?.length === 1) { const o = ed.svc; ed.svc = v; ed.load(ed.text.replace(new RegExp(`^  ${o}:`, "m"), `  ${v}:`)); } };
    $("#n-paste").onclick = () => { $("#n-name").value = "todo"; ed.load(`services:\n  web:\n    image: nginx:1.30\n    ports:\n      - "127.0.0.1:8090:80"\n    depends_on: [db]\n    restart: unless-stopped\n  db:\n    image: postgres:17\n    environment:\n      POSTGRES_USER: todo\n    volumes:\n      - tododata:/var/lib/postgresql/data\n    mem_limit: 512m\n    restart: unless-stopped\n\nvolumes:\n  tododata:`); };
    $("#n-name").select(); wires();
  });
}
function blockOf(text, s) { const L = text.split("\n"), a = L.findIndex(l => l.startsWith(`  ${s}:`)); let b = a + 1; while (b < L.length && (/^ {3,}/.test(L[b]) || (!L[b].trim() && /^ {3,}/.test(L[b + 1] || "")))) b++; return [a, b]; }

/* ---------------- 나머지 메뉴 (자리만) ---------------- */
const PAGES = {
  res: () => `<h1>자원</h1><div class="tabs"><button type="button" aria-selected="true">이미지</button><button type="button">볼륨</button><button type="button">네트워크</button><button type="button">정리</button></div><div class="card"><p>지금의 이미지, 볼륨, 네트워크, 자원 정리 화면을 탭으로 합칩니다. 이 시안에서는 자리만 보여 줍니다.</p></div>`,
  servers: () => `<h1>서버</h1><div class="table-wrap card"><table><tr><th>이름</th><th>상태</th><th>도커</th><th>컨테이너</th></tr>${SERVERS.map(s => `<tr><td><b>${s.id}</b></td><td>${s.on ? "● 연결됨" : `✕ 끊김 (${s.seen})`}</td><td>${s.docker}</td><td>${BOX.filter(c => c.srv === s.id).length}</td></tr>`).join("")}</table></div><div class="card"><h2>서버 추가</h2><ol><li>추가할 서버의 터미널에서 화면에 나온 명령 한 줄을 실행합니다.</li><li>양쪽에 나온 지문이 같은지 확인합니다.</li><li>첫 화면에 그 서버의 상자가 나타납니다.</li></ol></div>`,
  log: () => `<h1>기록</h1><div class="table-wrap card"><table><tr><th>시각</th><th>누가</th><th>서버</th><th>컨테이너</th><th>한 일</th></tr>${ui.log.map(r => `<tr>${r.map(x => `<td>${esc(x)}</td>`).join("")}</tr>`).join("")}</table></div>`,
};
function go(p) { leave(() => { ui.page = p; ui.sel = null; panel.hidden = true; document.body.classList.remove("open", "wide"); clearInterval(ui.timer);
  document.querySelectorAll("[data-page]").forEach(b => { b.classList.toggle("on", b.dataset.page === p); b.toggleAttribute("aria-current", b.dataset.page === p); }); p === "boxes" ? drawBoxes() : page.innerHTML = PAGES[p](); }); }

/* ---------------- 이벤트 ---------------- */
document.querySelector(".mainnav").onclick = e => e.target.dataset.page && go(e.target.dataset.page);
$("#theme").onclick = e => { const r = document.documentElement, dark = r.dataset.theme ? r.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches; r.dataset.theme = dark ? "light" : "dark"; e.target.textContent = dark ? "어둡게" : "밝게"; };
page.addEventListener("input", e => { if (e.target.id === "q") { ui.q = e.target.value; drawServers(); } });
page.addEventListener("change", e => { if (e.target.id === "f-srv") { ui.srv = e.target.value; drawServers(); } if (e.target.id === "lines") { ui.lines = e.target.checked; wires(); } });
page.addEventListener("click", e => {
  const b = e.target.closest("button"); if (!b) return; const d = b.dataset;
  if (d.id) d.id === ui.sel ? closePanel() : openPanel(d.id, "sum");
  else if (b.id === "new") create();
  else if (d.st !== undefined) { ui.st = d.st; drawBoxes(); page.querySelector(`[data-st="${d.st}"]`).focus(); }
  else if (d.fold) { ui.folded.has(d.fold) ? ui.folded.delete(d.fold) : ui.folded.add(d.fold); drawServers(); page.querySelector(`[data-fold="${d.fold}"]`).focus(); }
  else if (d.grp) { const m = BOX.filter(c => c.srv === d.srv && c.proj === d.grp && (c.state === "running") === (d.op === "stop")); const run = () => m.forEach(c => power(c, d.op)); d.op === "stop" ? ask(`${d.grp} 묶음 중지`, `<p>컨테이너 ${m.length}개가 멈추고 접속할 수 없게 됩니다.</p>`, "모두 중지", run) : run(); }
  else if (d.re) { b.disabled = true; b.textContent = "연결하는 중"; setTimeout(() => { const s = srvOf(d.re); Object.assign(s, { on: true, cpu: 8, mem: 2.4 }); drawServers(); toast(`${s.id} 에 다시 연결했습니다`); }, 900); }
});
const hov = e => { const id = e.target.closest?.(".box")?.dataset.id || null; if (id !== ui.hover) { ui.hover = id; wires(); } };
page.addEventListener("pointerover", hov); page.addEventListener("pointerleave", () => { ui.hover = null; wires(); });
page.addEventListener("keydown", e => {                       // 화살표로 상자 사이를 옮긴다
  const cur = e.target.closest?.(".box"), v = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key]; if (!cur || !v) return; e.preventDefault();
  const r = cur.getBoundingClientRect(), best = [...page.querySelectorAll(".box")].filter(b => b !== cur).map(b => { const q = b.getBoundingClientRect(), dx = q.left - r.left, dy = q.top - r.top, a = dx * v[0] + dy * v[1], o = Math.abs(dx * v[1]) + Math.abs(dy * v[0]); return [a > 5 ? a + o * 3 : Infinity, b]; }).sort((a, b) => a[0] - b[0])[0]; if (best && best[0] < Infinity) best[1].focus();
});
panel.addEventListener("click", e => {
  const b = e.target.closest("button"); if (!b) return; const d = b.dataset, c = byId(ui.sel);
  if (b.id === "p-x") closePanel();
  else if (d.tab) leave(() => { ui.tab = d.tab; drawPanel(); panel.querySelector(`[role=tab][data-tab="${d.tab}"]`).focus(); });
  else if (d.op) d.op === "open" ? power(c, "open") : leave(() => power(c, d.op));
  else if (d.go) openPanel(d.go, "sum");
  else if (d.fix) { ui.tab = "edit"; drawPanel(); const r = panel.querySelector("#f-mem"); r.value = 7; r.dispatchEvent(new Event("input", { bubbles: true })); }
  else if ("bk" in d) { record(c, "백업"); toast(`${c.name}: 백업했습니다`); }
  else if (d.rs) ask("이 백업으로 되돌리기", `<p>${esc(d.rs)}의 데이터로 바꿉니다. 지금 데이터도 먼저 백업합니다.</p>`, "되돌리기", () => { record(c, "백업 되돌리기"); toast("되돌렸습니다"); });
});
panel.addEventListener("keydown", e => { const t = e.target.closest("[role=tab]"); if (!t || !/Arrow(Left|Right)/.test(e.key)) return; const a = [...panel.querySelectorAll("[role=tab]")]; a[(a.indexOf(t) + (e.key === "ArrowRight" ? 1 : a.length - 1)) % a.length].click(); });
document.addEventListener("keydown", e => { if (e.key === "Escape" && !panel.hidden && !$("#dlg").open) closePanel(); });
new ResizeObserver(wires).observe(page); addEventListener("beforeunload", e => { if (ui.dirty) e.preventDefault(); });

/* 숫자만 바꾼다. 화면을 다시 그리지 않아 누르던 상자가 사라지지 않는다 */
setInterval(() => {
  for (const c of BOX) { if (c.state !== "running" || c.busy || !srvOf(c.srv).on) continue; c.cpu = Math.max(.1, c.cpu * (.88 + Math.random() * .24)); c.mem = Math.min((c.lim || 1e9) * .97, c.mem * (.99 + Math.random() * .021)); c.hist.push(c.cpu); c.hist.shift(); }
  document.querySelectorAll(".box").forEach(b => { const c = byId(b.dataset.id); if (c && c.state === "running" && !c.busy) b.innerHTML = cardInner(c); });
  const c = ui.tab === "sum" && byId(ui.sel); if (c && $("#g-cpu") && srvOf(c.srv).on && !$("#gc:hover")) { $("#g-cpu").textContent = c.cpu.toFixed(1) + "%"; $("#g-mem").textContent = Math.round(c.mem) + "MB"; graph(c); }
}, 2000);
const t0 = performance.now(); drawBoxes(); window.__draw = performance.now() - t0;
