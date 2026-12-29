"use strict";
(function () {
  const sel = document.getElementById("container"), status = document.getElementById("status"),
        box = document.getElementById("term");
  const violations = [];
  document.addEventListener("securitypolicyviolation", (e) => {
    violations.push({ directive: e.violatedDirective, blocked: e.blockedURI, sample: e.sample || "" });
  });

  const term = new Terminal({ cols: 100, rows: 28, cursorBlink: true, fontSize: 14 });
  term.open(box);
  let es = null, session = null, pending = "", timer = null;

  function post(url, body) {
    return fetch(url, { method: "POST", headers: { "Content-Type": "application/json", "X-DAC": "1" },
                        body: JSON.stringify(body) }).then(r => r.json());
  }
  function b64(str) {
    const bytes = new TextEncoder().encode(str); let bin = "";
    for (const b of bytes) bin += String.fromCharCode(b);
    return btoa(bin);
  }
  function unb64(s) { const bin = atob(s); const u = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i); return u; }

  // 입력은 짧게 모아 POST 로 보낸다 (출력은 SSE)
  term.onData((d) => {
    if (!session) return;
    pending += d;
    if (!timer) timer = setTimeout(() => {
      const data = pending; pending = ""; timer = null;
      post("/api/term/input", { session, data: b64(data) }).then(r => {
        if (!r.ok) status.textContent = `입력 실패: ${r.code}`;
      });
    }, 15);
  });
  term.onResize(({ rows, cols }) => { if (session) post("/api/term/resize", { session, rows, cols }); });

  function disconnect() {
    if (es) { es.close(); es = null; }
    session = null; status.textContent = "끊김";
  }
  function connect() {
    disconnect(); term.reset();
    es = new EventSource(`/api/term/${encodeURIComponent(sel.value)}/stream?rows=${term.rows}&cols=${term.cols}`);
    es.onmessage = (m) => {
      const ev = JSON.parse(m.data);
      if (ev.event === "session") { session = ev.session; status.textContent = `접속됨 · ${ev.commands[0]}`; term.focus(); }
      else if (ev.event === "out") term.write(unb64(ev.data));
      else if (ev.event === "exit" || ev.event === "end" || ev.event === "closed") { status.textContent = "셸이 끝났습니다"; disconnect(); }
      else if (ev.ok === false) {
        status.textContent = ev.code === "policy_denied"
          ? "이 컨테이너는 위험한 설정이 있어 터미널 접속을 막았습니다: " + ev.detail.map(v => v.code).join(", ")
          : `오류: ${ev.code} ${JSON.stringify(ev.detail || "")}`;
        disconnect();
      }
    };
    es.onerror = () => { if (!session) { status.textContent = "연결 실패"; disconnect(); } };
  }
  document.getElementById("connect").addEventListener("click", connect);
  document.getElementById("disconnect").addEventListener("click", disconnect);

  // ?selftest=1 : 도커 없이 엄격한 CSP 아래에서 xterm 이 그려지는지 점검하고 결과를 서버로 보낸다
  if (new URLSearchParams(location.search).get("selftest") === "1") {
    term.write("DAC selftest \x1b[31mRED\x1b[0m 한글 ✓\r\n$ ");
    setTimeout(() => {
      const rows = box.querySelector(".xterm-rows");
      const text = rows ? rows.textContent : "";
      const firstSpan = box.querySelector(".xterm-rows span");
      const helper = box.querySelector(".xterm-helper-textarea");
      const screen = box.querySelector(".xterm-screen");
      const result = {
        ua: navigator.userAgent,
        xterm_loaded: typeof Terminal === "function",
        text_rendered: text.includes("DAC selftest") && text.includes("RED"),
        helper_hidden: helper ? getComputedStyle(helper).opacity === "0" || getComputedStyle(helper).left.startsWith("-") : null,
        screen_width: screen ? screen.getBoundingClientRect().width : 0,
        red_color: (Array.from(box.querySelectorAll(".xterm-rows span")).find(s => s.textContent.includes("RED")) || {}).className
          ? getComputedStyle(Array.from(box.querySelectorAll(".xterm-rows span")).find(s => s.textContent.includes("RED"))).color : null,
        cell_height: (box.querySelector(".xterm-rows > div") || { getBoundingClientRect: () => ({ height: 0 }) }).getBoundingClientRect().height,
        violations,
      };
      status.textContent = JSON.stringify(result);
      post("/api/selftest", result);
    }, 1500);
  } else {
    dacFillContainers(sel, status);
  }
})();
