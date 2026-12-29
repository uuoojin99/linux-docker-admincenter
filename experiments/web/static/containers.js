"use strict";
// 컨테이너 목록을 select 에 채운다 (logs.js, terminal.js 가 함께 씀)
function dacFillContainers(select, status) {
  return fetch("/api/containers").then(r => r.json()).then(r => {
    if (!r.ok) { status.textContent = `중개 서비스 오류: ${r.code}`; return; }
    select.textContent = "";
    for (const c of r.data) {
      const o = document.createElement("option");
      o.value = c.name;
      o.textContent = `${c.name} (${c.state})`;
      select.appendChild(o);
    }
  });
}
