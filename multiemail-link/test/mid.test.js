const F = require("../site/mid.js");
let pass = 0, fail = 0;
function eq(name, got, want) {
  const ok = JSON.stringify(got) === JSON.stringify(want);
  if (ok) pass++; else { fail++; console.log("FAIL", name, "got", JSON.stringify(got), "want", JSON.stringify(want)); }
}
function run(path, search) {
  const info = F.extract(path, search);
  if (info.midRaw === null) return { landing: true, gmail: F.gmailUrl(info.th, info.account) };
  const clean = F.cleanMid(info.midRaw);
  const err = F.validateMid(clean);
  return { clean, err, uri: err ? "" : F.midUri(clean), gmail: F.gmailUrl(info.th, info.account) };
}
const MID = "test@example.com";
const URI = "mid:test%40example.com";

// URL shapes
eq("path raw @", run("/m/test@example.com", "").uri, URI);
eq("path encoded @", run("/m/test%40example.com", "").uri, URI);
eq("path angle encoded", run("/m/%3Ctest%40example.com%3E", "?th=193a1b2c3d4e5f60&account=user@example.com"),
  { clean: MID, err: "", uri: URI, gmail: "https://mail.google.com/mail/?authuser=user%40example.com#all/193a1b2c3d4e5f60" });
eq("path angle raw", run("/m/<test@example.com>", "").clean, MID);
eq("path double-encoded", run("/m/test%2540example.com", "").uri, URI);
eq("path double-encoded angles", run("/m/%253Ctest%2540example.com%253E", "").clean, MID);
eq("path trailing slash", run("/m/test%40example.com/", "").clean, MID);
eq("query root", run("/", "?mid=test%40example.com"), { clean: MID, err: "", uri: URI, gmail: "" });
eq("query /m", run("/m", "?mid=%3Ctest%40example.com%3E").uri, URI);
eq("query /m/", run("/m/", "?mid=test@example.com").uri, URI);
eq("query raw angles + spaces", run("/", "?mid=%20%3C%20test%40example.com%20%3E%20").clean, MID);
eq("landing /", run("/", "").landing, true);
eq("landing /m", run("/m", "").landing, true);

// special chars: #, ?, &, spaces, %, +
eq("plus preserved in query", run("/", "?mid=a+b%40example.com").clean, "a+b@example.com");
eq("plus encoded", run("/m/a%2Bb%40example.com", "").uri, "mid:a%2Bb%40example.com");
eq("hash encoded", run("/m/a%23b%40example.com", "").clean, "a#b@example.com");
eq("amp encoded in query", run("/", "?mid=a%26b%40example.com&th=193a1b2c3d4e5f60").clean, "a&b@example.com");
eq("question mark", run("/m/a%3Fb%40x.com", "").uri, "mid:a%3Fb%40x.com");
eq("space encoded", run("/m/a%20b%40x.com", "").err, "bad-chars");
eq("literal percent in id (single-encoded %25)", run("/m/a%2525b%40x.com", "").clean, "a%b@x.com");
eq("slash in id", run("/m/a%2Fb%40x.com", "").clean, "a/b@x.com");
eq("utf8", run("/m/%C3%A9%40x.com", "").clean, "é@x.com");
eq("malformed escape left alone", F.cleanMid("a%zz@x.com"), "a%zz@x.com");
eq("bad utf8 left alone", F.cleanMid("a%ff@x.com"), "a%ff@x.com");

// validation / XSS
for (const bad of ["javascript:alert(1)", "%22%3E%3Cscript%3Ealert(1)%3C%2Fscript%3E", "a%20b@x.com", "%0a@x.com", "noatsign", "@x.com", "a@", "a@b@c", "%3C%3E"]) {
  const r = run("/m/" + bad, "");
  eq("reject " + bad, [r.err !== "", r.uri || ""], [true, ""]);
}
eq("xss via query rejected", run("/", "?mid=%3Cimg%20src%3Dx%20onerror%3Dalert(1)%3E").err !== "", true);
// a mid containing quotes/@ is allowed only if no spaces/angles; quotes get encoded in the URI
eq("quote encoded in uri", run("/m/%22onload%3D%22x%40x.com", "").uri, "mid:%22onload%3D%22x%40x.com");
eq("mid uri never starts with javascript", run("/m/javascript%3Aalert(1)%40x.com", "").uri.startsWith("mid:"), true);

