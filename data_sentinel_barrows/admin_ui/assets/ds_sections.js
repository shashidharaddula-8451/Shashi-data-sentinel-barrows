/* Section UX: collapsible cards.
   Pure display behaviour. No component ids, callbacks or data are touched:
   collapsing only hides a card body with CSS, so callbacks still update it. */
(function () {
  var KEY = "ds-collapsed:";
  function root() { return document.getElementById("app-page-content"); }
  function headOf(card) {
    return card.querySelector(":scope > .card-header") || card.querySelector(":scope > .apd-domain-head");
  }
  function titleOf(card) {
    var nm = card.querySelector(":scope > .apd-domain-head .apd-domain-name");
    if (nm) return (nm.textContent || "").trim();
    var h = card.querySelector(":scope > .card-header");
    if (!h) return "";
    var t = h.querySelector("h1,h2,h3,h4,h5,h6") || h;
    return (t.textContent || "").trim().replace(/\s+/g, " ").slice(0, 48);
  }
  function store(card, collapsed) {
    try {
      var k = KEY + location.pathname + ":" + titleOf(card);
      collapsed ? sessionStorage.setItem(k, "1") : sessionStorage.removeItem(k);
    } catch (e) {}
  }
  function stored(card) {
    try { return sessionStorage.getItem(KEY + location.pathname + ":" + titleOf(card)) === "1"; }
    catch (e) { return false; }
  }
  function refreshLayout() { setTimeout(function () { window.dispatchEvent(new Event("resize")); }, 60); }

  function setCollapsed(card, on) {
    card.classList.toggle("ds-collapsed", on);
    card.classList.remove("ds-opening");
    if (!on) { void card.offsetWidth; card.classList.add("ds-opening"); refreshLayout(); }
    store(card, on);
    var h = headOf(card);
    if (h) h.setAttribute("aria-expanded", on ? "false" : "true");
  }

  function enhance() {
    var r = root(); if (!r) return;
    var cards = r.querySelectorAll(".card, .apd-domain-card");
    var list = [];
    cards.forEach(function (card) {
      if (card.closest(".modal") || card.closest(".ds-no-collapse")) return;
      var h = headOf(card);
      if (!h || !titleOf(card)) return;
      list.push(card);
      if (!h.dataset.dsInit) {
        h.dataset.dsInit = "1"; h.classList.add("ds-collapsible");
        h.setAttribute("role", "button"); h.setAttribute("tabindex", "0"); h.setAttribute("aria-expanded", "true");
        var st = null; try { st = sessionStorage.getItem(KEY + location.pathname + ":" + titleOf(card)); } catch (e) {}
        var startCollapsed = st === null ? card.classList.contains("ds-start-collapsed") : st === "1";
        if (startCollapsed) card.classList.add("ds-collapsed"), h.setAttribute("aria-expanded", "false");
      }
      if (!card.id) card.dataset.dsSec = titleOf(card);
    });
  }

  document.addEventListener("click", function (e) {
    var h = e.target.closest && e.target.closest(".ds-collapsible");
    if (!h) return;
    if (e.target.closest("button,a,input,select,textarea,.Select,.dash-dropdown,label")) return;
    var card = h.parentElement; setCollapsed(card, !card.classList.contains("ds-collapsed"));
  });
  document.addEventListener("click", function (e) {
    if (e.target.closest && e.target.closest(".nav-tabs .nav-link")) { refreshLayout(); setTimeout(refreshLayout, 300); }
  });
  document.addEventListener("keydown", function (e) {
    if ((e.key === "Enter" || e.key === " ") && e.target.classList && e.target.classList.contains("ds-collapsible")) {
      e.preventDefault(); e.target.click();
    }
  });

  var t = null;
  new MutationObserver(function () { clearTimeout(t); t = setTimeout(enhance, 120); })
    .observe(document.documentElement, { childList: true, subtree: true });
  document.addEventListener("DOMContentLoaded", enhance);
})();
