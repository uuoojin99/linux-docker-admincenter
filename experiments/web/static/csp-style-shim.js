"use strict";
// xterm.js 는 <style> 요소의 textContent 로 스타일을 넣는다. 엄격한 CSP(style-src 'self')는 이것을 막는다.
// CSP 를 느슨하게 하지 않고, 같은 내용을 구성 가능한 스타일시트(CSSOM)로 넣는다.
// CSSOM 은 CSP 대상이 아니며, 이 페이지에서 실행되는 스크립트는 script-src 'self' 로 이미 제한된다.
(function () {
  if (!("adoptedStyleSheets" in document) || typeof CSSStyleSheet !== "function") return;
  const base = Object.getOwnPropertyDescriptor(Node.prototype, "textContent");
  const sheets = new WeakMap();
  Object.defineProperty(HTMLStyleElement.prototype, "textContent", {
    configurable: true,
    get() { const s = sheets.get(this); return s ? s.text : base.get.call(this); },
    set(v) {
      let s = sheets.get(this);
      if (!s) {
        s = { sheet: new CSSStyleSheet(), text: "" };
        sheets.set(this, s);
        document.adoptedStyleSheets = [...document.adoptedStyleSheets, s.sheet];
      }
      s.text = String(v);
      s.sheet.replaceSync(s.text);
    },
  });
  const baseRemove = Element.prototype.remove;
  HTMLStyleElement.prototype.remove = function () {
    const s = sheets.get(this);
    if (s) {
      document.adoptedStyleSheets = document.adoptedStyleSheets.filter((x) => x !== s.sheet);
      sheets.delete(this);
    }
    return baseRemove.call(this);
  };
})();