// th / account validation
eq("th ok no account", F.gmailUrl("193A1B2C3D4E5F60", ""), "https://mail.google.com/mail/#all/193a1b2c3d4e5f60");
eq("th non-hex rejected", F.gmailUrl("193a1b2c3d4e5f6g", "user@example.com"), "");
eq("th injection rejected", F.gmailUrl("\"><script>", ""), "");
eq("short hex accepted per ^[0-9a-fA-F]+$", F.gmailUrl("abc", ""), "https://mail.google.com/mail/#all/abc");
eq("account injection ignored", F.gmailUrl("193a1b2c3d4e5f60", "\"><script>@x.com"), "https://mail.google.com/mail/#all/193a1b2c3d4e5f60");
eq("account with slash ignored", F.gmailUrl("193a1b2c3d4e5f60", "a/b@x.com"), "https://mail.google.com/mail/#all/193a1b2c3d4e5f60");
eq("account encoded in query", run("/", "?mid=t%40x.com&th=193a1b2c3d4e5f60&account=user%2Btag%40example.com").gmail,
  "https://mail.google.com/mail/?authuser=user%2Btag%40example.com#all/193a1b2c3d4e5f60");
eq("no /mail/u/<email>/ ever", /\/mail\/u\/[^0-9]/.test(F.gmailUrl("193a1b2c3d4e5f60", "user@example.com")), false);


// ---------- /g/ smart Gmail routes ----------
const TH = "193a1b2c3d4e5f60";
const D_ACC = "https://mail.google.com/mail/?authuser=user%40example.com#all/" + TH;
const M_ACC = "https://mail.google.com/mail/mu/mp/111/?authuser=user%40example.com#cv/All%20Mail/" + TH;
const D_NO = "https://mail.google.com/mail/#all/" + TH;
const M_NO = "https://mail.google.com/mail/mu/mp/111/#cv/All%20Mail/" + TH;

eq("route /g", F.routeOf("/g"), "g");
eq("route /g/", F.routeOf("/g/"), "g");
eq("route /g/hex", F.routeOf("/g/" + TH), "g");
eq("route /m/x", F.routeOf("/m/x"), "m");
eq("route /", F.routeOf("/"), "m");
eq("route /gmail not g", F.routeOf("/gmail"), "m");
eq("route /?th= (after /e?th= or /g?th= 308) -> picker", F.routeOf("/", "?th=193a1b2c3d4e5f60&account=user@example.com"), "e");
eq("route /?mid=&th= -> picker", F.routeOf("/", "?mid=t%40x.com&th=193a1b2c3d4e5f60"), "e");
eq("route / no query", F.routeOf("/", ""), "m");
eq("/?th=&account= extracts th", F.extractG("/", "?th=193a1b2c3d4e5f60&account=user@example.com").th, "193a1b2c3d4e5f60");

function g(path, search) { const e = F.extractG(path, search); return { th: e.th, account: e.account, badPath: e.badPath, urls: F.gmailUrls(e.th, e.account) }; }
eq("/g/<hex>?account", g("/g/" + TH, "?account=user@example.com"), { th: TH, account: "user@example.com", badPath: false, urls: { desktop: D_ACC, mobile: M_ACC } });
eq("/g/<hex> no account", g("/g/" + TH, "").urls, { desktop: D_NO, mobile: M_NO });
eq("/g/<HEX> upper -> lower", g("/g/193A1B2C3D4E5F60", "").urls.desktop, D_NO);
eq("/g/<hex>/ trailing slash", g("/g/" + TH + "/", "").th, TH);
eq("/g/?th=&account=", g("/g/", "?th=" + TH + "&account=user@example.com").urls, { desktop: D_ACC, mobile: M_ACC });
eq("/g?th= (after 308 keeps query)", g("/g", "?th=" + TH + "&account=user%40example.com").urls, { desktop: D_ACC, mobile: M_ACC });
eq("/g/ missing th", g("/g/", "").urls, { desktop: "", mobile: "" });
eq("/g/ non-hex rejected", g("/g/193a1b2c3d4e5f6g", "").urls.desktop, "");
eq("/g/?th= non-hex rejected", g("/g/", "?th=xyz").urls.desktop, "");
eq("/g/ XSS rejected", g("/g/%22%3E%3Cscript%3Ealert(1)%3C%2Fscript%3E", "").urls.desktop, "");
eq("/g/?th= XSS rejected", g("/g/", "?th=%3Cimg%20src%3Dx%20onerror%3Dalert(1)%3E").urls.desktop, "");
eq("/g/ javascript: rejected", g("/g/javascript:alert(1)", "").urls.desktop, "");
eq("/g/ extra segment bad path", g("/g/abc/def", "").badPath, true);
eq("/g/ too long hex rejected", F.gmailUrls("a".repeat(65), "").desktop, "");
eq("account XSS ignored", g("/g/" + TH, "?account=%22%3E%3Cscript%3E@x.com").urls, { desktop: D_NO, mobile: M_NO });
eq("account javascript ignored", g("/g/" + TH, "?account=javascript:alert(1)").urls.mobile, M_NO);
eq("account plus encoded", g("/g/" + TH, "?account=user%2Btag%40example.com").urls.mobile,
  "https://mail.google.com/mail/mu/mp/111/?authuser=user%2Btag%40example.com#cv/All%20Mail/" + TH);
