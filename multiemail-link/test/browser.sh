#!/bin/bash
B=http://localhost:8799; pass=0; fail=0
chk(){ name="$1"; url="$2"; shift 2; dom=$(timeout 30 google-chrome --headless=new --no-sandbox --disable-gpu --virtual-time-budget=4000 --dump-dom "$B$url" 2>/dev/null); ok=1
 for pat in "$@"; do if [[ $pat == !* ]]; then echo "$dom" | grep -qF -- "${pat#!}" && { ok=0; echo "  unexpected: ${pat#!}"; }
   else echo "$dom" | grep -qF -- "$pat" || { ok=0; echo "  missing: $pat"; }; fi; done
 if [ $ok = 1 ]; then pass=$((pass+1)); echo "PASS $name"; else fail=$((fail+1)); echo "FAIL $name"; fi; }
chk path /m/test%40example.com 'href="mid:test%40example.com"' '<code class="mid" id="mid-text">&lt;test@example.com&gt;</code>'
chk 'path angles + gmail' '/m/%3Ctest%40example.com%3E?th=193a1b2c3d4e5f60&account=user@example.com' 'href="mid:test%40example.com"' 'href="https://mail.google.com/mail/?authuser=user%40example.com#all/193a1b2c3d4e5f60"'
chk query '/?mid=%3Ctest%40example.com%3E' 'href="mid:test%40example.com"' 'id="gmail-wrap" hidden'
chk 'query /m/' '/m/?mid=test%2540example.com' 'href="mid:test%40example.com"'
chk 'double encoded path' '/m/%253Ctest%2540example.com%253E' 'href="mid:test%40example.com"'
chk 'th only' '/m/test%40example.com?th=193a1b2c3d4e5f60' 'href="https://mail.google.com/mail/#all/193a1b2c3d4e5f60"'
chk 'plus preserved' '/?mid=a+b%40example.com' 'href="mid:a%2Bb%40example.com"'
chk landing / '<section id="usage">' '<section id="open" hidden'
chk 'xss script tag' '/m/%3Cscript%3Ealert(1)%3C%2Fscript%3E' '<section id="bad">' '<section id="open" hidden' '!<script>alert'
chk 'xss js scheme' '/?mid=javascript%3Aalert(1)' '<section id="bad">' '!href="javascript' '!href="mid:javascript'
chk 'xss img onerror' '/m/%22%3E%3Cimg%20src%3Dx%20onerror%3Dalert(1)%3E' '<section id="bad">' '!<img src=x'
chk 'xss th/account' '/m/test%40example.com?th=%3Cscript%3E&account=%22%3E%3Csvg%20onload%3Dalert(1)%3E' 'href="mid:test%40example.com"' 'id="gmail-wrap" hidden' '!<svg onload'
chk 'quotes inside valid mid shown as text' '/m/%22onload%3D%22x%40x.com' 'href="mid:%22onload%3D%22x%40x.com"' '<code class="mid" id="mid-text">&lt;"onload="x@x.com&gt;</code>'
chk 'markup inside mid rejected' '/m/%22%3E%3Csvg%20onload%3Dalert(1)%3E%40x.com' '<section id="bad">' '!<svg onload'
echo "BROWSER $pass passed, $fail failed"
