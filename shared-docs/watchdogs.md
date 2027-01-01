# Box watchdogs (monit)

Set up 2026-10-24 after tailscaled lost its peers following a gateway/self-IP change while its process stayed up.
The box is a container with no systemd and no cron. **Monit 5.34** (apt package `monit`) runs as user `box`.
It checks each service every 30 s for liveness and, where possible, real health.

Why monit: it is maintained, packaged, runs unprivileged, and does health checks (HTTP, TCP, or a custom program),
not just "is the PID alive". supervisord, runit, and s6 only restart processes that exit. They would not have caught the
8:30 AM wedge. One conf.d of drop-ins is the same idea as the Mac's watchdogd (`~/.config/watchdogd/watchdogd.d/*.toml`).
Backoff follows load-watch's job guard idea: cap restarts instead of looping on crashes.

## Layout
| Path | What |
|---|---|
| `~/.config/monit/monitrc` | main config (mode 0600). Includes `conf.d/*.monitrc` |
| `/home/box/agent-data/shared/watchdogs/conf.d/services.monitrc` | the service checks |
| `.../watchdogs/bin/wd-svc` | `start\|stop\|restart NAME`: start/stop commands, plus restart backoff |
| `.../watchdogs/bin/wd-ts-health` | functional tailscaled check |
| `.../watchdogs/bin/wd-dashboard-url` | end-to-end check of the dashboard's tailnet URL (`/healthz` through the SOCKS proxy must return `ok`), every 60 s; see 2026-10-28 note |
| `.../watchdogs/bin/wd-dashboard-tasks` | dashboard chores: re-apply the Serve mapping (tailnet-only), nightly import after 03:45 ET, trim logs |
| `.../watchdogs/bin/watchdog-guardian` | 60 s loop that restarts monit if it dies (monit watches the guardian too) |
| `.../watchdogs/bin/watchdog-ensure` | idempotent startup hook |

## Logs (`~/.local/state/watchdogs/`)
- `watchdog.log`: every START/STOP, backoff deferral, tailscaled health failure and recovery, Funnel warning, and guardian restart of monit (box time, ET)
- `monit.log`: monit's own log (UTC timestamps)
- `NAME.starts`: start timestamps used for backoff
- Service logs: `~/.local/share/tailscale/tailscaled.log`, `~/.local/share/mac-mcp-forwarder/forwarder.log`,
  `dashboard/logs/server.log`, `~/.local/share/briefs-dashboard/keepalive.log`, `~/.beeper/logs/keepalive.log`

## Status and control
```
M="monit -c ~/.config/monit/monitrc"
$M summary            # or: $M status tailscale-health
$M restart dashboard  # $M stop/start/unmonitor/monitor NAME
$M reload             # after editing conf.d
```

