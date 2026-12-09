/* Replaces emoji in rendered text with clean typographic marks. Status circles become
   small coloured dots; other pictographs are dropped. Display only: no app data or
   logic strings change. */
(function () {
  var PICT = /[\p{Extended_Pictographic}️‍]/gu;
  var KEEP = /[▶◀▪▫↩↔-↙]/;     // keep play/arrow glyphs
  var DOT = { "🔴": "crit", "🟠": "warn", "🟡": "warn",
              "🟢": "pass", "🔵": "info", "⚪": "muted", "⚫": "dark" };
  var MARK = { "✅": ["ok", "✓"], "❌": ["bad", "✕"] };
  var SKIP = { SCRIPT: 1, STYLE: 1, TEXTAREA: 1, INPUT: 1, NOSCRIPT: 1 };
  var TEST = /[\p{Extended_Pictographic}️]/u;

  function mk(cls, txt) {
    var s = document.createElement("span");
    s.className = txt ? "ds-mark ds-mark-" + cls : "ds-dot ds-dot-" + cls;
    if (txt) s.textContent = txt;
    return s;
  }

  function fix(node) {
    var t = node.nodeValue;
    if (!t || !TEST.test(t)) return;
    var inSvg = node.parentNode && node.parentNode.namespaceURI === "http://www.w3.org/2000/svg";
    var out = [], buf = "", chars = Array.from(t);
    chars.forEach(function (ch) {
      if (DOT[ch]) { out.push(buf); buf = ""; out.push(inSvg ? "●" : mk(DOT[ch])); }
      else if (MARK[ch]) { out.push(buf); buf = ""; out.push(inSvg ? MARK[ch][1] : mk(MARK[ch][0], MARK[ch][1])); }
      else if (KEEP.test(ch)) buf += ch;
      else if (/[\p{Extended_Pictographic}️‍]/u.test(ch)) { /* drop */ }
      else buf += ch;
    });
    out.push(buf);
    if (out.length === 1) { node.nodeValue = out[0].replace(/^\s+/, ""); return; }
    var p = node.parentNode; if (!p) return;
    out.forEach(function (o) {
      if (typeof o === "string") { if (o) p.insertBefore(document.createTextNode(o), node); }
      else p.insertBefore(o, node);
    });
    p.removeChild(node);
  }

  function walk(root) {
    if (!root) return;
    if (root.nodeType === 3) { fix(root); return; }
    if (root.nodeType !== 1 || SKIP[root.tagName]) return;
    var w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null), n, list = [];
    while ((n = w.nextNode())) {
      var pt = n.parentNode && n.parentNode.tagName;
      if (!SKIP[pt]) list.push(n);
    }
    list.forEach(fix);
  }

  var queued = [], raf = null;
  function flush() { raf = null; var q = queued; queued = []; q.forEach(walk); }
  new MutationObserver(function (muts) {
    muts.forEach(function (m) {
      if (m.type === "characterData") queued.push(m.target);
      else m.addedNodes.forEach(function (a) { queued.push(a); });
    });
    if (!raf) raf = requestAnimationFrame(flush);
  }).observe(document.documentElement, { childList: true, subtree: true, characterData: true });
  document.addEventListener("DOMContentLoaded", function () { walk(document.body); });
})();
