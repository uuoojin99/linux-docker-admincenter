"use strict";
// DAC 공통 프론트엔드 유틸리티.
// - 모든 값은 textContent 로만 삽입한다 (innerHTML 미사용 → XSS 방지).
// - 문자열은 DAC.t(key, vars) 로만 표시한다 (서버와 같은 번역 카탈로그 사용).
// - POST 등 변경 요청은 DAC.send() 가 CSRF 토큰을 자동으로 붙인다.

window.DAC = (() => {
  const catalog = JSON.parse(document.getElementById("i18n-data").textContent);
  const csrf = document.querySelector('meta[name="csrf-token"]')?.content || "";

  function t(key, vars = {}) {
    let s = catalog[key];
    if (s === undefined) return key;
    if (typeof s === "string") s = s.replace(/\{(\w+)\}/g, (m, k) => (k in vars ? String(vars[k]) : m));
    return s;
  }

  function el(tag, attrs = {}, ...children) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === "class") e.className = v; else e.setAttribute(k, v);
    }
    for (const c of children.flat()) {
      if (c == null) continue;
      e.append(c instanceof Node ? c : document.createTextNode(String(c)));
    }
    return e;
  }

  const chip = (text, kind) => el("span", { class: `chip ${kind}` }, text);

  async function request(url, opts = {}) {
    const headers = { Accept: "application/json", ...(opts.headers || {}) };
    if (opts.method && opts.method !== "GET") { headers["X-CSRF-Token"] = csrf; }
    const r = await fetch(url, { credentials: "same-origin", ...opts, headers });
    if (r.status === 401) { location.href = "/login?next=" + encodeURIComponent(location.pathname); throw new Error(t("error.401")); }
    let body = null;
    try { body = await r.json(); } catch (_) { /* 본문 없음 */ }
    if (!r.ok) {
      const msg = (body && body.error) || t("error.500");
      const d = body && body.detail;   // 도커가 준 원문이나 거부한 이유를 함께 보여 준다
      const why = Array.isArray(d) ? d.map((v) => v.text || v.code).join(" ") : d && typeof d === "object" ? d.message : d;
      const err = new Error(why ? `${msg} (${why})` : msg);
      err.status = r.status; err.code = body && body.code; err.detail = body && body.detail;
      throw err;
    }
    return body;
  }

  const getJSON = (url) => request(url);
  const send = (url, method, data) =>
    request(url, { method, body: JSON.stringify(data ?? {}), headers: { "Content-Type": "application/json" } });

  function showError(err) {
    const p = document.getElementById("error");
    if (!p) return;
    p.textContent = t("common.error", { msg: err.message });
    p.classList.remove("hidden");
  }

  // ------------------------------------------------------------ 숫자 포맷 (IEC 단위)
  const UNITS = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"];
  const fmt = {
    bytes(n) {
      if (n == null) return "-";
      let i = 0, v = n;
      while (v >= 1024 && i < UNITS.length - 1) { v /= 1024; i++; }
      return `${v.toFixed(v < 10 && i ? 1 : 0)} ${UNITS[i]}`;
    },
    rate(n) { return `${fmt.bytes(n)}/s`; },
    pct(p) { return p == null ? "-" : `${Number(p).toFixed(1)}%`; },
    duration(sec) {
      const d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600), m = Math.floor((sec % 3600) / 60);
      return d ? t("time.dhm", { d, h, m }) : h ? t("time.hm", { h, m }) : t("time.m", { m });
    },
  };

  // ------------------------------------------------------------ 상단 사용자·설정 메뉴
  function initUserMenu() {
    const menu = document.getElementById("user-menu");
    if (!menu) return;
    document.addEventListener("click", (e) => { if (!menu.contains(e.target)) menu.open = false; });
    document.addEventListener("keydown", (e) => { if (e.key === "Escape") menu.open = false; });
  }
  initUserMenu();

  // ------------------------------------------------------------ 알림(toast)
  function toast(message, kind = "ok", detail = null) {
    let box = document.getElementById("toasts");
    if (!box) { box = el("div", { id: "toasts", "aria-live": "polite" }); document.body.append(box); }
    const item = el("div", { class: `toast ${kind}`, role: kind === "fail" ? "alert" : "status" },
      el("b", {}, message), detail ? el("pre", {}, detail) : null);
    const close = el("button", { type: "button", class: "toast-close", "aria-label": t("common.close") }, "×");
    close.addEventListener("click", () => item.remove());
    item.prepend(close);
    box.append(item);
    setTimeout(() => item.remove(), kind === "fail" ? 15000 : 7000);
  }

  // 변경 요청 실행 → 결과 알림(실행된 명령 표시) → 성공 시 after() 호출
  async function act(promise, after) {
    try {
      const r = await promise;
      toast(t("common.done"), "ok", r && r.commands && r.commands.length ? r.commands.map((c) => "# " + c).join("\n") : null);
      if (after) await after();
      return r;
    } catch (err) {
      toast(t("common.failed"), "fail", err.message);
      return null;
    }
  }

  // ------------------------------------------------------------ 입력 대화상자
  // fields: [{name, label, type: text|password|number|select|multi|checkbox|textarea,
  //           value, options:[{value,label}], required, placeholder, help, attrs}]
  // 반환: Promise<값 객체 | null(취소)>
  // live(values, form) → Node|string|Promise: 입력이 바뀔 때마다 대화상자 아래쪽 미리보기 영역을 갱신
  function form({ title, intro = null, fields, submit = t("common.save"), danger = false, validate = null, live = null, noCancel = false, wide = false }) {
    return new Promise((resolve) => {
      const dlg = el("dialog", { class: wide ? "form-dialog wide" : "form-dialog" });
      const errBox = el("p", { class: "error hidden", role: "alert" });
      const inputs = {};
      const rows = fields.map((f) => {
        const id = `f-${f.name}-${Math.random().toString(36).slice(2, 7)}`;
        let input;
        if (f.type === "select" || f.type === "multi") {
          input = el("select", { id, ...(f.type === "multi" ? { multiple: "", size: String(Math.min(8, f.options.length || 1)) } : {}) },
            f.options.map((o) => {
              const opt = el("option", { value: o.value }, o.label ?? o.value);
              const sel = f.type === "multi" ? (f.value || []).includes(o.value) : String(f.value ?? "") === String(o.value);
              if (sel) opt.selected = true;
              return opt;
            }));
        } else if (f.type === "checkbox") {
          input = el("input", { id, type: "checkbox" });
          input.checked = !!f.value;
        } else if (f.type === "textarea") {
          input = el("textarea", { id, rows: "3" });
          input.value = f.value ?? "";
        } else {
          input = el("input", { id, type: f.type || "text", autocomplete: f.type === "password" ? "new-password" : "off" });
          input.value = f.value ?? "";
        }
        for (const [k, v] of Object.entries(f.attrs || {})) input.setAttribute(k, v);
        if (f.placeholder) input.placeholder = f.placeholder;
        if (f.required) input.required = true;
        inputs[f.name] = input;
        if (f.type === "checkbox") {
          return el("div", { class: "field check" }, el("label", { for: id }, input, " ", f.label),
            f.help ? el("small", { class: "muted" }, f.help) : null);
        }
        let control = input;
        return el("div", { class: "field" }, el("label", { for: id }, f.label, f.required ? " *" : ""), control,
          f.help ? el("small", { class: "muted" }, f.help) : null);
      });
      const ok = el("button", { type: "submit", class: `btn ${danger ? "danger-solid" : "primary"}` }, submit);
      const cancel = el("button", { type: "button", class: "btn" }, t("common.cancel"));
      const f = el("form", { method: "dialog" }, el("h2", {}, title),
        intro ? (intro instanceof Node ? intro : el("p", { class: danger ? "warn-text" : "muted" }, intro)) : null,
        ...rows, live ? el("div", { class: "live-preview", "aria-live": "polite" }) : null,
        errBox, el("div", { class: "dialog-actions" }, ...(noCancel ? [ok] : [cancel, ok])));
      dlg.append(f);
      document.body.append(dlg);
      const values = () => {
        const out = {};
        for (const fl of fields) {
          const i = inputs[fl.name];
          if (fl.type === "checkbox") out[fl.name] = i.checked;
          else if (fl.type === "multi") out[fl.name] = [...i.selectedOptions].map((o) => o.value);
          else out[fl.name] = i.value.trim ? (fl.type === "password" ? i.value : i.value.trim()) : i.value;
        }
        return out;
      };
      const finish = (v) => { dlg.close(); dlg.remove(); resolve(v); };
      f.addEventListener("submit", (e) => {
        e.preventDefault();
        const v = values();
        for (const fl of fields) {
          if (fl.required && fl.type !== "checkbox" && (v[fl.name] === "" || (Array.isArray(v[fl.name]) && !v[fl.name].length))) {
            errBox.textContent = t("common.required", { field: fl.label }); errBox.classList.remove("hidden"); return;
          }
        }
        const msg = validate ? validate(v) : null;
        if (msg) { errBox.textContent = msg; errBox.classList.remove("hidden"); return; }
        finish(v);
      });
      cancel.addEventListener("click", () => finish(null));
      dlg.addEventListener("cancel", (e) => { e.preventDefault(); finish(null); });
      if (live) {
        const box = f.querySelector(".live-preview");
        let seq = 0;
        const update = async () => {
          const my = ++seq;
          try {
            const r = await live(values(), f);
            if (my === seq) box.replaceChildren(r ?? "");
          } catch (err) { if (my === seq) box.replaceChildren(el("span", { class: "error" }, err.message)); }
        };
        f.addEventListener("input", update);
        f.addEventListener("change", update);
        update();
      }
      dlg.showModal();
      const first = Object.values(inputs)[0];
      if (first) first.focus();
    });
  }

  // 위험한 작업: 대상 이름을 직접 입력해야 진행 (extra: 추가 입력 항목)
  function confirmTyped({ title, message, expect, submit, extra = [] }) {
    return form({
      title, intro: message, danger: true, submit: submit || t("common.delete"),
      fields: [...extra, { name: "confirm", label: t("common.type_to_confirm", { name: expect }), required: true,
                           attrs: { autocomplete: "off", spellcheck: "false" } }],
      validate: (v) => (v.confirm !== expect ? t("common.confirm_mismatch") : null),
    });
  }

  function confirmSimple(title, message, submit, danger = false) {
    return form({ title, intro: message, fields: [], submit, danger }).then((v) => v !== null);
  }

  // 표 정렬 도우미
  function sortBy(arr, key, dir) {
    return arr.slice().sort((a, b) => {
      const x = a[key], y = b[key];
      const r = typeof x === "number" && typeof y === "number" ? x - y : String(x ?? "").localeCompare(String(y ?? ""), undefined, { numeric: true });
      return dir === "desc" ? -r : r;
    });
  }

  const fmtTime = (sec) => sec ? new Date(sec * 1000).toLocaleString(document.documentElement.lang === "ko" ? "ko-KR" : "en-US", { hour12: false }) : "-";

  // ------------------------------------------------------------ 클립보드 복사 (http 에서도 동작하도록 대체 경로 포함)
  async function copyText(text) {
    try {
      if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(text); return true; }
    } catch (_) { /* 대체 경로 사용 */ }
    const ta = el("textarea", { class: "offscreen", readonly: "" });
    ta.value = text; document.body.append(ta); ta.select();
    let ok = false;
    try { ok = document.execCommand("copy"); } catch (_) { ok = false; }
    ta.remove();
    return ok;
  }

  // ------------------------------------------------------------ ?q= 로 화면의 필터 입력란 채우기 (통합 검색에서 이동)
  (() => {
    const q = new URLSearchParams(location.search).get("q");
    const input = document.querySelector("input[data-url-filter]");
    if (!q || !input) return;
    input.value = q.slice(0, 100);
    // 검색 결과가 기본 필터(예: 일반 사용자만)에 가려지지 않도록 지정된 체크박스를 끈다
    const off = input.dataset.urlUncheck && document.querySelector(input.dataset.urlUncheck);
    if (off) off.checked = false;
  })();

  // ------------------------------------------------------------ 화면 설정 쿠키 (서버가 첫 화면부터 적용 → 깜빡임 없음)
  function setPref(name, value) {
    document.cookie = `${name}=${value}; path=/; max-age=31536000; SameSite=Strict`;
  }

  // ------------------------------------------------------------ 다크 모드 (쿠키 dac_theme, 없으면 시스템 설정)
  (function themeToggle() {
    const btn = document.getElementById("theme-toggle");
    if (!btn) return;
    const root = document.documentElement;
    const media = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
    const isDark = () => (root.dataset.theme ? root.dataset.theme === "dark" : !!(media && media.matches));
    const render = () => {
      const dark = isDark();
      btn.classList.toggle("is-dark", dark);
      btn.setAttribute("aria-pressed", String(dark));
      btn.querySelector(".theme-label").textContent = dark ? btn.dataset.light : btn.dataset.dark;
      const tip = dark ? btn.dataset.toLight : btn.dataset.toDark;
      btn.title = tip; btn.setAttribute("aria-label", tip);
    };
    btn.addEventListener("click", () => {
      const next = isDark() ? "light" : "dark";
      root.dataset.theme = next;
      setPref("dac_theme", next);
      render();
    });
    if (media && media.addEventListener) media.addEventListener("change", render);
    render();
  })();

  // ------------------------------------------------------------ 왼쪽 메뉴 접기·펴기 (쿠키 dac_nav)
  (function navToggle() {
    const btn = document.getElementById("nav-toggle");
    if (!btn) return;
    const root = document.documentElement;
    btn.addEventListener("click", () => {
      const collapsed = root.classList.toggle("nav-collapsed");
      setPref("dac_nav", collapsed ? "collapsed" : "open");
      const tip = collapsed ? btn.dataset.expand : btn.dataset.collapse;
      btn.setAttribute("aria-expanded", String(!collapsed));
      btn.title = tip; btn.setAttribute("aria-label", tip);
    });
  })();

  // ------------------------------------------------------------ 휴대폰: 왼쪽 메뉴 서랍 (☰ 로 열고, ✕·바깥·Esc 로 닫기)
  (function navDrawer() {
    const openBtn = document.getElementById("nav-open");
    const nav = document.getElementById("sidebar");
    const backdrop = document.getElementById("nav-backdrop");
    if (!openBtn || !nav || !backdrop) return;
    const root = document.documentElement;
    const set = (open) => {
      root.classList.toggle("nav-drawer", open);
      backdrop.hidden = !open;
      openBtn.setAttribute("aria-expanded", String(open));
      if (open) (nav.querySelector(".nav-item.active") || nav.querySelector(".nav-item"))?.focus();
      else if (nav.contains(document.activeElement)) openBtn.focus();
    };
    openBtn.addEventListener("click", () => set(true));
    document.getElementById("nav-close")?.addEventListener("click", () => set(false));
    backdrop.addEventListener("click", () => set(false));
    document.addEventListener("keydown", (e) => { if (e.key === "Escape" && root.classList.contains("nav-drawer")) set(false); });
    window.matchMedia("(min-width: 769px)").addEventListener?.("change", (m) => { if (m.matches) set(false); });
  })();

  // ------------------------------------------------------------ 모달: 배경(바깥) 클릭으로 닫기
  // 취소 버튼·Esc 와 같게 처리한다: cancel 이벤트를 보내므로 입력 대화상자는 '취소'(null)로 끝난다.
  // 안쪽에서 눌러 바깥에서 뗀 경우(글자 선택 끌기)는 닫지 않는다.
  (function backdropClose() {
    let downOn = null;
    const outside = (dlg, e) => {
      const r = dlg.getBoundingClientRect();
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    };
    document.addEventListener("mousedown", (e) => {
      const d = e.target;
      downOn = d instanceof HTMLDialogElement && d.open && outside(d, e) ? d : null;
    });
    document.addEventListener("click", (e) => {
      const d = e.target;
      const ok = d === downOn && d instanceof HTMLDialogElement && d.open && e.detail > 0 && outside(d, e);
      downOn = null;
      if (!ok) return;
      if (d.dispatchEvent(new Event("cancel", { cancelable: true }))) d.close();
    });
  })();

  // 다른 화면에서 넘겨받은 값 (?key=…): 읽고 주소에서 지운다 (새로고침해도 대화상자가 다시 열리지 않게)
  function takeParam(...keys) {
    const u = new URL(location.href);
    for (const k of keys) {
      const v = u.searchParams.get(k);
      if (v) {
        u.searchParams.delete(k);
        history.replaceState(null, "", u.pathname + (u.search || "") + u.hash);
        return { key: k, value: v };
      }
    }
    return null;
  }

  // ------------------------------------------------------------ 오래 걸리는 작업의 진행 상황
  // box 에 단계와 자세한 기록을 보여 주고, 끝나면 onDone(job) 을 부른다. 화면을 닫아도 작업은 계속된다.
  async function watchJob(box, id, onDone = null) {
    const title = el("h2", { "aria-live": "polite" }, t(`job.kind.${id.kind || "any"}`));
    const step = el("p", { "aria-live": "polite" }, t("job.queued"));
    const bar = el("progress", {});
    const log = el("pre", { class: "job-log" });
    const keep = el("p", { class: "muted small" }, t("job.keep_going"));
    box.replaceChildren(el("section", { class: "card" }, title, step, bar, keep,
      el("details", {}, el("summary", {}, t("job.details")), log)));
    let offset = 0, misses = 0;
    for (;;) {
      let j;
      try {
        j = (await getJSON(`/api/jobs/${encodeURIComponent(id.job)}?offset=${offset}`)).data;
        misses = 0;
      } catch (err) {   // 잠깐 끊긴 것이면 계속 기다린다
        if (++misses > 20) throw err;
        await new Promise((r) => setTimeout(r, 1500));
        continue;
      }
      title.textContent = t(`job.kind.${j.kind}`);
      if (j.percent != null) { bar.max = 100; bar.value = j.percent; }
      if (j.log) { log.append(j.log); log.scrollTop = log.scrollHeight; }
      const more = j.offset > offset;
      offset = j.offset;
      if (j.state === "queued" || j.state === "running") {
        if (j.step) step.textContent = t(`job.step.${j.step}`);
        await new Promise((r) => setTimeout(r, 1000));
        continue;
      }
      if (more) continue;   // 남은 기록까지 읽는다
      bar.remove();
      keep.remove();
      const ok = j.state === "success";
      step.className = ok ? "" : "error";
      const left = j.result && j.result.not_restarted || [];
      step.textContent = ok ? t(left.length ? "job.done_partly" : "job.done", { names: left.join(", ") }) : t(`job.error.${j.code}`);
      if (!ok && j.detail) step.after(el("pre", {}, j.detail));
      if (onDone) await onDone(j);
      return j;
    }
  }

  function button(label, fn, cls = "small-btn") {
    const b = el("button", { type: "button", class: `btn ${cls}` }, label);
    b.addEventListener("click", () => Promise.resolve(fn(b)).catch(showError));
    return b;
  }

  // ------------------------------------------------------------ 여러 항목을 하나씩 실행하고 항목별 결과를 보여 준다
  // 네 개씩 나눠 실행하고, 하나가 실패해도 나머지를 계속한다
  async function pool(items, fn) {
    const left = items.slice();
    await Promise.all(Array.from({ length: 4 }, async () => { while (left.length) await fn(left.shift()); }));
  }
  async function runEach(box, title, items, label, fn, note = null) {
    const cells = new Map(items.map((x) => [x, el("td", {}, t("bulk.wait"))]));
    const summary = el("p", { "aria-live": "polite" });
    let ok = 0, fail = 0;
    const count = () => { summary.textContent = [t("bulk.summary", { total: items.length, ok, fail }), note ? note() : ""].join(" "); };
    count();
    box.replaceChildren(el("section", { class: "card spaced" }, el("h2", {}, title), summary,
      el("div", { class: "table-wrap log-pre" }, el("table", { class: "data-table" }, el("tbody", {},
        items.map((x) => el("tr", {}, el("td", { class: "wrap-any" }, el("b", {}, label(x))), cells.get(x)))))),
      button(t("common.close"), () => box.replaceChildren())));
    await pool(items, async (x) => {
      cells.get(x).textContent = t("bulk.run");
      try { await fn(x); ok++; cells.get(x).replaceChildren(chip(t("bulk.ok"), "good")); }
      catch (err) { fail++; cells.get(x).replaceChildren(chip(t("bulk.fail"), "danger"), " ", err.message); }
      count();
    });
  }

  // 데이터베이스 접속 정보. 비밀번호는 '보기'를 눌렀을 때만 가져온다
  function secretBox(name) {
    const area = el("div", { class: "spaced-top" });
    const load = button(t("secret.show"), async () => {
      const d = (await send(`/api/stacks/${encodeURIComponent(name)}/secret`, "POST", {})).data;
      const row = (k, v) => v ? [el("dt", {}, t(`secret.${k}`)), el("dd", {}, el("code", {}, v))] : [];
      const copy = button(t("secret.copy"), async (b) => { b.textContent = t(await copyText(d.password) ? "secret.copied" : "secret.copy_failed"); });
      area.replaceChildren(el("dl", { class: "kv" }, row("user", d.user), row("database", d.database), row("password", d.password)), el("div", { class: "toolbar spaced-top" }, copy));
    }, "");
    area.append(load);
    return area;
  }

  // 내 파일 올리기: 폴더 또는 zip. 앱이면 실행할 파일과 번호를 확인받는다. onReady({upload, entry, port}, 종류)
  // 화면마다 받을 수 있는 종류(kinds)가 다르다
  function uploadBox(kinds, onReady) {
    const msg = el("p", { role: "status" }), next = el("div", {});
    const pickZip = el("input", { type: "file", accept: ".zip,.war", id: "up-zip" }), pickDir = el("input", { type: "file", webkitdirectory: "", id: "up-dir" });
    async function go(input, folder) {
      if (!input.files.length) return;
      next.replaceChildren();
      const form = new FormData();
      let size = 0;
      for (const f of input.files) {
        if (folder && /(^|\/)(node_modules|\.git|__pycache__|\.?venv)\//.test(f.webkitRelativePath)) continue;
        form.append("file", f, "f");
        size += f.size;
        if (folder) form.append("path", f.webkitRelativePath);
      }
      msg.className = "";
      msg.textContent = t("upload.sending");
      pickZip.disabled = pickDir.disabled = true;
      try {
        if (size > 200 * 1048576) throw new Error(t("upload.error.too_big"));
        const d = (await request("/api/uploads", { method: "POST", body: form })).data;
        if (!kinds.includes(d.kind)) throw new Error(t(kinds.includes("static") ? "upload.need_site" : "upload.need_app"));
        msg.textContent = t("upload.ok", { files: d.files, size: fmt.bytes(d.bytes) }) + (d.skipped ? " " + t("upload.skipped", { n: d.skipped }) : "");
        next.replaceChildren(ask(d));
      } catch (err) { msg.className = "error"; msg.textContent = err.message; }
      finally { pickZip.disabled = pickDir.disabled = false; input.value = ""; }
    }
    function ask(d) {
      if (d.kind === "static" || d.kind === "java") return button(t("common.next"), () => onReady({ upload: d.upload, entry: null, port: null }, d.kind), "primary");
      const err = el("p", { class: "error", role: "alert" });
      const entry = el("select", { id: "up-entry" }, d.start ? el("option", { value: "" }, "npm start") : d.entry ? null : el("option", { value: "?" }, t("upload.choose")),
        d.entries.map((x) => el("option", { value: x }, x)));
      if (!d.start && d.entry) entry.value = d.entry;
      const port = el("input", { type: "number", id: "up-port", min: "1", max: "65535" });
      port.value = d.port || "";
      return el("div", {}, el("p", {}, t(`upload.kind.${d.kind}`)),
        el("div", { class: "field" }, el("label", { for: "up-entry" }, t("upload.entry")), entry),
        el("div", { class: "field" }, el("label", { for: "up-port" }, t("upload.port")), port, el("small", { class: "muted" }, t(d.port ? "upload.port_found" : "upload.port_help"))),
        el("p", { class: "muted" }, t("upload.app_note")), err,
        button(t("common.next"), () => {
          const p = Number(port.value);
          if (entry.value === "?" || !(p >= 1 && p <= 65535)) { err.textContent = t("upload.fill"); return null; }
          return onReady({ upload: d.upload, entry: entry.value || null, port: p }, d.kind);
        }, "primary"));
    }
    pickZip.addEventListener("change", () => go(pickZip, false));
    pickDir.addEventListener("change", () => go(pickDir, true));
    return el("div", { class: "card" }, el("p", {}, t(kinds.includes("static") ? "upload.site_help" : "upload.app_help")),
      el("div", { class: "field" }, el("label", { for: "up-dir" }, t("upload.folder")), pickDir),
      el("div", { class: "field" }, el("label", { for: "up-zip" }, t("upload.zip")), pickZip), msg, next);
  }

  // 모든 화면의 메뉴에 확인하지 않은 알림 수를 보여 준다
  async function alertBadge() {
    const a = document.querySelector('#sidebar a[href="/monitor"] .nav-text');
    if (!a) return;
    let n = 0;
    try { n = (await getJSON("/api/alerts/count")).data.alerts; } catch (e) { return; }   // 배지 때문에 화면에 오류를 띄우지 않는다
    a.querySelector(".nav-count")?.remove();
    if (n) a.append(" ", el("span", { class: "nav-count", title: t("alert.count", { n }) }, String(n)));
  }
  alertBadge();
  setInterval(() => { if (!document.hidden) alertBadge(); }, 60000);

  return { alertBadge, uploadBox, secretBox, button, pool, runEach, watchJob, t, el, chip, getJSON, send, showError, fmt, toast, act, form, confirmTyped, confirmSimple, sortBy, fmtTime, copyText, takeParam };
})();

// 한 번만 제출하는 양식 (로그인): 휴대폰 자동 입력·키보드 '이동'·버튼이 겹쳐 두 번 보내지는 것을 막는다.
(function () {
  const reset = (f) => {
    delete f.dataset.sent;
    f.querySelectorAll("button[type=submit]").forEach((b) => { b.disabled = false; });
  };
  document.addEventListener("submit", (e) => {
    const f = e.target;
    if (!(f instanceof HTMLFormElement) || !f.classList.contains("submit-once")) return;
    if (f.dataset.sent) { e.preventDefault(); return; }
    f.dataset.sent = "1";
    setTimeout(() => f.querySelectorAll("button[type=submit]").forEach((b) => { b.disabled = true; }), 0);
    setTimeout(() => reset(f), 15000);   // 응답이 오지 않으면 다시 보낼 수 있게
  });
  // 뒤로 가기로 돌아온 화면(bfcache)은 다시 제출할 수 있게
  window.addEventListener("pageshow", () => document.querySelectorAll("form.submit-once").forEach(reset));
})();