## What's watched
| Service | Liveness | Health → action |
|---|---|---|
| tailscaled (userspace; SOCKS :1055, HTTP proxy :1056) | process match | TCP :1055 fails 3 cycles → restart. **tailscale-health** (every 60 s): the local API answers, a `tailscale ping -c 2 --timeout 5s` reaches an always-on peer (<TAILNET-IP>) or the VPS <TAILNET-IP> (never the Mac alone), and `curl --socks5-hostname localhost:1055 https://grok-bot-box.<tailnet>.ts.net/` returns 200. Restarts only after **4 min of continuous failure**, which covers the 05:00–05:05 ET home-network reboot. Also logs a WARNING if Funnel is ever on |
| mac-mcp-forwarder (127.0.0.1:18800) | process | `/__fwd_health` fails 2 cycles → restart |
| dashboard (uvicorn 127.0.0.1:8642) | process | `/healthz` fails 2 cycles → restart (a wedged/SIGSTOPped process is SIGKILLed) |
| dashboard-tasks | every 5 min | Re-applies `serve --bg --https=443` → 127.0.0.1:8642 if the mapping is missing. **Tailnet-only; never Funnel** |
| beeper-server (127.0.0.1:23374) | process | `/v1/info` fails 3 cycles → `beeper targets start server -y` |
| risk-watch loop | process | `risk-watch start` |
| guest-sshd (127.0.0.1:2222, Serve tcp 2222) | process | TCP fails 2 cycles → restart (`sudo -n sshd -f /etc/ssh/sshd_guest.conf`) |
| cline hub (127.0.0.1:25463) | monitor only | started on demand by the cline CLI, so it is not restarted |
| watchdog-guardian | process | restarted by monit |
| hermes-quota (`conf.d/hermes.monitrc`, `bin/wd-hermes`) | every 30 cycles (15 min) | Mac port 22 via SOCKS :1055 → `change-hermes --remote --check` (one tiny real request to Hermes' `fallback_providers[0]` route). rc 10 → `change-hermes --remote --auto`, backoff 30 min·2^(n-1), cap 4 h (`hermes-auto.runs`, 6 h window). Mac off/asleep = skip (exit 0); 04:58–05:10 ET skipped. rc 73 (busy: the Mac-side lock is held) = skip, not counted as a run. Exit 1 → monit alert only for ssh auth refused or `--auto` finding nothing |
| nix-gc (`conf.d/nix-gc.monitrc`, `bin/wd-nix-gc` → `~/.local/bin/nix-gc`) | Sunday 04:30 local | `nix-collect-garbage --delete-older-than 14d` as the box user, then as root via `sudo -n`. Logs before/after `/nix/store` size and freed bytes to `~/.local/state/nix-gc/log`. Timeout 30 min; non-zero exit alerts. Chosen to miss the nightly backups/briefs/repo-sync window and the daily network-reboot window |

**Backoff** (in `wd-svc start`): with n starts in the last 30 min, the next start must wait 30 s·2^(n-1), up to 15 min.
A deferred start is logged and monit retries on a later cycle.

## Startup
There is no init system. `~/.bashrc` and `~/.profile` already call `~/.local/bin/mac-mcp-ensure` and `~/.local/bin/dashboard-ensure`,
and the agent shells source them at container start and on every shell. Both are now shims that run `watchdog-ensure`.
That script starts monit and the guardian if either is missing. Backups of the old scripts are `*.bak-pre-monit-20261024`.
The old loops (`mac-mcp-keepalive.sh`, `dashboard/ops/dashboard-keepalive.sh`, `beeper-server-keepalive.sh`) are retired: each now exits at line 2.

## Adding a process
1. Add a `start)` line and a `stop)` line for NAME in `wd-svc`. Detach with `bg ...`, which runs setsid and nohup. Add a `pkill -9` line if the process can wedge.
2. Append to `conf.d/services.monitrc` (or add a new `conf.d/NAME.monitrc`):
```
check process NAME matching "unique cmdline regex"
    start program = "/home/box/agent-data/shared/watchdogs/bin/wd-svc start NAME"
    stop program  = "/home/box/agent-data/shared/watchdogs/bin/wd-svc stop NAME"
    if failed host 127.0.0.1 port PORT protocol http request "/health" for 2 cycles then restart
```
   For a custom check, use `check program X with path "/script"` and `if status != 0 then exec "... wd-svc restart NAME"`.
   Build the tolerance into the script (see `wd-ts-health`).
3. Run `monit -c ~/.config/monit/monitrc -t && monit -c ~/.config/monit/monitrc reload`. Then kill the process and check `watchdog.log`.

## Hermes quota watchdog (added 2026-10-24)
After Hermes ran out of model quota at about 03:18 ET (cline2 DeepSeek Flash daily cap, then the xAI grok credits).
- `~/.local/bin/change-hermes` → `<site-config repo>/bin/change-hermes` (moved there from the <USER>/ade repo in November 2026). Off macOS it runs itself on the Mac
  over `ssh <mac-hermes-ssh-alias>` (`~/.ssh/config`, key `~/.ssh/<your_hermes_key_name>`, via tailscale SOCKS). On the Mac the key's authorized_keys line forces
  `bin/change-hermes-ssh-gate`, which allows only `--check`, `--list`, `--auto [--dry-run]`.
- `--auto` order: cline2 DeepSeek Flash → cline Flash → cline2 Pro → cline Pro → cline2 kimi-k3 → glm-5.2 → minimax-m3 → qwen3.7-max → xai-oauth grok-4.7 (aiuse headroom ≥ 15%).
  It applies the first route that answers (effort medium, native context) to every side-model slot. It does not touch `model.*`. Running Hermes sessions keep the old config until they restart.
- Concurrency (2026-10-24): every run executes on the Mac, so change-hermes locks there: `~/.hermes/state/change-hermes.lock` (mkdir lock, owner.json with pid/host/time; stale when the pid is dead or older than 20 min). `--auto` and config writes hold it; a run that waits 30 s without getting it exits 73 (busy), which wd-hermes and the Mac's watchdogd treat as a skip. Config is written to a temp file and renamed.
- Shared cooldown: a successful `--auto` (from the box or the Mac) stamps `~/.hermes/state/change-hermes-auto.json` on the Mac; another `--auto` within 30 min only re-checks (rc 0 / 10) instead of switching.
- The Mac runs the same watch itself: watchdogd entry `hermes-quota` (`~/.config/watchdogd/watchdogd.d/hermes-quota.toml`, rendered from site-config `roles/watchdogd`), every 15 min, `--auto` on rc 10. The lock and cooldown keep the two from stepping on each other.
- `hermes-ping` is not used for the check: it sends a Telegram message.
- Test by hand: `/home/box/agent-data/shared/watchdogs/bin/wd-hermes; echo $?; tail ~/.local/state/watchdogs/watchdog.log`

## 2026-10-24 18:3x ET — wd-ts-health fast restart for stale control long-poll
Historical: superseded by the 2026-12-31 pause-aware Tailscale check at the end of this document.

Cause: after box pauses (>~1 min "time jump detected"), tailscaled's control connection is dead but reused; it logs
"map response long-poll timed out" every ~2 min and never recovers until restarted. Change: when Self.Online=false AND the
last 400 log lines contain "long-poll timed out", restart after `WD_TS_FAST_SUSTAIN` (default 75 s) instead of 240 s.
Backup: `bin/wd-ts-health.bak-20261024`. Rollback: `cp -p bin/wd-ts-health.bak-20261024 bin/wd-ts-health`.

## 2026-10-24 18:45 ET — wd-ts-health `ss -K` stopgap before restart (tailscale#12021, PR#21834)
Fast path now needs Self.Online=false AND >=2 "long-poll timed out" lines in the last 400 log lines *after the last
"Program starting"*. On the first such check of a failure episode it runs `sudo -n ss -K` on tailscaled's (pid, uid box)
ESTABLISHED TCP conns to dport 443 at the control IPs (198.18.0.1 = egress fake-IP that controlplane/login.tailscale.com
resolve to here, plus whatever getent returns), logs each kill (sport, dst, rc), waits `WD_TS_SSK_WAIT` (20 s), re-checks
Self.Online: if online -> logs "recovered after ss -K (no restart)", exit 0; else the existing 75 s restart still applies.
Once per episode (marker `~/.local/state/watchdogs/ts-health.ssk`). Unprivileged ss -K gets EPERM (CapEff=0); needs sudo -n.
Env: `WD_TS_SSK_DRYRUN=1` (log only), `WD_TS_SSK=0` (disable). Note: 198.18.0.1:443 may also carry logtail; acceptable.
Backup: `bin/wd-ts-health.bak-20261024b`. Rollback: `cp -p bin/wd-ts-health.bak-20261024b bin/wd-ts-health`
(or `.bak-20261024` to drop the fast path too).

## 2026-10-24 19:00 ET: patched tailscaled test (TS_DROP_NOISE_ON_TIME_JUMP)
- /home/box/.local/bin/tailscaled is now a custom build of v1.104.1 plus upstream PR #21834 (drop Noise client when the map watchdog fires) plus a test patch that also drops the Noise client on any time jump when env TS_DROP_NOISE_ON_TIME_JUMP=1. Patch: /workspace/tailscale-test/time-jump-drop.patch. Binary build: /workspace/tailscale-test/tailscaled-patched.
- wd-svc line 15 (`start tailscaled`) sets TS_DROP_NOISE_ON_TIME_JUMP=1, so watchdog restarts keep it. wd-ts-health's 75 s fast restart and ss -K step are unchanged and still act as the safety net.
- Backups: /home/box/.local/bin/tailscaled.bak-20261024-prepatch and wd-svc.bak-20261024-pre-timejump (in the watchdogs bin folder).
- Rollback:
  cp -p /home/box/.local/bin/tailscaled.bak-20261024-prepatch /home/box/.local/bin/tailscaled
  cp -p /home/box/agent-data/shared/watchdogs/bin/wd-svc.bak-20261024-pre-timejump /home/box/agent-data/shared/watchdogs/bin/wd-svc
  /home/box/agent-data/shared/watchdogs/bin/wd-svc restart tailscaled
- Status: untested against a real box pause as of 19:44 ET. Look for "dropping noise client after time jump" in ~/.local/share/tailscale/tailscaled.log after a "time jump detected" line.

## 2026-10-28 12:4x ET: wd-dashboard-url (dashboard URL end-to-end watchdog)
Request: make sure https://grok-bot-box.<tailnet>.ts.net/ stays up. Before this, the local server was watched (monit `dashboard`, `/healthz`),
the Serve mapping was re-applied only when it was *missing* (every 5 min), and wd-ts-health restarted tailscaled after 4 min of failure. A mapping that existed but did not
serve, or a URL outage with no one told, was not covered. New monit check `dashboard-url` (every 2 cycles, ~60 s, depends on dashboard) runs `bin/wd-dashboard-url`:
1. If the local `/healthz` is not `ok`: do nothing (monit's dashboard check restarts uvicorn).
2. Fetch `https://grok-bot-box.<tailnet>.ts.net/healthz` via `--socks5-hostname localhost:1055`; success means the body is exactly `ok`.
3. On failure it records the start in `~/.local/state/watchdogs/dashboard-url.fail`. After 60 s (`WD_URL_REAPPLY_AFTER`) it re-runs `tailscale serve --bg --https=443 http://127.0.0.1:8642` once per episode (tailnet-only, never Funnel).
4. After 20 min (`WD_URL_NOTIFY_AFTER=1200`) of continuous failure it sends one `hermes-ping`, and one more when the URL recovers. `WD_URL_NOTIFY=0` disables pings.
5. Skips actions 04:58-05:10 ET. It never restarts tailscaled; wd-ts-health still does that (4 min, or 75 s with the long-poll signature).
Log lines `[dashboard-url]` go to `watchdog.log`. Rollback: delete the `dashboard-url` block from `conf.d/services.monitrc` (backup `services.monitrc.bak-20261028`) and `monit -c ~/.config/monit/monitrc reload`.

## wd-saner — RETIRED 2026-11-07

Saner was retired after all indexed note bodies and tasks were exported to the box and to cloud storage. The monit Saner stanza was removed and wd-saner is now a no-op. No scheduled login polling, browser recovery or Saner notifications remain. The notes below are historical only; do not restore without a new request from the operator.

### Historical setup (added 2026-10-28, Coding)

Keeps `opencli saner ...` working on the box: starts its own dedicated Chrome (private display :300, see the private-display note below) if it is down, restarts the opencli daemon once if the Browser Bridge extension is not connected, and checks the Saner login every 30 min. Pings via `hermes-ping` immediately if Saner needs a sign-in, or after 20 min of any other problem, and once on recovery. Runs from monit every 10 cycles (~5 min). Env: `WD_SANER_NOTIFY=0`, `WD_SANER_NOTIFY_AFTER`, `WD_SANER_LOGIN_EVERY`, `WD_SANER_DISPLAY`. State: `~/.local/state/watchdogs/saner.{fail,acted,pinged,login-checked}`. The extension lives unpacked in `/workspace/opencli-ext/ext` (loaded in the Chrome profile); keep that folder.

**2026-11-02 change (private display).** The agent desktop display (:13) is platform-managed and gets recycled with agent desktops (killing its Chrome), and the old `pgrep` check matched any agent's Chrome. Now:
- Private Xvfb `:300` (above the platform's display range, so no seat recycling or CDP discovery touches it), started by wd-saner itself when `xdpyinfo -display :300` fails, with X access control on (a private 0600 cookie in `~/.local/state/watchdogs/saner-xvfb.Xauthority`, `-auth`, no `-ac`, no TCP); pid in `~/.local/state/watchdogs/saner-xvfb.pid`, log `saner-xvfb.log`. A stale `/tmp/.X300-lock` is removed only if its pid is dead.
- Profile `/home/box/chrome-profile/opencli-private`: a `cp -a` copy of the old box-chrome profile (holds the Saner + Shortwave logins and the Browser Bridge extension). The original profile is left unmodified; wd-saner keeps the new one at mode 0700. CDP (port 9335) listens on 127.0.0.1 only, which still lets any local account reach it, the same as the platform Chromes: don't give untrusted accounts a shell on the box.
- Chrome is launched by `box-chrome` with `DISPLAY=:300 CHROME_USER_DATA_DIR=<profile> SAND_CHROME_REMOTE_DEBUG_PORT=9335` (same flags/proxy as the platform Chromes). Log `saner-chrome.log`.
- Liveness: the browser process with exactly `--user-data-dir=<profile>` (no `--type=`) whose box-chrome wrapper shows `DISPLAY=:300`; then `opencli doctor` reports extensionConnected. Only that pid is ever killed; other agents' Chromes are ignored.
- Env: `WD_SANER_PROFILE`, `WD_SANER_PORT` (default 9335); `WD_SANER_DISPLAY` now defaults to `:300`. Xvfb is auto-started only for :300 (or with `WD_SANER_OWN_XVFB=1`).
- Stop the old Chrome on the agent display after switching, so two Browser Bridges don't fight over the opencli daemon.

Rollback: restore `wd-saner.bak-<date>`; kill the private Chrome (`ps -eo pid,args | grep '[u]ser-data-dir=/home/box/chrome-profile/opencli-private'`, the browser pid without `--type=`) and `kill $(cat ~/.local/state/watchdogs/saner-xvfb.pid)`; the next run starts `box-chrome` on the old display/profile (or set `WD_SANER_DISPLAY=:13 WD_SANER_PROFILE=<old-profile>`).

## 2026-11-25: weekly Nix garbage collection

The box has no systemd (PID 1 is tini) and no cron. Scheduled work already runs under user `box`'s Monit 5.34 (`set daemon 30`, drop-ins in `conf.d/`).

- Script: `~/.local/bin/nix-gc` — measures `/nix/store`, runs `nix-collect-garbage --delete-older-than 14d` as the box user, then `sudo -n` with the absolute Nix path (root's PATH does not include Nix) for the system profile, logs before/after store size and freed bytes to `~/.local/state/nix-gc/log`, exits non-zero on failure. A lock file prevents overlapping runs.
- Wrapper: `bin/wd-nix-gc` (same pattern as `wd-deadline-sweep`).
- Schedule: `conf.d/nix-gc.monitrc`, `every "30 4 * * 0"` (Sunday 04:30 in the box's time zone). Pick a slot that avoids your backup/brief window and any known network-maintenance window.
- These files live only in shared box state (`/home/box/agent-data/shared/watchdogs` and `~/.local/bin`).

Reload after editing: `monit -c ~/.config/monit/monitrc -t && monit -c ~/.config/monit/monitrc reload`. Rollback: delete `conf.d/nix-gc.monitrc`, reload, optionally remove `bin/wd-nix-gc` and `~/.local/bin/nix-gc`.

## Rollback detection and backup monitoring (late December 2026)
This section supersedes the older backup schedule and "No Healthchecks.io account is configured" notes above. A Healthchecks.io account is configured. Host, account and machine names are replaced with placeholders.

- **rollback-scan** (`conf.d/rollback-scan.monitrc`, `bin/wd-rollback-scan`): Monit runs it every 4 cycles (~2 min) and when Monit starts. `bin/watchdog-ensure` also launches it once per boot. It keeps a generation counter and timestamp in `~/.local/state/rollback/marker.json` and mirrors it to a VPS over SSH (`<backup-vps>:/root/<box>-generation/marker.json`, over Tailscale) and to Google Drive.
- If the local marker is missing or older than either off-box copy, it writes `/home/box/.local/state/rollback-detected`, alerts through `wd-notify`, exits 1, and leaves the off-box markers unchanged. Bots should check for that flag before resuming work.
- Commands: `wd-rollback-scan --status`; `--simulate-rollback` (test; sends a labeled test alert); `--clear` (only removes the flag); `--accept` (only after verifying the restored box: adopts the newest generation and clears the flag).
- **Off-box dead-man check**: a separate machine checks the VPS marker every 10 minutes and alerts if it is older than 30 minutes. This covers a rollback to a snapshot that predates the detector itself.
- **Service checks**: monitored processes get `if does not exist then restart`, memory limits, and "5 restarts within 15 cycles then stop", each with `wd-notify` alerts, so a crash loop or a memory hog is restarted or left stopped and reported. The unused cline-hub check was removed.
- **Backups** (`conf.d/backups.monitrc`): primary, secondary and critical backups run every 10 cycles (~5 min) and decide by elapsed time since last success (primary >= 55 min, secondary >= 115 min, critical >= 13 min; retry >= 15 min after a failure). `backup-freshness` (hourly) reads repo snapshots; `backup-monitor` (hourly) reads local run records, independent of snapshot times; weekly canary Sunday 06:20. Details in `restic-backup.md`.
- `legacy-archive-cleanup` (`conf.d/legacy-archive-cleanup.monitrc`, `bin/wd-legacy-archive-cleanup`): daily at 05:25. Removes only old plain `/workspace/backups/box-backup-YYYYMMDD-HHMM.tar.gz` archives and their `.part-NN` pieces. Encrypted `box-secrets-*` files stay.
- Healthchecks.io: primary, secondary, and rollback-scan checks ping URL files in `~/.config/box-backup/`. The rollback scan pings at most every 5 min, so its check should allow about 1 hour (period 1 h) before going down.

## Recovery, timeouts and monitoring of monitors (2026-12-30 to 2026-12-31)

Some recovery helpers named here are optional and are not included in this example repository; `watchdog-guardian` calls most of them only when they are present.

### Automatic recovery after container replacement
- `watchdog-ensure` launches helpers with a double fork so the calling shell does not wait for them.
- `watchdog-ensure` and `watchdog-guardian` call `bin/monit-install`, which recreates runtime directories, installs Monit if needed, and falls back to a cached Monit binary if the package installation fails. Failed attempts are retried after 60 seconds. The same helper restores other system packages and saves the list of manually installed packages daily.
- `bin/wd-ssh-recovery` saves SSH host keys, configuration, accounts, authorized keys and sudoers drop-ins in a root-only directory. The guardian refreshes this copy every 30 minutes while all dependencies are present. Restoration keeps the original SSH host keys.
- `bin/ledger-venv-ensure` checks an optional shared accounting environment and, if it is missing or broken, builds a replacement separately and moves it into place only after success. A timed-out health check does not trigger a rebuild. Restores are detached and serialized by a lock, and failed automatic restores retry after 15 minutes. A separate optional helper restores `hledger`; a nightly job can cross-check the ledger and send alerts without including financial amounts.

### GitHub CLI authentication and recovery
- `bin/wd-gh-auth` checks the persisted GitHub CLI login every 15 minutes and after login changes or a container restart. It warns 72 hours before a reported token expiry and alerts when logged out. Reminders are at most once per 24 hours, followed by a recovery notice.
- `bin/wd-gh-recovery` caches the binary and, in a private file (directory 0700, file 0600), the saved login and configuration. It restores missing files without overwriting an existing login. An explicit logout is respected and removes the saved login copy. Recovery of authentication data can be disabled and re-enabled.

### Hard timeouts and box pauses
- Every Monit program check, start/stop program and exec action runs through `bin/wd-limit SECONDS ...`. It sends TERM to the whole process group, then KILL 10 seconds later. A check's limit is typically 15 seconds shorter than Monit's own timeout.
- Notification requests set a 10-second connection timeout and a 30-second total timeout.
- The guardian records a box pause in `~/.local/state/watchdogs/last-pause` when the gap between its iterations exceeds 180 seconds.
- While Monit's uptime is under 180 seconds, checks in the "Initializing" state are treated like "Waiting". A check that is still initializing after that is reported.

### Pause-aware Tailscale check
- `wd-ts-health` reads JSON status and checks the control plane separately from the data plane (peer pings and the Serve URL).
- Failure time uses the monotonic clock, which does not advance while the box is paused. There is a 300-second grace period after a pause.
- It tries once per failure episode to close stale control connections. It requests a restart after at least three failing checks and 300 seconds of awake failure for an unresponsive daemon or broken data plane, or 900 seconds when only the control plane is offline.

### Monitor for failed monitors
- `bin/wd-monit-health` is a zero-token monitor called every minute by the guardian, so it still runs when Monit is down, and also by Monit itself. It evaluates every 10 minutes.
- It alerts if Monit has been down for 5 minutes or more, or if a Monit service is bad on two consecutive evaluations.
- It alerts once per new or changed set of failures, reminds every 8 hours while failures persist, and sends one recovery notice. Healthy runs are silent.

### Independent and off-box monitors
- `bin/wd-second-monitor` runs from the guardian loop every minute and does not depend on Monit scheduling. It checks the Monit process, other processes and local endpoints, and uploads its status to a separate VPS every 5 minutes.
- A systemd timer on that VPS runs an off-box checker every 10 minutes. It alerts when the box heartbeat is fresh but Monit is not running, when the second monitor reports problems, or when the box heartbeat is stale for more than 3 hours.

### Backup locks and repository updates
- Critical backups have their own lock; see `restic-backup.md`.
- `wd-ops-update` switches a clean operations checkout back to the default branch and fast-forwards it only if the current branch tip is already contained in the default branch. Otherwise it reports the problem and exits non-zero. It never resets or deletes branches.
