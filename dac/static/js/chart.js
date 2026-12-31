"use strict";
// 시간에 따라 바뀌는 값 하나를 그리는 그래프. 서버 화면과 컨테이너 상세가 함께 쓴다.
(() => {
  const { t, el, fmt } = window.DAC;
  const NS = "http://www.w3.org/2000/svg";
  const svg = (tag, attrs = {}, ...kids) => { const n = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v); n.append(...kids); return n; };
  const rate = (v) => v == null ? "-" : `${fmt.bytes(v)}/s`, pct = (v) => v == null ? "-" : `${v > 0 && v < 10 ? v.toFixed(1) : Math.round(v)}%`;

  // ---------- 그래프 하나 = 값 하나. 값이 없는 때는 선을 잇지 않는다
  const nice = (v) => { if (!(v > 0)) return 1; const p = 10 ** Math.floor(Math.log10(v)); return [1, 2, 2.5, 5, 10].find((x) => x * p >= v) * p; };
  function top(max, unit) {
    if (unit === "pct") return Math.min(100, Math.max(5, nice(max)));
    let k = 1;   // 바이트는 1024 단위로 눈금을 맞춘다
    while (max / k >= 1024) k *= 1024;
    return nice(max / k) * k;
  }
  const when = (ts, d, full = false) => new Date(ts * 1000).toLocaleString(document.documentElement.lang === "ko" ? "ko-KR" : "en-US",
    full ? { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false } : d.to - d.from <= 86400 ? { hour: "2-digit", minute: "2-digit", hour12: false } : { month: "numeric", day: "numeric" });

  const MARK = { start: "↻", edit: "✎", update: "⇧" };
  // d: /api/monitor/points 의 응답. width: 그래프가 들어갈 폭. limit: 메모리 제한 (지금 값)
  function chart(d, title, col, unit, width, limit = null) {
    const show = unit === "pct" ? pct : unit === "rate" ? rate : fmt.bytes;
    const pts = d.points.map((r) => [r[0], r[col]]).filter((p) => p[1] != null);
    const card = el("section", { class: "card chart" }, el("div", { class: "chart-head" }, el("h3", {}, title), el("span", { class: "chart-now" }, pts.length ? show(pts[pts.length - 1][1]) : "")));
    if (!pts.length) { card.append(el("p", { class: "muted" }, t("monitor.no_data"))); return card; }
    const area = el("div", { class: "chart-area" });
    card.append(area);
    const W = Math.max(240, width), H = 150, L = 62, B = 20, T = 8;
    const most = Math.max(...pts.map((p) => p[1])), near = limit && limit <= most * 3, max = top(near ? Math.max(most, limit * 1.05) : most, unit);   // 제한이 한참 위면 선 대신 글로 적는다. 눈금을 맞추면 값이 바닥에 붙는다
    if (limit && !near) card.querySelector("h3").append(el("small", { class: "muted" }, ` ${t("box.limit", { size: show(limit) })}`));
    const x = (ts) => L + (W - L - 6) * (ts - d.from) / (d.to - d.from), y = (v) => T + (H - T - B) * (1 - v / max);
    const s = svg("svg", { width: W, height: H, viewBox: `0 0 ${W} ${H}`, role: "img", tabindex: "0", "aria-label": (limit ? `${t("box.limit", { size: show(limit) })}. ` : "") + t("monitor.chart_label", { title, min: show(Math.min(...pts.map((p) => p[1]))), max: show(Math.max(...pts.map((p) => p[1]))), now: show(pts[pts.length - 1][1]) }) });
    for (const f of [0, 0.5, 1]) {
      s.append(svg("line", { class: "grid", x1: L, x2: W - 6, y1: y(max * f), y2: y(max * f) }), svg("text", { x: L - 6, y: y(max * f) + 4, "text-anchor": "end" }, show(max * f)));
    }
    for (let i = 0; i <= 3; i++) {
      const ts = d.from + (d.to - d.from) * i / 3;
      s.append(svg("text", { x: x(ts), y: H - 4, "text-anchor": i === 0 ? "start" : i === 3 ? "end" : "middle" }, when(ts, d)));
    }
    const marks = (d.marks || []).filter((m) => m.ts >= d.from && m.ts <= d.to);   // 예전 버전의 노드에는 없다
    for (const m of marks) s.append(svg("line", { class: "mark", x1: x(m.ts), x2: x(m.ts), y1: T + 10, y2: H - B }), svg("text", { class: "mark-t", x: x(m.ts), y: T + 6, "text-anchor": "middle" }, MARK[m.kind] || "↻"));
    if (near) s.append(svg("line", { class: "limit", x1: L, x2: W - 6, y1: y(limit), y2: y(limit) }), svg("text", { class: "limit-t", x: L + 4, y: y(limit) + 13 }, t("box.limit", { size: show(limit) })));
    let path = "", prev = null;
    pts.forEach(([ts, v], i) => {
      const joined = prev && ts - prev <= d.step * 2.5, next = pts[i + 1] && pts[i + 1][0] - ts <= d.step * 2.5;
      path += `${joined ? "L" : "M"}${x(ts).toFixed(1)} ${y(v).toFixed(1)}`;
      if (!joined && !next) s.append(svg("circle", { class: "dot", cx: x(ts), cy: y(v), r: 2 }));   // 혼자 떨어진 값
      prev = ts;
    });
    const cross = svg("line", { class: "cross hidden", y1: T, y2: H - B }), dot = svg("circle", { class: "dot hidden", r: 4 });
    s.append(svg("path", { class: "line", d: path }), cross, dot);
    const tip = el("div", { class: "chart-tip", "aria-live": "polite" });
    let at = pts.length - 1;
    const point = (i) => {
      at = Math.max(0, Math.min(pts.length - 1, i));
      const [ts, v] = pts[at];
      for (const n of [cross, dot]) n.classList.remove("hidden");
      cross.setAttribute("x1", x(ts)); cross.setAttribute("x2", x(ts));
      dot.setAttribute("cx", x(ts)); dot.setAttribute("cy", y(v));
      const m = marks.filter((k) => Math.abs(x(k.ts) - x(ts)) < 6).pop();
      tip.replaceChildren(el("b", {}, show(v)), ` ${when(ts, d, true)}`, m ? ` · ${MARK[m.kind]} ${t(`mark.${m.kind}`)} ${when(m.ts, d, true)}` : "");
    };
    const clear = () => { cross.classList.add("hidden"); dot.classList.add("hidden"); tip.replaceChildren(); };
    s.addEventListener("pointermove", (e) => {
      const ts = d.from + (e.offsetX - L) / (W - L - 6) * (d.to - d.from);
      let best = 0;
      pts.forEach((p, i) => { if (Math.abs(p[0] - ts) < Math.abs(pts[best][0] - ts)) best = i; });
      point(best);
    });
    s.addEventListener("pointerleave", clear);
    s.addEventListener("blur", clear);
    s.addEventListener("keydown", (e) => { const m = { ArrowLeft: -1, ArrowRight: 1 }[e.key]; if (m) { e.preventDefault(); point(at + m); } });
    area.append(s, tip);
    const kinds = Object.keys(MARK).filter((k) => marks.some((m) => m.kind === k));
    if (kinds.length) card.append(el("p", { class: "muted small mark-l" }, kinds.map((k) => el("span", {}, `${MARK[k]} ${t(`mark.${k}`)} `))));
    return card;
  }
  Object.assign(window.DAC, { chart, svg, pct, rate });
})();