eq("no /mail/u/<email>/ in mobile or desktop", [M_ACC, D_ACC, F.gmailUrls(TH, "user@example.com").mobile].some(u => /\/mail\/u\//.test(u)), false);

// mobile detection
const desktopUA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36";
const androidUA = "Mozilla/5.0 (Linux; Android 15; Pixel 9) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Mobile Safari/537.36";
const iphoneUA = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1";
const ipadUA = "Mozilla/5.0 (iPad; CPU OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1";
eq("desktop chrome uaData false", F.isMobileEnv({ uaDataMobile: false, ua: desktopUA, maxTouchPoints: 0, innerWidth: 1920 }), false);
eq("desktop touchscreen wide, uaData false", F.isMobileEnv({ uaDataMobile: false, ua: desktopUA, maxTouchPoints: 10, innerWidth: 1600 }), false);
eq("android uaData true", F.isMobileEnv({ uaDataMobile: true, ua: androidUA, maxTouchPoints: 5, innerWidth: 412 }), true);
eq("android UA only", F.isMobileEnv({ ua: androidUA, maxTouchPoints: 5, innerWidth: 412 }), true);
eq("iphone UA", F.isMobileEnv({ ua: iphoneUA, maxTouchPoints: 5, innerWidth: 390 }), true);
eq("ipad UA", F.isMobileEnv({ ua: ipadUA, maxTouchPoints: 5, innerWidth: 820 }), true);
eq("uaData true alone", F.isMobileEnv({ uaDataMobile: true, ua: desktopUA, maxTouchPoints: 0, innerWidth: 1920 }), true);
eq("uaData false but mobile UA -> mobile", F.isMobileEnv({ uaDataMobile: false, ua: androidUA, maxTouchPoints: 0, innerWidth: 1920 }), true);
eq("uaData false but touch+narrow -> mobile", F.isMobileEnv({ uaDataMobile: false, ua: desktopUA, maxTouchPoints: 5, innerWidth: 800 }), true);
eq("touch at 820 boundary -> mobile", F.isMobileEnv({ ua: desktopUA, maxTouchPoints: 1, innerWidth: 820 }), true);
eq("touch at 821 -> desktop", F.isMobileEnv({ ua: desktopUA, maxTouchPoints: 1, innerWidth: 821 }), false);
eq("narrow but no touch -> desktop", F.isMobileEnv({ ua: desktopUA, maxTouchPoints: 0, innerWidth: 500 }), false);
eq("empty env -> desktop", F.isMobileEnv({}), false);
eq("browserEnv reads navigator", F.browserEnv({ navigator: { userAgent: androidUA, userAgentData: { mobile: true }, maxTouchPoints: 5 }, innerWidth: 400 }),
  { uaDataMobile: true, ua: androidUA, maxTouchPoints: 5, innerWidth: 400 });

// ---------- /e/ 4-button picker ----------
const ETH = "193a1b2c3d4e5f60";
const E_DODO = "https://dodosend.com/t/" + ETH + "?account=user%40example.com";
const E_DESK = "https://mail.google.com/mail/?authuser=user%40example.com#all/" + ETH;
const E_MOB = "https://mail.google.com/mail/mu/mp/111/?authuser=user%40example.com#cv/All%20Mail/" + ETH;
function pk(path, search) {
  const e = F.extractE(path, search);
  const r = F.pickerButtons(e.th, e.account, e.midRaw);
  return { route: F.routeOf(path, search), badPath: e.badPath, thOk: r.thOk, midOk: r.midOk,
    order: r.buttons.map(b => b.label), hrefs: r.buttons.map(b => b.href), notes: r.buttons.map(b => b.note) };
}
eq("route /e", F.routeOf("/e", ""), "e");
eq("route /e/", F.routeOf("/e/", "?th=" + ETH), "e");
eq("route /e?th", F.routeOf("/e", "?th=" + ETH), "e");
eq("route /g stays g", F.routeOf("/g/" + ETH, ""), "g");
eq("route /?mid only stays m", F.routeOf("/", "?mid=test%40example.com"), "m");
eq("route / stays m", F.routeOf("/", ""), "m");
{
  const r = pk("/e/", "?th=" + ETH + "&account=user@example.com&mid=%3Ctest%40example.com%3E");
  eq("/e/ th+account+mid route", [r.route, r.thOk, r.midOk], ["e", true, true]);
  eq("/e/ 4 buttons exact order", r.order, ["Dodosend", "Desktop Gmail", "FairEmail", "Mobile Gmail"]);
  eq("/e/ 4 buttons exact hrefs", r.hrefs, [E_DODO, E_DESK, "mid:test%40example.com", E_MOB]);
}
{
  const r = pk("/e/", "?th=" + ETH + "&account=user@example.com");
  eq("/e/ no mid: hrefs", r.hrefs, [E_DODO, E_DESK, "", E_MOB]);
  eq("/e/ no mid: note", r.notes[2], "FairEmail link unavailable \u2014 no Message-ID in URL");
}
eq("/e/ no account", pk("/e/", "?th=" + ETH + "&mid=test%40example.com").hrefs,
  ["https://dodosend.com/t/" + ETH, "https://mail.google.com/mail/#all/" + ETH, "mid:test%40example.com", "https://mail.google.com/mail/mu/mp/111/#cv/All%20Mail/" + ETH]);
eq("/?th= picker hrefs", pk("/", "?th=" + ETH + "&account=user@example.com&mid=test%40example.com").hrefs, [E_DODO, E_DESK, "mid:test%40example.com", E_MOB]);
eq("mid raw angles", pk("/e/", "?th=" + ETH + "&mid=<test@example.com>").hrefs[2], "mid:test%40example.com");
eq("mid double-encoded angles", pk("/e/", "?th=" + ETH + "&mid=%253Ctest%2540example.com%253E").hrefs[2], "mid:test%40example.com");
eq("mid double-encoded @", pk("/e/", "?th=" + ETH + "&mid=test%2540example.com").hrefs[2], "mid:test%40example.com");
eq("mid plus preserved", pk("/e/", "?th=" + ETH + "&mid=a+b%40example.com").hrefs[2], "mid:a%2Bb%40example.com");
eq("mid with spaces around angles", pk("/e/", "?th=" + ETH + "&mid=%20%3Ctest%40example.com%3E%20").hrefs[2], "mid:test%40example.com");
eq("invalid mid -> FE disabled", pk("/e/", "?th=" + ETH + "&mid=javascript%3Aalert(1)").hrefs[2], "");
eq("invalid mid -> FE note", pk("/e/", "?th=" + ETH + "&mid=%3Cscript%3E").notes[2], "FairEmail link unavailable \u2014 invalid Message-ID in URL");
eq("uppercase th lowered", pk("/e/", "?th=193A1B2C3D4E5F60").hrefs[0], "https://dodosend.com/t/" + ETH);
eq("invalid th, no mid", [pk("/e/", "?th=xyz").thOk, pk("/e/", "?th=xyz").midOk], [false, false]);
eq("XSS th, no mid", pk("/e/", "?th=%22%3E%3Cscript%3Ealert(1)%3C%2Fscript%3E").thOk, false);
eq("/e/ no params", [pk("/e/", "").thOk, pk("/e/", "").midOk], [false, false]);
{
  const r = pk("/e/", "?mid=test%40example.com");
  eq("/e/ only mid: mid ok, th not", [r.thOk, r.midOk], [false, true]);
  eq("/e/ only mid: thread buttons disabled, FE active", r.hrefs, ["", "", "mid:test%40example.com", ""]);
}
eq("XSS account ignored", pk("/e/", "?th=" + ETH + "&account=%22%3E%3Csvg%20onload%3Dalert(1)%3E").hrefs[0], "https://dodosend.com/t/" + ETH);
eq("/e/extra bad path", pk("/e/foo", "?th=" + ETH).badPath, true);
eq("no /mail/u/ in picker", pk("/e/", "?th=" + ETH + "&account=user@example.com").hrefs.some(h => /\/mail\/u\//.test(h)), false);
{
  const fs = require("fs");
  const app = fs.readFileSync(__dirname + "/../site/app.js", "utf8");
  const start = app.indexOf('=== "e") {');
  const end = app.indexOf("/g/ : smart Gmail redirect");
  const block = app.slice(start, end);
  eq("picker block found", start > 0 && end > start, true);
  eq("no auto-redirect in picker block", /location\s*\.\s*(replace|assign|href)|location\s*=|window\.open|http-equiv/i.test(block), false);
  eq("no localStorage anywhere", /localStorage|sessionStorage/.test(app + fs.readFileSync(__dirname + "/../site/mid.js", "utf8")), false);
}

console.log(pass + " passed, " + fail + " failed");
process.exit(fail ? 1 : 0);
