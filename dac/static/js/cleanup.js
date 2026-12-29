"use strict";
// 자원 정리: 지금 쓰지 않는 것을 보여 주고, 고른 것만 하나씩 지운다. 처음에는 다시 만들 수 있는 것만 골라 둔다.
(() => {
  const { t, el, fmt, button, getJSON, send, showError, confirmTyped, runEach } = window.DAC;
  const box = document.getElementById("cleanup");
  const resultBox = document.getElementById("results");
  const post = (url, body) => send(url, "POST", body);
  // 지우는 순서: 컨테이너 → 이미지·네트워크·볼륨. 볼륨은 데이터이므로 따로 경고한다
  const KINDS = {
    cache: { checked: true, run: () => post("/api/cleanup/cache", {}) },
    images: { checked: false, run: (x) => post("/api/images/remove", { image: x.name, confirm: x.name }) },
    containers: { checked: false, run: (x) => post(`/api/containers/${x.id}/remove`, { confirm: x.name }) },
    networks: { checked: false, run: (x) => post("/api/networks/remove", { network: x.name, confirm: x.name }) },
    volumes: { checked: false, run: (x) => post("/api/volumes/remove", { volume: x.name, confirm: x.name }) },
  };

  async function load() {
    const d = (await getJSON("/api/cleanup")).data;
    d.cache = d.cache ? [{ name: t("cleanup.cache_item"), size: d.cache }] : [];
    const picked = new Map();   // 체크박스 → 항목
    const total = el("p", { "aria-live": "polite" });
    const go = button(t("cleanup.run"), run, "danger-solid");
    const chosen = () => [...picked].filter(([cb]) => cb.checked).map(([, x]) => x);
    const update = () => {
      const c = chosen();
      total.textContent = t("cleanup.total", { n: c.length, size: fmt.bytes(c.reduce((s, x) => s + (x.size || 0), 0)) });
      go.disabled = !c.length;
    };
    async function run() {
      const c = chosen(), vols = c.filter((x) => x.kind === "volumes");
      const list = el("ul", { class: "log-pre" }, c.map((x) => el("li", {}, `${t(`cleanup.${x.kind}`)}: ${x.label}`)));
      const ok = await confirmTyped({ title: t("cleanup.confirm", { n: c.length }), expect: t("common.delete"), submit: t("cleanup.run"),
        message: el("div", {}, el("p", {}, t("cleanup.confirm_body")), vols.length ? el("p", { class: "warn-text" }, t("cleanup.volume_warning", { n: vols.length })) : null, list) });
      if (!ok) return;
      box.replaceChildren();
      let freed = 0;
      await runEach(resultBox, t("cleanup.title_result"), c, (x) => `${t(`cleanup.${x.kind}`)}: ${x.label}`, async (x) => {
        const r = await KINDS[x.kind].run(x);
        freed += r.data && r.data.reclaimed != null ? r.data.reclaimed : x.size || 0;
      }, () => t("cleanup.freed", { size: fmt.bytes(freed) }));
      await load();
    }

    const cards = Object.entries(KINDS).filter(([k]) => d[k].length).map(([kind, def]) => {
      const boxes = d[kind].map((x) => {
        const cb = el("input", { type: "checkbox" });
        cb.checked = def.checked || !!x.untagged;
        cb.addEventListener("change", update);
        const label = x.untagged ? `${t("images.untagged")} ${x.name.slice(7, 19)}` : x.name;
        picked.set(cb, { ...x, kind, label });
        return el("tr", {}, el("td", {}, el("label", { class: "wrap-any" }, cb, " ", label)), el("td", { class: "nowrap num" }, x.size == null ? t("cleanup.unknown") : fmt.bytes(x.size)));
      });
      return el("section", { class: "card spaced" }, el("h2", {}, t(`cleanup.${kind}`)), el("p", { class: kind === "volumes" ? "warn-text" : "muted small" }, t(`cleanup.${kind}_help`)),
        el("div", { class: "table-wrap log-pre" }, el("table", { class: "data-table" }, el("tbody", {}, boxes))));
    });
    box.replaceChildren(...(cards.length ? [el("div", { class: "toolbar" }, go, total), ...cards] : [el("section", { class: "card" }, el("p", {}, t("cleanup.none")))]));
    update();
  }
  const start = () => { resultBox.replaceChildren(); load().catch(showError); };
  document.getElementById("refresh").addEventListener("click", start);
  start();
})();
