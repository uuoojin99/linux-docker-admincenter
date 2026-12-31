"use strict";
// 누가 접속할 수 있나요? 도커가 연 포트를 접속할 수 있는 범위로 나눈다. 넓은 화면에서는 오른쪽에 두고, 좁은 화면에서는 접어 둔다.
window.DAC.access = (aside, before, open) => {
  const { t, el } = window.DAC;
  const GROUPS = [["internet", "warn", "!"], ["lan", "busy", "◐"], ["local", "ok", "●"], ["none", "stop", "■"]], wide = matchMedia("(min-width: 1280px)");
  const body = el("div", {}), node = el("details", { class: "acc" }, el("summary", {}, el("h2", {}, t("access.title"))), body);
  let sig = "";

  // {범위: [{s, name, ports, host}]}. 한 컨테이너가 범위마다 다른 포트를 열었으면 여러 곳에 나온다
  function sort(servers) {
    const out = { internet: [], lan: [], local: [], none: [], off: 0, lost: 0 };
    for (const s of servers) {
      if (s.lost) { out.lost++; continue; }
      for (const c of s.data?.containers || []) {
        if (c.state !== "running") { out.off++; continue; }
        const add = (k, ports, host = false) => out[k].push({ s, name: c.name, host, ports });
        if (c.networks.includes("host")) { add("internet", [], true); continue; }   // 포트 목록은 비어 있지만 서버의 모든 포트를 그대로 쓴다
        const text = (p) => `:${p.public}${p.proto === "udp" ? "/udp" : ""}`;
        for (const k of ["internet", "lan", "local"]) { const of = [...new Set(c.ports.filter((p) => p.scope === k).map(text))]; if (of.length) add(k, of); }
        if (!c.ports.length) add("none", []);
      }
    }
    return out;
  }
  function draw(servers) {
    const d = sort(servers), now = JSON.stringify([servers.length, d.off, d.lost, GROUPS.map(([k]) => d[k].map((x) => [x.s.id, x.name, x.ports, x.host]))]);
    if (now === sig) return;
    sig = now;
    const at = body.contains(document.activeElement) ? document.activeElement.dataset.of : null;
    body.replaceChildren(el("p", { class: "muted small" }, t("access.help")), ...GROUPS.map(([k, cls, icon]) => el("section", { class: `acc-g ${k}` },
      el("h3", {}, el("i", { class: `st ${cls}`, "aria-hidden": "true" }, icon), " ", t(`access.${k}`), " ", el("span", { class: "cnt" }, String(d[k].length))),
      d[k].length ? el("ul", {}, d[k].map((x) => {
        const b = el("button", { type: "button", class: "link-btn", "data-of": `${k}:${x.s.id}/${x.name}` }, x.name);
        b.addEventListener("click", () => open(x.s, x.name));
        return el("li", {}, b, servers.length > 1 ? el("small", { class: "muted" }, ` ${x.s.name}`) : null, x.host ? el("small", {}, ` ${t("access.host")}`) : x.ports.length ? el("span", { class: "acc-p" }, ` ${x.ports.join(" ")}`) : null);
      })) : el("p", { class: "muted small" }, t("box.none")))),
    ...[d.off ? t("access.off", { n: d.off }) : "", d.lost ? t("access.lost", { n: d.lost }) : ""].filter(Boolean).map((x) => el("p", { class: "muted small" }, x)));
    if (at) body.querySelector(`[data-of="${CSS.escape(at)}"]`)?.focus({ preventScroll: true });
  }
  function place() {
    aside.hidden = !wide.matches;
    if (wide.matches) aside.append(node); else before.before(node);
    node.open = wide.matches;
  }
  wide.addEventListener("change", place);
  place();
  return { draw, sort };
};
