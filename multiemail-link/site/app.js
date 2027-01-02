(function () {
  "use strict";
  var F = window.FELink;
  var $ = function (id) { return document.getElementById(id); };
  var mobile = F.isMobileEnv(F.browserEnv(window));

  // Point primary/alt Gmail links at the detected platform; both stay reachable.
  function wireGmail(primary, alt, altWrap, urls) {
    var first = mobile ? urls.mobile : urls.desktop;
    var second = mobile ? urls.desktop : urls.mobile;
    primary.href = first;
    primary.textContent = mobile ? "Open in Mobile Gmail" : "Open in Desktop Gmail";
    if (alt) {
      alt.href = second;
      alt.textContent = mobile ? "Open in Desktop Gmail instead" : "Open in Mobile Gmail instead";
      if (altWrap) altWrap.hidden = false;
    }
    return first;
  }

  // ---------- /e/ (and /?th=) : 4-button picker, never auto-redirects ----------
  if (F.routeOf(location.pathname, location.search) === "e") {
    var e = F.extractE(location.pathname, location.search);
    var pk = F.pickerButtons(e.th, e.account, e.midRaw);
    document.title = "Open email: choose app (Dodosend, Gmail, FairEmail)";
    if (e.badPath || (!pk.thOk && !pk.midOk)) {
      $("bad").hidden = false;
      $("bad-reason").textContent = e.badPath ? "Unknown path."
        : (e.th ? "The Gmail thread id must be hexadecimal (0-9, a-f)." : "No Gmail thread id was given.");
      $("bad-hint").textContent = "Use /e/?th=<gmail-thread-hex>&account=<email>&mid=<url-encoded-message-id>.";
      document.title = "Invalid email link";
      return;
    }
    $("picker").hidden = false;
    if (pk.thOk) { $("p-th").textContent = e.th.toLowerCase(); }
    else { $("p-th").textContent = "<" + pk.midClean + ">"; }
    if (F.validAccount(e.account)) { $("p-account").textContent = e.account; $("p-account-row").hidden = false; }
    pk.buttons.forEach(function (b) {
      var el = $("pk-" + b.id);
      if (b.href) {
        el.href = b.href;
      } else {
        el.removeAttribute("href");
        el.setAttribute("aria-disabled", "true");
        el.className = "btn disabled";
        el.addEventListener("click", function (ev) { ev.preventDefault(); });
        if (b.note) { var n = $("pk-" + b.id + "-note"); n.textContent = b.note; n.hidden = false; }
      }
    });
    return; // no auto-redirect, no stored default
  }

  // ---------- /g/ : smart Gmail redirect ----------
  if (F.routeOf(location.pathname, location.search) === "g") {
    var g = F.extractG(location.pathname, location.search);
    var urls = F.gmailUrls(g.th, g.account);
    document.title = "Open in Gmail";
    if (g.badPath || !urls.desktop) {
      $("bad").hidden = false;
      $("bad-reason").textContent = g.badPath ? "Unknown path."
        : (g.th ? "The Gmail thread id must be hexadecimal (0-9, a-f)." : "No Gmail thread id was given.");
      $("bad-hint").textContent = "Use /g/<gmail-thread-hex>?account=<email> or /g/?th=<gmail-thread-hex>&account=<email>.";
      document.title = "Invalid Gmail link";
      return;
    }
    $("gmail").hidden = false;
    $("g-th").textContent = g.th.toLowerCase();
    if (F.validAccount(g.account)) { $("g-account").textContent = g.account; $("g-account-row").hidden = false; }
    $("gm-mobile").href = urls.mobile;
    $("gm-desktop").href = urls.desktop;
    var target;
    if (mobile) {
      $("gm-mobile").className = "btn primary"; $("gm-desktop").className = "btn secondary";
      target = urls.mobile;
    } else {
      $("gm-desktop").className = "btn primary"; $("gm-mobile").className = "btn secondary";
      target = urls.desktop;
    }
    $("g-detected").textContent = mobile ? "Detected: mobile. If nothing happened, tap a button."
      : "Detected: desktop. If nothing happened, tap a button.";
    try { window.location.replace(target); } catch (e) {}
    return;
  }

  // ---------- /m/ : FairEmail ----------
  var info = F.extract(location.pathname, location.search);
  var gurls = F.gmailUrls(info.th, info.account);
  var gmail = gurls.desktop;

  if (info.midRaw === null) {
    var p = location.pathname.replace(/\/+$/, "");
    if (p === "" || p === "/m" || p === "/index.html") {
      $("usage").hidden = false;
      return;
    }
    $("bad").hidden = false;
    $("bad-reason").textContent = "Unknown path.";
    document.title = "FairEmail link";
    return;
  }

  var clean = F.cleanMid(info.midRaw);
  var err = F.validateMid(clean);
  if (err) {
    $("bad").hidden = false;
    var reasons = { missing: "No Message-ID was given.", "too-long": "The Message-ID is too long.",
      "bad-chars": "The Message-ID contains characters that are not allowed.", "no-at": "The Message-ID has no single @." };
    $("bad-reason").textContent = reasons[err] || "Invalid Message-ID.";
    document.title = "Invalid FairEmail link";
    if (gmail) wireGmail($("bad-gmail"), null, null, gurls), $("bad-gmail-wrap").hidden = false;
    return;
  }

  var uri = F.midUri(clean);
  $("open").hidden = false;
  $("mid-text").textContent = "<" + clean + ">";
  $("open-btn").href = uri;
  if (gmail) { wireGmail($("gmail-btn"), $("gmail-alt"), $("gmail-alt-wrap"), gurls); $("gmail-wrap").hidden = false; }

  var copyBtn = $("copy-btn");
  copyBtn.addEventListener("click", function () {
    var text = clean;
    var done = function () { copyBtn.textContent = "Copied"; setTimeout(function () { copyBtn.textContent = "Copy"; }, 1500); };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done, function () {});
    } else {
      var ta = document.createElement("textarea");
      ta.value = text; document.body.appendChild(ta); ta.select();
      try { document.execCommand("copy"); done(); } catch (e) {}
      document.body.removeChild(ta);
    }
  });

  // Best-effort automatic hand-off; Chrome on Android may block this without a user gesture,
  // which is why the big button is always shown.
  try { window.location.replace(uri); } catch (e) {}
})();
