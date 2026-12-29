"use strict";
(function () {
  const sel = document.getElementById("container"), log = document.getElementById("log"),
        status = document.getElementById("status");
  let es = null, count = 0;
  function stop() { if (es) { es.close(); es = null; status.textContent = `멈춤 (${count}줄)`; } }
  function start() {
    stop(); log.textContent = ""; count = 0;
    es = new EventSource(`/api/logs/${encodeURIComponent(sel.value)}/stream?tail=200`);
    es.onmessage = (m) => {
      const ev = JSON.parse(m.data);
      if (ev.event === "line") {
        const span = document.createElement("span");
        if (ev.stream === "stderr") span.className = "stderr";
        span.textContent = ev.line + "\n";
        const bottom = log.scrollTop + log.clientHeight >= log.scrollHeight - 4;
        log.appendChild(span);
        while (log.childNodes.length > 5000) log.removeChild(log.firstChild);
        if (bottom) log.scrollTop = log.scrollHeight;
        count++;
        status.textContent = `받는 중 (${count}줄, 지연 ${Math.max(0, Date.now() - ev.t * 1000).toFixed(0)}ms)`;
      } else if (ev.event === "error" || ev.ok === false) {
        status.textContent = `오류: ${ev.code} ${JSON.stringify(ev.detail || "")}`; stop();
      } else if (ev.event === "end" || ev.event === "closed") { status.textContent = "로그가 끝났습니다"; stop(); }
    };
    es.onerror = () => { status.textContent = "연결이 끊겨 다시 시도하는 중…"; };
  }
  document.getElementById("start").addEventListener("click", start);
  document.getElementById("stop").addEventListener("click", stop);
  dacFillContainers(sel, status);
})();
