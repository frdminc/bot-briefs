#!/bin/bash
# Headless Chrome checks for the /e/ 4-button picker. B=<base> bash test/browser-e.sh
# The deployed app.js is used unchanged, so a working auto-redirect would navigate away and fail these checks.
B=${B:-http://localhost:8799}
pass=0; fail=0
MOB="Mozilla/5.0 (Linux; Android 15; Pixel 9) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Mobile Safari/537.36"
DESK="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36"
chk(){ name="$1"; ua="$2"; url="$3"; shift 3
 dom=$(timeout 30 google-chrome --headless=new --no-sandbox --disable-gpu --window-size=1280,900 --user-agent="$ua" --virtual-time-budget=4000 --dump-dom "$B$url" 2>/dev/null); ok=1
 for pat in "$@"; do if [[ $pat == !* ]]; then echo "$dom" | grep -qF -- "${pat#!}" && { ok=0; echo "  unexpected: ${pat#!}"; }
   else echo "$dom" | grep -qF -- "$pat" || { ok=0; echo "  missing: $pat"; }; fi; done
 if [ -z "$dom" ]; then ok=0; echo '  empty DOM (navigated away?)'; fi
 order=$(echo "$dom" | grep -oE 'id="pk-(dodosend|desktop|fairemail|mobile)"' | sed 's/id="pk-//; s/"//' | tr '\n' ' ')
 if [ -n "$WANT_ORDER" ] && [ "$order" != "$WANT_ORDER" ]; then ok=0; echo "  order: $order"; fi
 if [ $ok = 1 ]; then pass=$((pass+1)); echo "PASS $name"; else fail=$((fail+1)); echo "FAIL $name"; fi; }
TH=193a1b2c3d4e5f60
DO="https://dodosend.com/t/$TH?account=user%40example.com"
DA="https://mail.google.com/mail/?authuser=user%40example.com#all/$TH"
MA="https://mail.google.com/mail/mu/mp/111/?authuser=user%40example.com#cv/All%20Mail/$TH"
WANT_ORDER='dodosend desktop fairemail mobile '
chk '/e/ full picker (desktop UA)' "$DESK" "/e/?th=$TH&account=user@example.com&mid=%3Ctest%40example.com%3E" '<section id="picker">' "id=\"pk-dodosend\" rel=\"noreferrer\" href=\"$DO\"" "id=\"pk-desktop\" rel=\"noreferrer\" href=\"$DA\"" "id=\"pk-fairemail\" rel=\"noreferrer\" href=\"mid:test%40example.com\"" "id=\"pk-mobile\" rel=\"noreferrer\" href=\"$MA\"" '<section id="open" hidden' '<section id="gmail" hidden'
chk '/e/ full picker (mobile UA)' "$MOB" "/e/?th=$TH&account=user@example.com&mid=%3Ctest%40example.com%3E" '<section id="picker">' "id=\"pk-dodosend\" rel=\"noreferrer\" href=\"$DO\"" "id=\"pk-desktop\" rel=\"noreferrer\" href=\"$DA\"" "id=\"pk-fairemail\" rel=\"noreferrer\" href=\"mid:test%40example.com\"" "id=\"pk-mobile\" rel=\"noreferrer\" href=\"$MA\"" '<section id="open" hidden' '<section id="gmail" hidden'
chk '/e/ without mid: FairEmail disabled + note' "$MOB" "/e/?th=$TH&account=user@example.com" '<section id="picker">' "href=\"$DO\"" "href=\"$DA\"" "href=\"$MA\"" 'id="pk-fairemail" rel="noreferrer" aria-disabled="true"' 'FairEmail link unavailable' '!<a class="btn primary" id="pk-fairemail" rel="noreferrer" href'
chk '/?th=...&mid= root picker' "$DESK" "/?th=$TH&account=user@example.com&mid=test%40example.com" '<section id="picker">' 'id="pk-fairemail" rel="noreferrer" href="mid:test%40example.com"' "href=\"$DO\""
chk '/?th= root picker without mid' "$MOB" "/?th=$TH&account=user@example.com" '<section id="picker">' 'aria-disabled="true"' '<section id="gmail" hidden'
chk '/e/ invalid th -> error' "$DESK" '/e/?th=%3Cscript%3Ealert(1)' '<section id="bad">' '<section id="picker" hidden' '!<script>alert'
chk '/e/ no params -> error' "$DESK" '/e/' '<section id="bad">' '<section id="picker" hidden'
WANT_ORDER=
chk '/m/ still works' "$MOB" '/m/test%40example.com' '<section id="open">' 'href="mid:test%40example.com"' '<section id="picker" hidden'
chk '/?mid= still works' "$MOB" '/?mid=test%40example.com' '<section id="open">' 'href="mid:test%40example.com"'
chk '/g/ still works' "$DESK" "/g/$TH?account=user@example.com" '<section id="gmail">' '<section id="picker" hidden'
chk 'landing documents /e/' "$DESK" '/' '<section id="usage">' '/e/?th=&lt;gmail-thread-hex&gt;'
echo "BROWSER-E $pass passed, $fail failed"
