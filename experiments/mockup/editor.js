/* 편집기: 왼쪽 설정과 오른쪽 YAML 이 같은 글(text)을 함께 고친다. */
"use strict";
const SECRET = /PASS|SECRET|TOKEN|KEY|CREDENTIAL|PRIVATE/i;
const isSecret = (k, v) => SECRET.test(k) || /:\/\/[^\/\s:]+:[^@\s]+@/.test(v || "");
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const SCOPES = { local: "이 서버에서만", lan: "같은 네트워크", internet: "인터넷 전체" };
const RESTART = { no: "하지 않음", "unless-stopped": "항상 (직접 멈춘 때 제외)", always: "항상", "on-failure": "오류로 끝났을 때" };
const LIVE = new Set(["memory", "cpus", "restart"]);
const NAMES = { image: "이미지", ports: "포트", env: "환경변수", vols: "볼륨", memory: "메모리", cpus: "CPU", restart: "재시작", other: "그 밖의 설정" };
const mb = m => m == null ? "제한 없음" : m >= 1024 && m % 256 === 0 ? m / 1024 + "GB" : m + "MB";

/* opt: { text, svc, ip, secrets, create, busy(ports), onApply(ed), onChange } */
function Editor(root, opt) {
  const ed = { text: opt.text, base: opt.text, svc: opt.svc, secrets: { ...(opt.secrets || {}) }, newSecrets: {}, hide: new Set(), show: new Set(), model: null, err: null, backup: true };
  root.innerHTML = `<div class="ed"><div class="ed-form"></div><div class="ed-yaml"><div class="ed-head"><b>compose.yaml</b><span class="muted small">직접 고쳐도 왼쪽에 반영됩니다</span></div>
    <div class="code"><pre aria-hidden="true"></pre><textarea spellcheck="false" autocapitalize="off" aria-label="compose.yaml 편집" wrap="off"></textarea></div><p class="ed-err error" role="alert"></p></div></div>
    <div class="ed-foot"><div class="ed-sum" aria-live="polite"></div><div class="ed-btns"></div></div>`;
  const $ = s => root.querySelector(s), form = $(".ed-form"), ta = $("textarea"), pre = $("pre");
  let base = null; try { base = opt.create ? null : Y.read(opt.text, opt.svc); } catch { /* 새로 만들기 */ }

  function parse() {
    try {
      const list = Y.services(ed.text);
      if (!list.includes(ed.svc)) ed.svc = list[0];
      ed.list = list; ed.model = Y.read(ed.text, ed.svc); ed.err = null;
      ed.denied = list.flatMap(s => Y.denied(ed.text, s));
    } catch (e) { if (!(e instanceof Y.YamlError)) throw e; ed.err = e; }
  }
  function changes() {
    if (!base || ed.err) return [];
    const m = ed.model, out = [], strip = a => JSON.stringify(a.map(({ line, ...r }) => r));
    if (base.image !== m.image || base.tag !== m.tag) out.push(["image", `${base.image}:${base.tag || "latest"} → ${m.image}:${m.tag || "latest"}`]);
    for (const k of ["ports", "vols"]) if (strip(base[k]) !== strip(m[k])) out.push([k, `${base[k].length}개 → ${m[k].length}개`.replace(/^(\d+)개 → \1개$/, "내용 바뀜")]);
    const was = Object.fromEntries(base.env.map(e => [e.k, e.v])), now = Object.fromEntries(m.env.map(e => [e.k, e.v]));
    const ek = [...new Set([...Object.keys(was), ...Object.keys(now)])].filter(k => was[k] !== now[k] || (ed.newSecrets[k] !== undefined && k in now));
    if (ek.length) out.push(["env", ek.join(", ")]);
    if (base.memory !== m.memory) out.push(["memory", `${mb(base.memory)} → ${mb(m.memory)}`]);
    if (base.cpus !== m.cpus) out.push(["cpus", `${base.cpus ?? "제한 없음"} → ${m.cpus ?? "제한 없음"}`]);
    if (base.restart !== m.restart) out.push(["restart", RESTART[m.restart]]);
    if (!out.length && Y.changed(ed.base, ed.text).size + Y.changed(ed.text, ed.base).size) {
      const code = t => t.split("\n").map(l => l.replace(/\s*#.*$/, "")).filter(l => l.trim()).join("\n");
      if (code(ed.base) !== code(ed.text)) out.push(["other", "YAML 에서 고친 항목"]);
    }
    return out;
  }
  ed.changes = changes;

  /* 설정 → YAML: 바꾼 항목의 줄만 다시 쓴다 */
  function put(key, focusKeep = true) {
    const m = ed.model;
    ed.text = Y.set(ed.text, ed.svc, key, Y.write[key](m, opt.ip));
    if (key === "volumes") ed.text = Y.topVolumes(ed.text);
    parse(); paint(true); if (!focusKeep) drawForm(); foot();
  }

  function paint(scroll) {
    if (ta.value !== ed.text) ta.value = ed.text;
    const mark = opt.create ? new Set() : Y.changed(ed.base, ed.text), bad = new Set((ed.err ? [] : ed.denied).map(d => d.line));
    const L = ed.text.split("\n");
    if (ed.model && !ed.err) ed.model.env.forEach(e => { if (ed.newSecrets[e.k] !== undefined) mark.add(e.line); });
    pre.innerHTML = L.map((l, i) => {
      const c = ed.err?.line === i || bad.has(i) ? "bad" : mark.has(i) ? "chg" : "";
      const h = esc(l).replace(/^(\s*(?:- )?)([\w.\-]+)(:)(?=\s|$)/, '$1<i class="k">$2</i>$3').replace(/((?:^|\s)#.*)$/, '<i class="c">$1</i>');
      return `<span class="ln ${c}" data-n="${i + 1}">${h || " "}</span>`;
    }).join("");
    ta.style.height = pre.style.height = L.length * 20 + 24 + "px";
    $(".ed-err").textContent = ed.err ? `${ed.err.line + 1}번째 줄: ${ed.err.message}` : "";
    if (scroll) { const el = pre.querySelector(".chg:last-of-type"), box = $(".code"); if (el && (el.offsetTop < box.scrollTop || el.offsetTop > box.scrollTop + box.clientHeight - 30)) box.scrollTop = el.offsetTop - 60; }
  }

  const tip = t => `<button type="button" class="tip" aria-label="도움말: ${esc(t)}" title="${esc(t)}">?</button>`;
  function drawForm() {
    if (ed.err) { form.classList.add("off"); form.inert = true; return; }
    form.classList.remove("off"); form.inert = false;
    const m = ed.model, tags = [...new Set([m.tag, ...(TAGS[m.image] || [])])];
    form.innerHTML = `
    ${ed.list.length > 1 ? `<div class="f"><label for="f-svc">서비스</label><select id="f-svc">${ed.list.map(s => `<option ${s === ed.svc ? "selected" : ""}>${esc(s)}</option>`).join("")}</select></div>` : ""}
    <div class="f"><label for="f-image">이미지 ${tip("컨테이너를 만드는 원본 프로그램 묶음입니다. 콜론 뒤는 버전입니다.")}</label><div class="row"><input id="f-image" value="${esc(m.image)}" list="imgs"><datalist id="imgs">${Object.keys(TAGS).map(t => `<option value="${t}">`).join("")}</datalist><input id="f-tag" aria-label="버전" value="${esc(m.tag)}" placeholder="latest" list="tags"><datalist id="tags">${tags.filter(Boolean).map(t => `<option value="${esc(t)}">`).join("")}</datalist></div></div>
    <fieldset class="f"><legend>포트 ${tip("왼쪽은 서버에서 접속하는 번호, 오른쪽은 컨테이너 안의 번호입니다.")}</legend>${m.ports.map((p, i) => `<div class="row port"><input data-p="${i}" data-f="host" inputmode="numeric" aria-label="서버 포트" value="${p.host}"><span aria-hidden="true">→</span><input data-p="${i}" data-f="cont" inputmode="numeric" aria-label="컨테이너 포트" value="${p.cont}"><select data-p="${i}" data-f="scope" aria-label="누가 접속할 수 있는지">${p.scope === "auto" ? "<option value=auto selected>주소 안 정함</option>" : ""}${Object.entries(SCOPES).map(([k, v]) => `<option value="${k}" ${k === p.scope ? "selected" : ""}>${v}</option>`).join("")}</select><button type="button" class="x" data-del="ports" data-i="${i}" aria-label="포트 ${p.host} 지우기">✕</button></div>`).join("")}<button type="button" class="btn small-btn" data-add="ports">+ 포트</button></fieldset>
    <div class="f"><label for="f-mem">메모리 제한 <output>${mb(m.memory)}</output></label><input id="f-mem" type="range" min="0" max="12" step="1" value="${m.memory ? Math.min(12, Math.max(1, Math.round(Math.log2(m.memory / 32) * 2) + 1)) : 0}"></div>
    <div class="row two"><div class="f"><label for="f-cpu">CPU 제한</label><select id="f-cpu">${[...new Set([null, .5, 1, 2, 4, m.cpus])].map(c => `<option value="${c ?? ""}" ${c === m.cpus ? "selected" : ""}>${c ? c + "개" : "제한 없음"}</option>`).join("")}</select></div>
    <div class="f"><label for="f-restart">꺼지면 다시 시작</label><select id="f-restart">${Object.entries(RESTART).map(([k, v]) => `<option value="${k}" ${k === m.restart ? "selected" : ""}>${v}</option>`).join("")}</select></div></div>
    <fieldset class="f"><legend>환경변수 ${tip("프로그램에 넘기는 설정값입니다. 비밀번호로 보이는 값은 가립니다.")}</legend>${m.env.map((e, i) => {
      const sec = ed.hide.has(e.k) || isSecret(e.k, e.v) || e.v === "***", open = ed.show.has(e.k), val = !sec ? e.v : ed.newSecrets[e.k] ?? (open ? ed.secrets[e.k] ?? e.v : "");
      return `<div class="row env"><input data-e="${i}" data-f="k" aria-label="이름" value="${esc(e.k)}"><input data-e="${i}" data-f="v" aria-label="${esc(e.k)} 값" type="${sec && !open ? "password" : "text"}" autocomplete="off" value="${esc(val)}" ${sec && !open ? 'placeholder="••••••• (그대로 둠)"' : ""}>${sec ? `<button type="button" class="btn small-btn" data-show="${esc(e.k)}">${open ? "가리기" : "값 보기"}</button>` : `<button type="button" class="btn small-btn" data-hide="${esc(e.k)}" title="이 값도 비밀로 다룹니다">비밀로</button>`}<button type="button" class="x" data-del="env" data-i="${i}" aria-label="${esc(e.k)} 지우기">✕</button></div>`; }).join("")}<button type="button" class="btn small-btn" data-add="env">+ 환경변수</button></fieldset>
    <fieldset class="f"><legend>볼륨 ${tip("컨테이너를 새로 만들어도 남는 저장 공간입니다.")}</legend>${m.vols.map((v, i) => `<div class="row vol"><input data-v="${i}" data-f="name" aria-label="볼륨 이름" value="${esc(v.name)}"><span aria-hidden="true">→</span><input data-v="${i}" data-f="target" aria-label="컨테이너 안의 폴더" value="${esc(v.target)}"><button type="button" class="x" data-del="vols" data-i="${i}" aria-label="${esc(v.name)} 연결 지우기">✕</button></div>`).join("")}<button type="button" class="btn small-btn" data-add="vols">+ 볼륨</button></fieldset>
    ${m.other.length ? `<p class="muted small">YAML 에서만 고치는 항목: ${m.other.map(esc).join(", ")}</p>` : ""}`;
  }

  form.addEventListener("change", e => {
    const t = e.target, m = ed.model, d = t.dataset;
    if (t.id === "f-svc") { ed.svc = t.value; parse(); drawForm(); return; }
    if (t.id === "f-image") { m.image = t.value.trim(); const c = m.image.match(/^(.+):([\w.\-]+)$/); if (c) [, m.image, m.tag] = c; else if (TAGS[m.image] && !TAGS[m.image].includes(m.tag)) m.tag = TAGS[m.image][0]; put("image", false); }
    else if (t.id === "f-tag") { m.tag = t.value.trim(); put("image"); }
    else if (t.id === "f-cpu") { m.cpus = t.value ? +t.value : null; put("cpus"); }
    else if (t.id === "f-restart") { m.restart = t.value; put("restart"); }
    else if (d.p) { m.ports[d.p][d.f] = t.value.trim(); put("ports"); }
    else if (d.v) { m.vols[d.v][d.f] = t.value.trim(); put("volumes"); }
    else if (d.e) {
      const row = m.env[d.e];
      if (d.f === "k") { const old = row.k; row.k = t.value.trim(); for (const o of [ed.secrets, ed.newSecrets]) if (old in o) { o[row.k] = o[old]; delete o[old]; } put("environment", false); }
      else if (ed.hide.has(row.k) || row.v === "***" || isSecret(row.k, t.value)) { if (t.value && t.value !== ed.secrets[row.k]) ed.newSecrets[row.k] = t.value; else delete ed.newSecrets[row.k]; row.v = "***"; put("environment", false); }
      else { row.v = t.value; put("environment"); }
    }
  });
  form.addEventListener("input", e => {
    if (e.target.id !== "f-mem") return;
    const n = +e.target.value; ed.model.memory = n ? [32, 48, 64, 96, 128, 192, 256, 384, 512, 768, 1024, 2048][n - 1] : null;
    form.querySelector("output").textContent = mb(ed.model.memory); put("mem_limit");
  });
  form.addEventListener("click", e => {
    const b = e.target.closest("button"); if (!b) return; const d = b.dataset, m = ed.model;
    if (d.add === "ports") { let h = 8080; while (opt.busy(h) || m.ports.some(p => +p.host === h)) h++; m.ports.push({ host: String(h), cont: "80", scope: "local", proto: "tcp" }); put("ports", false); }
    else if (d.add === "env") { let n = 1; while (m.env.some(x => x.k === "NAME_" + n)) n++; m.env.push({ k: "NAME_" + n, v: "" }); put("environment", false); }
    else if (d.add === "vols") { let n = "data", i = 1; while (m.vols.some(x => x.name === n)) n = "data" + ++i; m.vols.push({ name: n, target: "/data" + (i > 1 ? i : "") }); put("volumes", false); }
    else if (d.del) { m[d.del].splice(+d.i, 1); put({ ports: "ports", env: "environment", vols: "volumes" }[d.del], false); }
    else if (d.show) { if (ed.show.has(d.show)) ed.show.delete(d.show); else { ed.show.add(d.show); if (d.show in ed.secrets) opt.onReveal?.(d.show); } drawForm(); }
    else if (d.hide) { ed.hide.add(d.hide); const r = m.env.find(x => x.k === d.hide); ed.newSecrets[r.k] = r.v; r.v = "***"; put("environment", false); }
    else if (b.classList.contains("tip")) toast(b.title);
  });
  ta.addEventListener("input", () => { ed.text = ta.value; parse(); paint(); drawForm(); foot(); });
  ta.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); const l = ta.value.slice(0, ta.selectionStart).split("\n").pop(); document.execCommand("insertText", false, "\n" + l.match(/^ */)[0] + (/:\s*$/.test(l) ? "  " : "")); } });

  function foot() {
    const ch = changes(), sum = $(".ed-sum"), btns = $(".ed-btns"), clash = !ed.err && ed.model.ports.find(p => p.host && opt.busy(+p.host));
    let cls = "", html, ok = false;
    if (ed.err) { cls = "no"; html = `<b>✕ YAML 을 읽을 수 없습니다</b><span>${ed.err.line + 1}번째 줄을 고치면 왼쪽 설정을 다시 쓸 수 있습니다.</span>`; }
    else if (ed.denied.length) { cls = "no"; html = `<b>✕ 규칙 때문에 적용할 수 없습니다</b>${ed.denied.map(d => `<span>${d.line + 1}번째 줄 <code>${esc(d.what)}</code>: ${d.why}</span>`).join("")}`; }
    else if (!opt.create && ed.list.length > 1) { cls = "no"; html = "<b>✕ 여기서는 컨테이너 하나만 고칩니다</b><span>여러 개는 ‘만들기’에서 붙여 넣으세요.</span>"; }
    else if (clash) { cls = "no"; html = `<b>✕ ${clash.host}번 포트는 이미 쓰고 있습니다</b><span>${esc(opt.busy(+clash.host))}</span>`; }
    else if (opt.create) { ok = true; html = `<b>✓ 만들 수 있습니다</b><span>${ed.list.length > 1 ? `컨테이너 ${ed.list.length}개를 한 묶음으로 만듭니다. ` : ""}${ed.model.ports.some(p => p.scope === "internet") ? "⚠ 인터넷 전체에서 접속할 수 있는 포트가 있습니다." : "포트는 고른 범위에서만 열립니다."}</span>`; }
    else if (!ch.length) html = `<span class="muted">바뀐 것이 없습니다${ed.text !== ed.base ? " (주석과 빈 줄만 다름)" : ""}</span>`;
    else {
      ok = true; ed.live = ch.every(c => LIVE.has(c[0])); cls = ed.live ? "live" : "re";
      const data = ch.some(c => c[0] === "image") && ed.model.vols.length;
      html = `<b>${ed.live ? "✓ 다시 시작 없이 적용됩니다" : "↻ 잠깐 멈췄다 다시 켜집니다 (약 5초)"}</b><span>${ch.map(c => `${NAMES[c[0]]}: ${esc(c[1])}`).join(" · ")}</span>${data ? `<label class="chk"><input type="checkbox" id="ed-bk" ${ed.backup ? "checked" : ""}> 먼저 볼륨을 백업합니다 (버전을 바꾸면 데이터 형식이 바뀔 수 있음)</label>` : ""}`;
    }
    sum.className = "ed-sum " + cls; sum.innerHTML = html;
    const dirty = ed.text !== ed.base || Object.keys(ed.newSecrets).length;
    btns.innerHTML = `${opt.create ? "" : `<button type="button" class="btn" data-a="undo" ${dirty ? "" : "disabled"}>되돌리기</button>`}<button type="button" class="btn primary" data-a="go" ${ok ? "" : "disabled"}>${opt.create ? "만들기" : "적용"}</button>`;
    opt.onChange?.(ed, dirty);
  }
  $(".ed-foot").addEventListener("change", e => { if (e.target.id === "ed-bk") ed.backup = e.target.checked; });
  $(".ed-foot").addEventListener("click", e => {
    const a = e.target.dataset.a;
    if (a === "undo") { ed.newSecrets = {}; ed.load(ed.base); }
    if (a === "go") opt.onApply(ed, changes());
  });
  ed.load = t => { ed.text = t; parse(); paint(); drawForm(); foot(); };
  ed.load(opt.text);
  return ed;
}
