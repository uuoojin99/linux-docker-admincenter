"use strict";
// 관리자 계정: 목록, 추가, 비밀번호 초기화, 삭제, 2단계 인증 등록·끄기
(() => {
  const { t, el, getJSON, send, showError, form, confirmTyped, toast } = window.DAC;
  const $ = (s) => document.querySelector(s);
  const when = (s) => (s ? new Date(s).toLocaleString() : "-");
  let S = null;

  const pwField = (name, label, auto = "new-password") =>
    ({ name, label, type: "password", required: true, attrs: { autocomplete: auto } });
  const myPw = () => pwField("my_password", t("admins.my_pw"), "current-password");
  const newPwFields = () => [
    { ...pwField("password", t("admins.new_pw")), help: t("admins.pw_help", { n: S.min_password }) },
    pwField("password2", t("admins.new_pw2"))];
  const checkNew = (v) => (v.password.length < S.min_password ? t("auth.password_too_short")
    : v.password !== v.password2 ? t("admins.pw_mismatch") : null);

  const intro = (...lines) => el("div", {}, ...lines.filter(Boolean).map((x) => el("p", { class: "warn-text" }, x)));

  async function add() {
    const v = await form({ title: t("admins.add"), submit: t("admins.add"),
      fields: [{ name: "username", label: t("admins.col.name"), required: true, help: t("auth.invalid_username"),
                 attrs: { autocomplete: "off", spellcheck: "false", autocapitalize: "off" } },
               ...newPwFields(), myPw()], validate: checkNew });
    if (!v) return;
    await send("/api/admins", "POST", { username: v.username, password: v.password, my_password: v.my_password });
    toast(t("admins.added", { name: v.username }));
    await load();
  }

  async function reset(a) {
    const v = await form({ title: t("admins.reset_title", { name: a.name }), submit: t("admins.reset"), danger: true,
      intro: t("admins.reset_body", { name: a.name }), fields: [...newPwFields(), myPw()], validate: checkNew });
    if (!v) return;
    const r = await send(`/api/admins/${encodeURIComponent(a.name)}/password`, "POST", { password: v.password, my_password: v.my_password });
    toast(t("admins.reset_done", { name: a.name, n: r.sessions }));
    await load();
  }

  async function totpOff(a) {
    const v = await confirmTyped({ title: t("admins.totp_off_title", { name: a.name }), submit: t("admins.totp_off"),
      expect: a.name, message: intro(t("admins.totp_off_body", { name: a.name })), extra: [myPw()] });
    if (!v) return;
    await send(`/api/admins/${encodeURIComponent(a.name)}/totp-off`, "POST", { confirm: v.confirm, my_password: v.my_password });
    toast(t("admins.totp_off_done", { name: a.name }));
    await load();
  }

  async function myTotpOff(a) {
    const v = await form({ title: t("admins.totp_off_title", { name: a.name }), submit: t("admins.totp_off"), danger: true,
      intro: intro(t("admins.my_totp_off_body")),
      fields: [myPw(), { name: "code", label: t("auth.otp"), required: true, attrs: { autocomplete: "one-time-code", maxlength: "9" } }] });
    if (!v) return;
    await send("/api/account/totp/disable", "POST", { my_password: v.my_password, code: v.code });
    toast(t("admins.totp_off_done", { name: a.name }));
    await load();
  }

  async function enroll() {
    const v = await form({ title: t("admins.totp_enroll_title"), submit: t("common.next"), intro: t("admins.totp_enroll_body"), fields: [myPw()] });
    if (!v) return;
    const r = await send("/api/account/totp/begin", "POST", { my_password: v.my_password });
    let note = null;
    for (;;) {
      const c = await form({ title: t("admins.totp_enroll_title"), submit: t("auth.otp_submit"),
        intro: el("div", {}, note ? el("p", { class: "error", role: "alert" }, note) : null, el("p", {}, t("admins.totp_enroll_key")),
          el("p", {}, t("admins.col.name"), ": ", el("b", {}, r.account)),
          el("pre", { class: "secret-text" }, r.secret.replace(/(.{4})/g, "$1 ").trim())),
        fields: [{ name: "code", label: t("auth.otp"), required: true, attrs: { inputmode: "numeric", autocomplete: "one-time-code", maxlength: "7" } }] });
      if (!c) return;
      try {
        const done = await send("/api/account/totp/confirm", "POST", { code: c.code });
        await load();
        await form({ title: t("admins.recovery_title"), submit: t("admins.recovery_saved"), noCancel: true, fields: [],
          intro: el("div", {}, el("p", {}, t("admins.recovery_body")), el("pre", { class: "secret-text" }, done.codes.join("\n"))) });
        return;
      } catch (err) {
        if (err.code !== "totp.bad_code") throw err;
        note = err.message;
      }
    }
  }

  async function remove(a) {
    const v = await confirmTyped({ title: t("admins.delete_title", { name: a.name }), submit: t("common.delete"),
      expect: a.name, message: intro(t("admins.delete_body", { name: a.name })), extra: [myPw()] });
    if (!v) return;
    await send(`/api/admins/${encodeURIComponent(a.name)}`, "DELETE", { confirm: v.confirm, my_password: v.my_password });
    toast(t("admins.deleted", { name: a.name }));
    await load();
  }

  async function myPassword() {
    const v = await form({ title: t("admins.my_password"), submit: t("common.save"),
      intro: t("admins.my_password_body"),
      fields: [pwField("current", t("admins.current_pw"), "current-password"), ...newPwFields()], validate: checkNew });
    if (!v) return;
    const r = await send("/api/account/password", "POST", { current: v.current, password: v.password });
    toast(t("admins.my_password_done", { n: r.sessions }));
    await load();
  }

  function button(label, fn, danger = false) {
    const b = el("button", { type: "button", class: `btn small-btn${danger ? " danger" : ""}` }, label);
    b.addEventListener("click", () => fn().catch(showError));
    return b;
  }

  function totpCell(a) {
    if (!a.totp.enabled) return el("span", { class: "chip muted-chip" }, t("admins.totp_none"));
    return el("div", {}, el("span", { class: "chip good" }, t("admins.totp_on")),
      el("div", { class: "muted small" }, t("admins.recovery_left", { n: a.totp.recovery_left })));
  }

  function actions(a) {
    if (a.me) {
      return el("div", { class: "actions-cell" },
        a.totp.enabled ? button(t("admins.totp_off"), () => myTotpOff(a), true)
          : button(t("admins.totp_enroll"), enroll));
    }
    return el("div", { class: "actions-cell" },
      button(t("admins.reset"), () => reset(a)),
      a.totp.enabled ? button(t("admins.totp_off"), () => totpOff(a), true) : null,
      S.admins.length > 1 ? button(t("common.delete"), () => remove(a), true) : null);
  }

  async function load() {
    S = await getJSON("/api/admins");
    $("#rows").replaceChildren(...S.admins.map((a) => el("tr", {},
      el("td", {}, el("b", {}, a.name), a.me ? el("span", { class: "chip good small" }, t("admins.me")) : null),
      el("td", {}, totpCell(a)),
      el("td", { class: "small" }, when(a.last_login)),
      el("td", {}, a.sessions ? el("a", { href: "/sessions" }, String(a.sessions)) : "0"),
      el("td", { class: "small" }, when(a.created)),
      el("td", { class: "small" }, when(a.updated)),
      el("td", {}, actions(a)))));
  }

  $("#refresh").addEventListener("click", () => load().catch(showError));
  $("#add").addEventListener("click", () => add().catch(showError));
  $("#my-password").addEventListener("click", () => myPassword().catch(showError));
  load().catch(showError);
})();
