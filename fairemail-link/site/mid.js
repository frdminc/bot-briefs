/* Pure parsing helpers for the FairEmail mid: redirector.
   Shared by the browser page and the node test suite. No DOM access here. */
(function (root) {
  "use strict";

  // Decode %XX sequences ourselves (NOT "+" -> space, because "+" is legal in a Message-ID).
  // Invalid UTF-8 / malformed escapes are left as-is.
  function pctDecode(s) {
    return String(s).replace(/(?:%[0-9A-Fa-f]{2})+/g, function (run) {
      try {
        var bytes = [];
        for (var i = 0; i < run.length; i += 3) bytes.push(parseInt(run.substr(i + 1, 2), 16));
        return new TextDecoder("utf-8", { fatal: true }).decode(new Uint8Array(bytes));
      } catch (e) {
        return run;
      }
    });
  }

  // Percent-decode until stable (handles raw, encoded and double-encoded input), max 3 passes.
  function decodeAll(s) {
    var cur = String(s);
    for (var i = 0; i < 3; i++) {
      if (!/%[0-9A-Fa-f]{2}/.test(cur)) break;
      var next = pctDecode(cur);
      if (next === cur) break;
      cur = next;
    }
    return cur;
  }

  // Strip whitespace and any leading "<" / trailing ">" repeatedly.
  function stripAngles(s) {
    var cur = String(s).trim();
    for (var i = 0; i < 5; i++) {
      var next = cur.replace(/^[\s<]+/, "").replace(/[\s>]+$/, "");
      if (next === cur) break;
      cur = next;
    }
    return cur;
  }

  function cleanMid(raw) {
    if (raw == null) return "";
    return stripAngles(decodeAll(stripAngles(String(raw))));
  }

  // RFC 5322 msg-id is printable ASCII, no spaces; "<", ">" are delimiters and "@" is required.
  var MID_RE = /^[\x21-\x7e]+$/;
  function validateMid(clean) {
    if (!clean) return "missing";
    if (clean.length > 998) return "too-long";
    if (!MID_RE.test(clean)) return "bad-chars";
    if (clean.indexOf("<") !== -1 || clean.indexOf(">") !== -1) return "bad-chars";
    var at = clean.indexOf("@");
    if (at <= 0 || at === clean.length - 1 || clean.indexOf("@", at + 1) !== -1) return "no-at";
    return "";
  }

  function midUri(clean) {
    return "mid:" + encodeURIComponent(clean);
  }

  var TH_RE = /^[0-9a-fA-F]{1,64}$/;
  var EMAIL_RE = /^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$/;

  function validAccount(account) {
    return !!account && EMAIL_RE.test(account) && account.length <= 254;
  }

  function validTh(th) {
    return !!th && TH_RE.test(th);
  }

  // Desktop Gmail thread URL (kept as the default gmailUrl for compatibility).
  function gmailUrl(th, account) {
    return gmailUrls(th, account).desktop;
  }

  // Returns { desktop, mobile } Gmail URLs, or { desktop: "", mobile: "" } if th is invalid.
  // An invalid account is ignored (falls back to the no-account URL). Never /mail/u/<email>/.
  function gmailUrls(th, account) {
    if (!validTh(th)) return { desktop: "", mobile: "" };
    var t = String(th).toLowerCase();
    var q = validAccount(account) ? "?authuser=" + encodeURIComponent(account) : "";
    return {
      desktop: "https://mail.google.com/mail/" + q + "#all/" + t,
      mobile: "https://mail.google.com/mail/mu/mp/111/" + q + "#cv/All%20Mail/" + t
    };
  }

  // Pure mobile detection. env = { uaDataMobile: true|false|undefined, ua, maxTouchPoints, innerWidth }.
  // Mobile if userAgentData.mobile === true OR mobile UA OR (touch AND width <= 820).
  // userAgentData.mobile === false is respected unless UA or touch+narrow says mobile.
  var MOBILE_UA_RE = /Android|iPhone|iPad|iPod|Mobile/i;
  function isMobileEnv(env) {
    env = env || {};
    var uaMobile = MOBILE_UA_RE.test(String(env.ua || ""));
    var touchNarrow = Number(env.maxTouchPoints) > 0 && Number(env.innerWidth) <= 820;
    if (uaMobile || touchNarrow) return true;
    if (env.uaDataMobile === true) return true;
    return false;
  }

  function browserEnv(win) {
    var nav = win.navigator || {};
    var uad = nav.userAgentData;
    return {
      uaDataMobile: uad && typeof uad.mobile === "boolean" ? uad.mobile : undefined,
      ua: nav.userAgent || "",
      maxTouchPoints: nav.maxTouchPoints || 0,
      innerWidth: win.innerWidth || 0
    };
  }

  // Parse a query string without turning "+" into a space.
  function parseQuery(search) {
    var out = {};
    var q = String(search || "").replace(/^\?/, "");
    if (!q) return out;
    q.split("&").forEach(function (pair) {
      if (!pair) return;
      var eq = pair.indexOf("=");
      var k = eq === -1 ? pair : pair.slice(0, eq);
      var v = eq === -1 ? "" : pair.slice(eq + 1);
      k = pctDecode(k);
      if (!(k in out)) out[k] = v; // raw, still percent-encoded; cleanMid decodes
    });
    return out;
  }

  // "g" for /g, /g/, /g/<hex>; "m" otherwise.
  // "g" for /g, /g/, /g/<hex>. Also "g" for /?th=<hex> (no mid): Cloudflare Pages
  // 308-redirects /g?th=... to /?th=..., so the root with th and no mid is the /g query form.
  function routeOf(pathname, search) {
    var p = String(pathname || "/");
    if (p === "/g" || p === "/g/" || p.indexOf("/g/") === 0) return "g";
    if (p === "/e" || p === "/e/" || p.indexOf("/e/") === 0) return "e";
    if (p === "/" || p === "" || p === "/index.html") {
      var q = parseQuery(search);
      // /e?th=... is 308-redirected by Cloudflare Pages to /?th=..., so root with th is the picker.
      if (typeof q.th === "string" && q.th !== "") return "e";
    }
    return "m";
  }

  // /e picker: th, account, mid from the query. badPath for /e/<anything>.
  function extractE(pathname, search) {
    var q = parseQuery(search);
    var path = String(pathname || "/");
    var ok = path === "/e" || path === "/e/" || path === "/" || path === "" || path === "/index.html";
    var th = typeof q.th === "string" ? decodeAll(q.th).trim() : "";
    var account = typeof q.account === "string" ? decodeAll(q.account).trim() : "";
    var midRaw = typeof q.mid === "string" && q.mid !== "" ? q.mid : null;
    return { th: th, account: account, midRaw: midRaw, badPath: !ok };
  }

  function dodosendUrl(th, account) {
    if (!validTh(th)) return "";
    var u = "https://dodosend.com/t/" + String(th).toLowerCase();
    if (validAccount(account)) u += "?account=" + encodeURIComponent(account);
    return u;
  }

  // The 4 picker buttons, in exact order. href "" means disabled.
  // Returns { buttons: [{id,label,href,note}], thOk, midOk, midClean }.
  function pickerButtons(th, account, midRaw) {
    var thOk = validTh(th);
    var midClean = midRaw == null ? "" : cleanMid(midRaw);
    var midOk = midRaw != null && validateMid(midClean) === "";
    var g = gmailUrls(th, account);
    var feNote = "";
    if (!midOk) feNote = midRaw == null ? "FairEmail link unavailable \u2014 no Message-ID in URL"
      : "FairEmail link unavailable \u2014 invalid Message-ID in URL";
    var buttons = [
      { id: "dodosend", label: "Dodosend", href: thOk ? dodosendUrl(th, account) : "", note: thOk ? "" : "No Gmail thread id in URL" },
      { id: "desktop", label: "Desktop Gmail", href: thOk ? g.desktop : "", note: thOk ? "" : "No Gmail thread id in URL" },
      { id: "fairemail", label: "FairEmail", href: midOk ? midUri(midClean) : "", note: feNote },
      { id: "mobile", label: "Mobile Gmail", href: thOk ? g.mobile : "", note: thOk ? "" : "No Gmail thread id in URL" }
    ];
    return { buttons: buttons, thOk: thOk, midOk: midOk, midClean: midOk ? midClean : "" };
  }

  // /g route: hex from /g/<hex> path, else from ?th=. Returns { th, account, badPath }.
  function extractG(pathname, search) {
    var q = parseQuery(search);
    var path = String(pathname || "/");
    var account = typeof q.account === "string" ? decodeAll(q.account).trim() : "";
    var th = "", badPath = false;
    var m = path.match(/^\/g\/([^\/]+)\/?$/);
    if (m) th = decodeAll(m[1]).trim();
    else if (path === "/g" || path === "/g/" || path === "/" || path === "" || path === "/index.html") th = typeof q.th === "string" ? decodeAll(q.th).trim() : "";
    else badPath = true;
    return { th: th, account: account, badPath: badPath };
  }

  // Returns { midRaw, th, account, source } from pathname + search.
  function extract(pathname, search) {
    var q = parseQuery(search);
    var path = String(pathname || "/");
    var midRaw = null, source = "";
    var m = path.match(/^\/m\/(.+?)\/?$/);
    if (m) { midRaw = m[1]; source = "path"; }
    else if (typeof q.mid === "string" && q.mid !== "") { midRaw = q.mid; source = "query"; }
    var th = typeof q.th === "string" ? decodeAll(q.th).trim() : "";
    var account = typeof q.account === "string" ? decodeAll(q.account).trim() : "";
    return { midRaw: midRaw, source: source, th: th, account: account };
  }

  var api = { pctDecode: pctDecode, decodeAll: decodeAll, stripAngles: stripAngles, cleanMid: cleanMid,
    validateMid: validateMid, midUri: midUri, gmailUrl: gmailUrl, gmailUrls: gmailUrls, validTh: validTh, validAccount: validAccount,
    isMobileEnv: isMobileEnv, browserEnv: browserEnv, routeOf: routeOf, extractG: extractG, extractE: extractE,
    dodosendUrl: dodosendUrl, pickerButtons: pickerButtons,
    parseQuery: parseQuery, extract: extract };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  root.FELink = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
