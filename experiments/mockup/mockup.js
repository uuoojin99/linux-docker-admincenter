"use strict";
// '서비스 만들기' 화면 시안. 실제로 아무것도 만들지 않는다.
// ?nodocker=1 : 도커가 없는 상태부터 시작   ?test=1 : 진행 시간과 누른 순서를 아래에 표시 (사용성 시험용)
(function () {
  const q = new URLSearchParams(location.search);
  const $ = (id) => document.getElementById(id);
  const state = { kind: null, source: null, who: null, dbkind: null, services: [], step: 1 };
  const started = Date.now();
  const clicks = [];
  let dockerReady = q.get("nodocker") !== "1";

  const KIND = {
    site: { title: "홈페이지", mem: 64, boxes: ["접속", "웹 서버"], name: "my-site", pass: false },
    blog: { title: "블로그", mem: 512, boxes: ["접속", "블로그", "데이터베이스"], name: "my-blog", pass: true },
    app: { title: "웹 앱 + 데이터베이스", mem: 768, boxes: ["접속", "웹 서버", "내 앱", "데이터베이스"], name: "my-app", pass: true },
    db: { title: "데이터베이스", mem: 256, boxes: ["다른 프로그램", "데이터베이스"], name: "my-db", pass: true },
  };
  const WHO = { local: "이 서버에서만", lan: "같은 네트워크", internet: "인터넷" };

  function log(what) {
    clicks.push(`${((Date.now() - started) / 1000).toFixed(0)}s ${what}`);
    if (q.get("test") === "1") {
      const f = $("testinfo"); f.hidden = false;
      f.textContent = `시험 기록: ${clicks.join(" → ")}`;
    }
  }

  function show(view) {
    for (const v of document.querySelectorAll(".view")) v.hidden = v.id !== view;
    for (const a of document.querySelectorAll(".top nav a[data-go]")) a.classList.toggle("nav-on", a.dataset.go === view);
    if (view === "wizard") {
      if (!dockerReady) { show("home"); $("nodocker").scrollIntoView(); flash($("nodocker")); return; }
      reset(); go(1);
    }
    if (view === "home") renderHome();
  }

  function flash(el) { el.classList.add("sel"); setTimeout(() => el.classList.remove("sel"), 800); }

  function reset() {
    Object.assign(state, { kind: null, source: null, who: null, dbkind: null });
    for (const c of document.querySelectorAll(".choice")) c.classList.remove("sel");
    $("upload-box").hidden = $("git-box").hidden = $("db-box").hidden = true;
    $("creating").hidden = true; $("create").disabled = false; $("fill").style.width = "0";
    $("upload-name").textContent = ""; $("git-url").value = "";
  }

  function go(n) {
    state.step = n;
    for (const s of document.querySelectorAll(".step")) s.hidden = Number(s.dataset.step) !== n;
    document.querySelectorAll("#steps li").forEach((li, i) => {
      li.classList.toggle("on", i + 1 === n); li.classList.toggle("done", i + 1 < n);
    });
    if (n === 2) setupStep2();
    if (n === 4) review();
    window.scrollTo(0, 0);
  }

  function setupStep2() {
    const isDb = state.kind === "db";
    document.querySelector('[data-step="2"] h1').textContent = isDb ? "어떤 데이터베이스를 쓸까요?" : "내용은 어디 있나요?";
    document.querySelector('[data-step="2"] .choices[data-field="source"]').hidden = isDb;
    $("db-box").hidden = !isDb;
    if (isDb) document.querySelector("#db-box > p").hidden = true;
    updateNext2();
  }

  function updateNext2() {
    let ok;
    if (state.kind === "db") ok = !!state.dbkind;
    else if (state.source === "upload") ok = $("upload-input").files.length > 0;
    else if (state.source === "git") ok = /^https:\/\/\S+\/\S+/.test($("git-url").value.trim());
    else ok = state.source === "example";
    $("next2").disabled = !ok;
  }

  function port() { return Number($("a-port").value) || 8080; }
  function addr() {
    const host = state.who === "local" ? "127.0.0.1" : "192.168.0.20";
    return state.kind === "db" ? `${host}:${state.dbkind === "Redis" ? 6379 : state.dbkind === "MySQL" ? 3306 : 5432} (프로그램에서 접속)` : `http://${host}:${port()}`;
  }

  function review() {
    const k = KIND[state.kind];
    $("r-title").textContent = state.kind === "db" ? `${k.title} (${state.dbkind})` : k.title;
    const d = $("diagram"); d.textContent = "";
    k.boxes.forEach((b, i) => {
      if (i) { const a = document.createElement("span"); a.className = "arrow"; a.textContent = "→"; d.appendChild(a); }
      const el = document.createElement("span"); el.className = "box"; el.textContent = b; d.appendChild(el);
    });
    $("a-name").value = k.name;
    $("r-addr").textContent = addr();
    $("r-who").textContent = WHO[state.who];
    $("r-mem").textContent = `약 ${k.mem}MB (이 서버의 남은 메모리 2.5GB)`;
    $("r-internet").hidden = state.who !== "internet";
  }

  function create() {
    $("create").disabled = true; $("creating").hidden = false;
    const steps = ["필요한 프로그램을 내려받는 중…", "저장 데이터를 준비하는 중…", "서비스를 시작하는 중…", "정상인지 확인하는 중…"];
    let i = 0;
    const t = setInterval(() => {
      $("fill").style.width = `${((i + 1) / steps.length) * 100}%`;
      $("creating-text").textContent = steps[i];
      if (++i > steps.length) { clearInterval(t); done(); }
    }, 700);
  }

  function password() {
    const a = new Uint8Array(12); crypto.getRandomValues(a);
    const chars = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789";
    return Array.from(a, (x) => chars[x % chars.length]).join("");
  }

  function done() {
    const k = KIND[state.kind], name = $("a-name").value.trim() || k.name, pw = password();
    state.services.push({ name, title: k.title, addr: addr(), who: state.who });
    $("d-name").textContent = name;
    $("d-addr").textContent = addr();
    $("d-pass-row").hidden = !k.pass;
    $("d-pass").dataset.pw = pw; $("d-pass").textContent = "••••••••••••"; $("show-pass").textContent = "보기";
    $("open-service").hidden = state.kind === "db";
    $("d-lan").hidden = state.who !== "lan";
    log(`완료(${Math.round((Date.now() - started) / 1000)}초)`);
    go(5);
  }

  function renderHome() {
    const list = $("list"); list.textContent = "";
    $("empty").hidden = state.services.length > 0 || !dockerReady;
    $("nodocker").hidden = dockerReady;
    for (const s of state.services) {
      const c = document.createElement("div"); c.className = "card svc";
      const dot = document.createElement("span"); dot.className = "dot"; dot.title = "실행 중";
      const g = document.createElement("div"); g.className = "grow";
      const b = document.createElement("b"); b.textContent = s.name;
      const m = document.createElement("div"); m.className = "muted"; m.textContent = `${s.title} · ${s.addr} · ${WHO[s.who]}`;
      g.append(b, m);
      const open = document.createElement("button"); open.type = "button"; open.textContent = "열기";
      open.addEventListener("click", () => alert("시안: 새 창에서 서비스가 열립니다"));
      c.append(dot, g, open); list.appendChild(c);
    }
    if (state.services.length) {
      const more = document.createElement("button"); more.type = "button"; more.className = "primary";
      more.textContent = "+ 서비스 만들기"; more.dataset.go = "wizard"; list.appendChild(more);
    }
  }

  // ---- 이벤트 ----
  document.addEventListener("click", (e) => {
    const go_ = e.target.closest("[data-go]");
    if (go_) { e.preventDefault(); log(go_.textContent.trim()); show(go_.dataset.go); return; }
    const ch = e.target.closest(".choice");
    if (ch) {
      const group = ch.closest(".choices"), field = group.dataset.field;
      for (const c of group.querySelectorAll(".choice")) c.classList.toggle("sel", c === ch);
      state[field] = ch.dataset.value;
      log(ch.querySelector("b").textContent);
      if (field === "kind") go(2);
      else if (field === "source") {
        $("upload-box").hidden = state.source !== "upload";
        $("git-box").hidden = state.source !== "git";
        updateNext2();
        if (state.source === "example") go(3);
      } else if (field === "dbkind") { updateNext2(); go(3); }
      else if (field === "who") go(4);
      return;
    }
    if (e.target.closest(".back")) { log("이전"); go(state.step - 1); }
  });
  $("next2").addEventListener("click", () => { log("다음"); go(3); });
  $("upload-input").addEventListener("change", (e) => {
    const f = e.target.files;
    $("upload-name").textContent = f.length ? `${f.length}개 파일 선택: ${Array.from(f).slice(0, 3).map(x => x.name).join(", ")}${f.length > 3 ? " …" : ""}` : "";
    updateNext2();
  });
  $("git-url").addEventListener("input", updateNext2);
  $("a-port").addEventListener("input", () => { $("r-addr").textContent = addr(); });
  $("create").addEventListener("click", () => { log("서비스 만들기"); create(); });
  $("open-service").addEventListener("click", () => { log("서비스 열기"); alert(`시안: 새 창에서 ${addr()} 이 열립니다`); });
  $("show-pass").addEventListener("click", () => {
    const el = $("d-pass"), shown = el.textContent === el.dataset.pw;
    el.textContent = shown ? "••••••••••••" : el.dataset.pw; $("show-pass").textContent = shown ? "보기" : "숨기기";
  });
  $("copy-pass").addEventListener("click", () => {
    navigator.clipboard?.writeText($("d-pass").dataset.pw).then(() => { $("copy-pass").textContent = "복사됨"; },
      () => { $("copy-pass").textContent = "복사 실패: ‘보기’를 눌러 적어 두세요"; });
  });
  $("install-docker").addEventListener("click", () => {
    log("도커 설치");
    $("install-docker").disabled = true; const p = $("install-progress"); p.hidden = false;
    const msgs = ["설치할 수 있는지 확인하는 중…", "내려받는 중…", "설치하는 중…", "설치했습니다. 이제 서비스를 만들 수 있습니다."];
    msgs.forEach((m, i) => setTimeout(() => {
      p.textContent = m;
      if (i === msgs.length - 1) { dockerReady = true; setTimeout(renderHome, 1500); }
    }, 900 * (i + 1)));
  });

  renderHome();
})();
