#!/bin/bash
# Headless Chrome checks for /g and smart /m Gmail fallback. B=<base> bash test/browser-g.sh
# Run against a copy of the page with location.replace disabled (auto-redirect stops --dump-dom).
B=${B:-http://localhost:8799}
pass=0; fail=0
MOB="Mozilla/5.0 (Linux; Android 15; Pixel 9) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Mobile Safari/537.36"
DESK="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36"
chk(){ name="$1"; ua="$2"; url="$3"; shift 3
 dom=$(timeout 30 google-chrome --headless=new --no-sandbox --disable-gpu --window-size=1280,900 --user-agent="$ua" --virtual-time-budget=4000 --dump-dom "$B$url" 2>/dev/null); ok=1
 for pat in "$@"; do if [[ $pat == !* ]]; then echo "$dom" | grep -qF -- "${pat#!}" && { ok=0; echo "  unexpected: ${pat#!}"; }
   else echo "$dom" | grep -qF -- "$pat" || { ok=0; echo "  missing: $pat"; }; fi; done
 if [ $ok = 1 ]; then pass=$((pass+1)); echo "PASS $name"; else fail=$((fail+1)); echo "FAIL $name"; fi; }
TH=193a1b2c3d4e5f60
MA="https://mail.google.com/mail/mu/mp/111/?authuser=user%40example.com#cv/All%20Mail/$TH"
DA="https://mail.google.com/mail/?authuser=user%40example.com#all/$TH"
chk '/g path mobile: mobile primary' "$MOB" "/g/$TH?account=user@example.com" '<section id="gmail">' "class=\"btn primary\" id=\"gm-mobile\" rel=\"noreferrer\" href=\"$MA\"" "class=\"btn secondary\" id=\"gm-desktop\" rel=\"noreferrer\" href=\"$DA\"" 'Detected: mobile'
chk '/g path desktop: desktop primary' "$DESK" "/g/$TH?account=user@example.com" '<section id="gmail">' "class=\"btn primary\" id=\"gm-desktop\" rel=\"noreferrer\" href=\"$DA\"" "class=\"btn secondary\" id=\"gm-mobile\" rel=\"noreferrer\" href=\"$MA\"" 'Detected: desktop'
chk '/g/?th= desktop no account' "$DESK" "/g/?th=$TH" 'href="https://mail.google.com/mail/#all/'$TH'"' 'href="https://mail.google.com/mail/mu/mp/111/#cv/All%20Mail/'$TH'"'
chk '/g/?th= mobile no account' "$MOB" "/g/?th=$TH" "class=\"btn primary\" id=\"gm-mobile\" rel=\"noreferrer\" href=\"https://mail.google.com/mail/mu/mp/111/#cv/All%20Mail/$TH\""
chk '/g missing th -> error' "$DESK" '/g/' '<section id="bad">' 'No Gmail thread id was given.' '<section id="gmail" hidden'
chk '/g invalid hex -> error' "$DESK" '/g/not-hex!' '<section id="bad">' 'must be hexadecimal' '<section id="gmail" hidden'
chk '/g XSS -> error, no injection' "$DESK" '/g/%3Cimg%20src%3Dx%20onerror%3Dalert(1)%3E' '<section id="bad">' '!<img src=x'
chk '/m desktop: desktop primary + mobile alt' "$DESK" "/m/test%40example.com?th=$TH&account=user@example.com" "id=\"gmail-btn\" rel=\"noreferrer\" href=\"$DA\">Open in Desktop Gmail" "id=\"gmail-alt\" rel=\"noreferrer\" href=\"$MA\">Open in Mobile Gmail instead" 'href="mid:test%40example.com"'
chk '/m mobile: mobile primary + desktop alt' "$MOB" "/m/test%40example.com?th=$TH&account=user@example.com" "id=\"gmail-btn\" rel=\"noreferrer\" href=\"$MA\">Open in Mobile Gmail" "id=\"gmail-alt\" rel=\"noreferrer\" href=\"$DA\">Open in Desktop Gmail instead"
chk '/m no th: no gmail buttons' "$MOB" "/m/test%40example.com" 'id="gmail-wrap" hidden' 'id="gmail-alt-wrap" hidden'
chk 'landing documents /g' "$DESK" '/' '<section id="usage">' '/g/&lt;gmail-thread-hex&gt;?account=&lt;email&gt;'
chk 'root /?th= now shows picker (superseded /g auto-redirect)' "$DESK" '/?th='$TH'&account=user@example.com' '<section id="picker">' '<section id="gmail" hidden'
echo "BROWSER $pass passed, $fail failed"
