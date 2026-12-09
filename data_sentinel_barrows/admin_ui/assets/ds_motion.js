/* Motion polish: count-up numbers and scroll-reveal. Display only. */
(function () {
  var reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (reduce) return;

  /* ── count-up for headline numbers ───────────────────────────────────── */
  var COUNT_SEL = ".apd-stat-value, .ds-count, .ds-kpi-value";
  function parts(t) {
    var m = /^([^\d\-]*)(-?\d[\d,]*\.?\d*)(.*)$/.exec(t.trim());
    return m ? { pre: m[1], num: m[2], post: m[3] } : null;
  }
  function countUp(el) {
    var t = el.textContent; if (el.dataset.dsCounted === t) return;
    var p = parts(t); el.dataset.dsCounted = t; if (!p) return;
    var raw = p.num.replace(/,/g, ""), dec = (raw.split(".")[1] || "").length, end = parseFloat(raw);
    if (!isFinite(end) || Math.abs(end) < 2) return;
    var t0 = null, dur = 700;
    function fmt(v) {
      var s = v.toFixed(dec);
      return p.num.indexOf(",") > -1 ? Number(s).toLocaleString("en-US", { minimumFractionDigits: dec, maximumFractionDigits: dec }) : s;
    }
    function step(ts) {
      if (t0 === null) t0 = ts;
      var k = Math.min(1, (ts - t0) / dur), e = 1 - Math.pow(1 - k, 3);
      el.textContent = p.pre + fmt(end * e) + p.post;
      if (k < 1) requestAnimationFrame(step); else el.textContent = t;
    }
    requestAnimationFrame(step);
  }

  /* ── scroll reveal for cards that start below the fold ───────────────── */
  var io = ("IntersectionObserver" in window) ? new IntersectionObserver(function (es) {
    es.forEach(function (e) {
      if (e.isIntersecting) { e.target.classList.add("ds-in"); io.unobserve(e.target); }
    });
  }, { rootMargin: "0px 0px -8% 0px", threshold: 0.05 }) : null;

  function scan() {
    document.querySelectorAll(COUNT_SEL).forEach(countUp);
    if (!io) return;
    document.querySelectorAll("#app-page-content .card, #app-page-content .ob-section, #app-page-content .ds-stat-tile").forEach(function (c) {
      if (c.dataset.dsSeen) return; c.dataset.dsSeen = "1";
      var r = c.getBoundingClientRect();
      if (r.top > window.innerHeight * 0.92) {
        c.classList.add("ds-reveal"); io.observe(c);
        setTimeout(function () { c.classList.add("ds-in"); }, 2500);   // never leave content hidden
      }
    });
  }
  var t = null;
  new MutationObserver(function () { clearTimeout(t); t = setTimeout(scan, 160); })
    .observe(document.documentElement, { childList: true, subtree: true, characterData: true });
  document.addEventListener("DOMContentLoaded", scan);
})();
