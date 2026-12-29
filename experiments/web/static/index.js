"use strict";
fetch("/api/version").then(r => r.json()).then(r => {
  const el = document.getElementById("engine");
  el.textContent = r.ok ? `도커 ${r.data.engine} · 서버 API ${r.data.api_server} (최소 ${r.data.api_min}) · 사용 ${r.data.api_used}`
                        : `중개 서비스 오류: ${r.code} ${r.detail || ""}`;
});
