#!/usr/bin/env bash
# box-restic-backup.sh — incremental, deduplicated, encrypted restic backup of the box.
# Serves BOTH primary (Google Drive: rclone:gdrive:Grok Bot restic) and secondary
# (<backup-vps>: sftp:<backup-vps>:/root/grok-bot-box-restic). Role is auto-detected from
# RESTIC_REPOSITORY / BOX_BACKUP_ROLE; each role uses its own state dir, lock, log,
# staging dir, prune stamp, last-run.json, timeout, and Healthchecks URL.
#
# Password: $HOME/.config/box-backup/passphrase (chmod 600, dir 0700) via RESTIC_PASSWORD_FILE.
# Falls back to $BOX_BACKUP_PASSPHRASE (RESTIC_PASSWORD_COMMAND='printenv BOX_BACKUP_PASSPHRASE')
# if the file is missing. Never put the passphrase on a command line.
# Prints JSON summary on stdout; logs on stderr and <state_dir>/backup.log.
#
# Exit codes:
#   0   = clean success
#   3   = restic completed with warnings (unreadable/vanished files); logged and flagged via wd-notify
#   75  = EX_TEMPFAIL: another run holds the role lock (last-run.json untouched, no /fail ping)
#   124 = overall timeout exceeded
#   other non-zero = failure
set -euo pipefail
umask 077
export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:$PATH"
# Injected env tokens (bot secret card) override rclone.conf and expire; 2026-11-30 they caused unauthorized_client. Use rclone.conf only.
unset RCLONE_DRIVE_TOKEN RCLONE_GDRIVE_TOKEN RCLONE_CONFIG_GDRIVE_TOKEN || true

H=${BOX_BACKUP_HOME:-/home/box}

if [[ ${BOX_BACKUP_ROLE:-} == secondary || ${RESTIC_REPOSITORY:-} == "sftp:<backup-vps>:"* || ${BOX_BACKUP_HC:-} == secondary ]]; then
  ROLE=secondary
else
  ROLE=primary
fi

if [[ $ROLE == secondary ]]; then
  STATE_DIR="$H/.local/state/box-restic-secondary"
  HC_URL_FILE="$H/.config/box-backup/healthcheck-url-secondary"
  DEFAULT_TIMEOUT=3600
  DEFAULT_REPO="sftp:<backup-vps>:/root/grok-bot-box-restic"
  WD_SERVICE="box-restic-backup-secondary"
else
  STATE_DIR="$H/.local/state/box-restic"
  HC_URL_FILE="$H/.config/box-backup/healthcheck-url"
  DEFAULT_TIMEOUT=2700
  DEFAULT_REPO="rclone:gdrive:Grok Bot restic"
  WD_SERVICE="box-restic-backup"
fi

LIMIT=${BOX_BACKUP_TIMEOUT:-$DEFAULT_TIMEOUT}
LOG_FILE="$STATE_DIR/backup.log"
LAST_RUN="$STATE_DIR/last-run.json"
PRUNE_STAMP="$STATE_DIR/last-prune"
STAGE="$STATE_DIR/stage"
LOCK_DIR="$H/.local/state/box-backup-locks"
LOCK_FILE="$LOCK_DIR/$ROLE.lock"
WD_NOTIFY="$H/agent-data/shared/watchdogs/bin/wd-notify"

mkdir -p "$STATE_DIR" "$LOCK_DIR"
chmod 700 "$STATE_DIR" "$LOCK_DIR"

STARTED=${BOX_BACKUP_STARTED:-$(date -Is)}
START_EPOCH=${BOX_BACKUP_START_EPOCH:-$(date +%s)}

log() {
  local line
  line=$(printf '[box-restic %s %s] %s' "$ROLE" "$(date '+%F %T %Z')" "$*")
  printf '%s\n' "$line" >&2
  printf '%s\n' "$line" >> "$LOG_FILE" 2>/dev/null || true
}

notify_wd() {
  local event=$1 desc=$2
  if [[ -x $WD_NOTIFY ]]; then
    "$WD_NOTIFY" -s "$WD_SERVICE" -e "$event" -d "$desc" >/dev/null 2>&1 || true
  fi
}

ping_healthcheck() {
  # External dead-man's-switch (Healthchecks.io). Never log or echo the URL.
  # A failed ping never fails the job.
  local suffix=${1:-}
  [[ -r $HC_URL_FILE ]] || return 0
  local url
  url=$(tr -d '[:space:]' < "$HC_URL_FILE")
  [[ -n $url ]] || return 0
  curl -fsS -m 10 --retry 3 "${url%/}${suffix}" >/dev/null 2>&1 || log "WARN: external healthcheck ping failed"
  return 0
}

read_prev_last_success() {
  if [[ -s $LAST_RUN ]]; then
    jq -r '.last_success // (if (.ok==true or .warnings==true) then .timestamp else empty end)' "$LAST_RUN" 2>/dev/null || true
  fi
}

read_prev_repo_total() {
  if [[ -s $LAST_RUN ]]; then
    jq -r 'if (.repo_total_size_bytes | type) == "number" then .repo_total_size_bytes else empty end' "$LAST_RUN" 2>/dev/null || true
  fi
}

write_last_run_atomic() {
  local json=$1
  local tmp="$STATE_DIR/last-run.json.tmp.$$"
  printf '%s\n' "$json" > "$tmp"
  mv -f "$tmp" "$LAST_RUN"
}

write_failure_record() {
  local rc=$1 err_msg=$2 err_count=${3:-0} errs_json=${4:-"[]"}
  local prev_ok finish json
  prev_ok=$(read_prev_last_success)
  finish=$(date -Is)
  json=$(jq -n \
    --arg ts "$finish" \
    --arg started "$STARTED" \
    --arg prev_ok "$prev_ok" \
    --arg role "$ROLE" \
    --arg err_msg "$err_msg" \
    --argjson rc "$rc" \
    --argjson err_count "$err_count" \
    --argjson errs "$errs_json" \
    '{
      timestamp: $ts,
      started: $started,
      last_success: (if $prev_ok != "" then $prev_ok else null end),
      exit_code: $rc,
      ok: false,
      warnings: false,
      snapshot_id: null,
      role: $role,
      error: $err_msg,
      error_count: $err_count,
      errors: ($errs[0:20])
    }')
  write_last_run_atomic "$json"
  printf '%s\n' "$json"
}

# --- Outer timeout supervisor ---
# Re-run under GNU timeout (default mode creates a new process group so restic/rclone/ssh are killed together).
if [[ ${BOX_BACKUP_IN_TIMEOUT:-0} != 1 ]]; then
  CHILD_PID=""
  OUTER_SIGNAL=""
  outer_on_signal() {
    set +e
    OUTER_SIGNAL=$1
    local sig_rc=$2
    log "ERROR: outer supervisor received signal $OUTER_SIGNAL"
    if [[ -n $CHILD_PID ]]; then
      kill -TERM "$CHILD_PID" 2>/dev/null || true
      sleep 2
      kill -KILL "$CHILD_PID" 2>/dev/null || true
      wait "$CHILD_PID" 2>/dev/null || true
    fi
    # Record failure if inner did not already write a record after START_EPOCH.
    local rec_ts rec_ep=0
    rec_ts=$(jq -r '.timestamp // empty' "$LAST_RUN" 2>/dev/null || true)
    if [[ -n $rec_ts ]]; then
      rec_ep=$(date -d "$rec_ts" +%s 2>/dev/null || echo 0)
    fi
    if (( rec_ep < START_EPOCH )); then
      write_failure_record "$sig_rc" "terminated by signal $OUTER_SIGNAL"
      notify_wd "Backup failed ($ROLE)" "terminated by signal $OUTER_SIGNAL"
      ping_healthcheck "/fail"
    fi
    exit "$sig_rc"
  }
  trap 'outer_on_signal TERM 143' TERM
  trap 'outer_on_signal INT 130' INT
  trap 'outer_on_signal HUP 129' HUP

  rc=0
  BOX_BACKUP_IN_TIMEOUT=1 \
  BOX_BACKUP_STARTED="$STARTED" \
  BOX_BACKUP_START_EPOCH="$START_EPOCH" \
  timeout --kill-after=60s "$LIMIT" "${BASH:-bash}" "$0" "$@" &
  CHILD_PID=$!
  wait "$CHILD_PID" || rc=$?

  elapsed=$(( $(date +%s) - START_EPOCH ))
  if (( rc == 124 || (rc == 137 && elapsed >= LIMIT - 2) )); then
    log "ERROR: backup timed out after ${LIMIT}s (rc=$rc)"
    # Clean up stage only if no other process now holds the role lock.
    if ( exec 8>"$LOCK_FILE"; flock -n 8 ) 2>/dev/null; then
      rm -rf "$STAGE"
    fi
    write_failure_record 124 "timeout"
    notify_wd "Backup failed ($ROLE)" "timed out after ${LIMIT}s (rc=$rc)"
    ping_healthcheck "/fail"
    exit 124
  elif (( rc == 137 )); then
    log "ERROR: backup process killed (SIGKILL, rc=137)"
    if ( exec 8>"$LOCK_FILE"; flock -n 8 ) 2>/dev/null; then
      rm -rf "$STAGE"
    fi
    write_failure_record 137 "killed (SIGKILL)"
    notify_wd "Backup failed ($ROLE)" "killed (SIGKILL, rc=137)"
    ping_healthcheck "/fail"
    exit 137
  fi
  exit "$rc"
fi

# --- Inner execution (inside timeout process group) ---
RESULT_RECORDED=0
SKIP_RECORD=0
STAGE_OWNED=0
STDERR_APPENDED=0

inner_on_signal() {
  set +e
  local sig=$1 sig_rc=$2
  local elapsed=$(( $(date +%s) - START_EPOCH ))
  if (( elapsed >= LIMIT - 2 )); then
    # Timeout is firing; let the outer supervisor record "timeout" and notify once.
    SKIP_RECORD=1
    exit "$sig_rc"
  fi
  log "ERROR: received signal $sig (rc=$sig_rc)"
  if (( ! RESULT_RECORDED && ! SKIP_RECORD )); then
    RESULT_RECORDED=1
    write_failure_record "$sig_rc" "terminated by signal $sig"
    notify_wd "Backup failed ($ROLE)" "terminated by signal $sig"
    ping_healthcheck "/fail"
  fi
  exit "$sig_rc"
}

cleanup_and_exit() {
  local exit_rc=$?
  set +e
  if (( STAGE_OWNED && ! STDERR_APPENDED )) && [[ -s $STAGE/bk.stderr ]]; then
    cat "$STAGE/bk.stderr" >> "$LOG_FILE" 2>/dev/null || true
    STDERR_APPENDED=1
  fi
  if (( STAGE_OWNED )); then
    rm -rf "$STAGE"
  fi
  if (( ! RESULT_RECORDED && ! SKIP_RECORD )); then
    RESULT_RECORDED=1
    local rec_rc=$exit_rc
    (( rec_rc == 0 )) && rec_rc=1
    log "ERROR: unexpected exit (rc=$rec_rc)"
    write_failure_record "$rec_rc" "unexpected exit"
    notify_wd "Backup failed ($ROLE)" "unexpected exit (rc=$rec_rc)"
    ping_healthcheck "/fail"
  fi
}

trap 'inner_on_signal TERM 143' TERM
trap 'inner_on_signal INT 130' INT
trap 'inner_on_signal HUP 129' HUP
trap cleanup_and_exit EXIT

DEFAULT_PASS_FILE=${BOX_BACKUP_PASSPHRASE_FILE:-$H/.config/box-backup/passphrase}
if [[ -z ${RESTIC_PASSWORD_FILE:-} && -r $DEFAULT_PASS_FILE ]]; then
  export RESTIC_PASSWORD_FILE=$DEFAULT_PASS_FILE
fi
if [[ -n ${RESTIC_PASSWORD_FILE:-} ]]; then
  unset RESTIC_PASSWORD_COMMAND || true
elif [[ -n ${BOX_BACKUP_PASSPHRASE:-} ]]; then
  export RESTIC_PASSWORD_COMMAND='printenv BOX_BACKUP_PASSPHRASE'
else
  log "ERROR: RESTIC_PASSWORD_FILE / BOX_BACKUP_PASSPHRASE not set"
  RESULT_RECORDED=1
  write_failure_record 2 "RESTIC_PASSWORD_FILE / BOX_BACKUP_PASSPHRASE not set"
  notify_wd "Backup failed ($ROLE)" "RESTIC_PASSWORD_FILE / BOX_BACKUP_PASSPHRASE not set"
  ping_healthcheck "/fail"
  exit 2
fi

export RESTIC_REPOSITORY=${RESTIC_REPOSITORY:-"$DEFAULT_REPO"}

# Fixed role lock independent of XDG_RUNTIME_DIR.
exec 9>"$LOCK_FILE"
if ! flock -w "${BOX_BACKUP_LOCK_WAIT:-0}" 9; then
  log "another run active ($ROLE)"
  SKIP_RECORD=1
  exit 75
fi
ping_healthcheck "/start"

# Fixed, private staging directory under role's state dir (owned only after lock is held).
STAGE_OWNED=1
rm -rf "$STAGE"
mkdir -p "$STAGE/dbsnap" "$STAGE/sysfiles" "$STAGE/pkglist"
chmod 700 "$STAGE" "$STAGE/dbsnap" "$STAGE/sysfiles" "$STAGE/pkglist"
: > "$STAGE/excludes.unreadable"

# Helper to stage a single root-readable file into $STAGE/sysfiles<abs_path> with mode 0600.
stage_sudo_file() {
  local sf=$1
  mkdir -p "$STAGE/sysfiles$(dirname "$sf")"
  if sudo -n cat "$sf" | tee "$STAGE/sysfiles$sf" >/dev/null; then
    chmod 600 "$STAGE/sysfiles$sf"
    return 0
  fi
  rm -f "$STAGE/sysfiles$sf"
  return 1
}

# Preserve the root-only SSH recovery directory and its original ownership in a private archive.
stage_ssh_recovery() {
  local archive="$STAGE/sysfiles/watchdog-recovery-ssh.tar"
  if sudo -n flock -s -w 10 /run/watchdog-ssh-recovery.lock \
       tar --numeric-owner -C /home/box/.local/share/watchdog-recovery -cf - ssh > "$archive" 2>/dev/null \
       && chmod 600 "$archive" \
       && tar -tf "$archive" >/dev/null 2>&1; then
    return 0
  fi
  rm -f "$archive"
  return 1
}

# Consistent copies of *.db/*.sqlite under $1 into $STAGE/dbsnap/<abs path>
snapshot_dbs() {
  [[ -d $1 ]] || return 0
  python3 - "$1" "$STAGE/dbsnap" <<'PY'
import os, sys, sqlite3, shutil

root, dest = sys.argv[1], sys.argv[2]
SKIP_DIRS = {
    'node_modules', '.venv', 'venv', '.cache', 'cache', '__pycache__',
    'hermes-agent', 'tools', 'installs', 'audio_cache', 'image_cache',
    'apps', 'logs', 'sdk-tmp', 'telemetry', 'plugins',
}
for d, dirs, files in os.walk(root):
    dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
    for f in files:
        if not (f.endswith('.db') or f.endswith('.sqlite')):
            continue
        if f.startswith('search-index.db'):
            continue
        src = os.path.join(d, f)
        out = dest + src
        os.makedirs(os.path.dirname(out), exist_ok=True)
        try:
            with open(src, 'rb') as fh:
                is_sqlite = fh.read(16) == b'SQLite format 3\x00'
        except OSError:
            continue
        if is_sqlite:
            try:
                s = sqlite3.connect(f'file:{src}?mode=ro', uri=True, timeout=60)
                t = sqlite3.connect(out)
                s.backup(t)
                t.close()
                s.close()
            except Exception as e:
                print(f"[box-restic] WARN: sqlite backup failed for {src}: {e}", file=sys.stderr)
        else:
            try:
                shutil.copy2(src, out)
            except OSError as e:
                print(f"[box-restic] WARN: copy failed for {src}: {e}", file=sys.stderr)
PY
}

snapshot_dbs "$H/sand-data"
snapshot_dbs "$H/.beeper/profiles"
snapshot_dbs "$H/.hermes"
snapshot_dbs "$H/.codex"
snapshot_dbs "$H/.local/share/briefs-mirror"

# Stage root-readable-only system files via sudo -n so restic backs them up cleanly (no rc=3).
for sf in /etc/sudoers.d/guest "/etc/sudoers.d/<USER>"; do
  if sudo -n test -f "$sf" 2>/dev/null; then
    stage_sudo_file "$sf" || log "WARN: failed staging $sf"
  else
    log "SKIP (missing or unreadable via sudo): $sf"
  fi
done

# 2026-12-28: /etc/ssh (guest-sshd host keys + config), the guest/<USER>/coding home dirs and
# the account databases are outside /home/box and were lost in the rollback. Stage sudo copies.
for sf in /etc/ssh/sshd_guest.conf /etc/ssh/ssh_host_ed25519_key /etc/ssh/ssh_host_ed25519_key.pub \
          /etc/ssh/ssh_host_ecdsa_key /etc/ssh/ssh_host_ecdsa_key.pub /etc/ssh/ssh_host_rsa_key /etc/ssh/ssh_host_rsa_key.pub \
          /etc/passwd /etc/group; do
  if sudo -n test -f "$sf" 2>/dev/null; then
    stage_sudo_file "$sf" || log "WARN: failed staging $sf"
  fi
done
# 2026-12-28 COS-33: sudoers drop-ins, apt sources, and global package inventories.
for sf in /etc/sudoers /etc/sudoers.d/box /etc/sudoers.d/sand-host /etc/apt/sources.list; do
  if sudo -n test -f "$sf" 2>/dev/null; then
    stage_sudo_file "$sf" || log "WARN: failed staging $sf"
  fi
done
if sudo -n test -d /etc/apt/sources.list.d 2>/dev/null; then
  mkdir -p "$STAGE/sysfiles/etc/apt/sources.list.d"
  sudo -n tar -C /etc/apt/sources.list.d -cf - . 2>/dev/null | tar -C "$STAGE/sysfiles/etc/apt/sources.list.d" -xf - 2>/dev/null || true
fi
if command -v npm >/dev/null 2>&1; then
  npm ls -g --depth=0 > "$STAGE/pkglist/npm-global.txt" 2>/dev/null || true
fi
if command -v pip3 >/dev/null 2>&1; then
  pip3 list --user --format=freeze > "$STAGE/pkglist/pip-user.txt" 2>/dev/null || true
fi

for hd in /home/guest "/home/<USER>" /home/coding /var/tmp/coding-drop "/var/tmp/<drop-dir>"; do
  if sudo -n test -d "$hd" 2>/dev/null; then
    mkdir -p "$STAGE/sysfiles$(dirname "$hd")"
    sudo -n tar -C "$(dirname "$hd")" -cf - "$(basename "$hd")" 2>/dev/null | tar -C "$STAGE/sysfiles$(dirname "$hd")" -xf - 2>/dev/null || true
    sudo -n chown -R box "$STAGE/sysfiles$hd" 2>/dev/null || true
  fi
done

# Generate reproducible package lists into fixed staging dir.
if command -v apt-mark >/dev/null 2>&1; then
  apt-mark showmanual | sort > "$STAGE/pkglist/apt-manual.txt"
fi
if command -v dpkg >/dev/null 2>&1; then
  dpkg --get-selections > "$STAGE/pkglist/dpkg-selections.txt"
fi

PATHS=(
  /workspace
  "$H/agent-data"
  "$H/sand-data"
  "$H/reference"
  "$H/cli-config"
  "$H/.bashrc"
  "$H/.profile"
  "$H/bin"
  "$H/.beeper"
  "$H/.config"
  "$H/.claude"
  "$H/.claude.json"
  "$H/.mcp-auth"
  "$H/.ssh"
  "$H/secrets"
  "$H/.hermes"
  "$H/.gnupg"
  "$H/.aws"
  "$H/.gitconfig"
  "$H/peer-link"
  "$H/ops"
  "$H/.local/bin"
  "$H/.local/share"
  "$H/.codex"
  "$H/.gemini"
  "$H/.cursor"
  /etc/ssh/sshd_guest.conf
  "$H/src"
  "$H/.local/state"
  "$H/.local/lib"
  "$H/repo-sync-backups"
  "$H/backups"
  "$H/.agents"
  "$H/.android"
  "$H/.bash_history"
  "$H/.bun"
  "$H/.cargo"
  "$H/.cline"
  "$H/.codexbar"
  "$H/.expo"
  "$H/.graft"
  "$H/.npm"
  "$H/.opencli"
  "$H/.semgrep"
  "$H/Applications"
  "$H/Downloads"
  "$H/attic"
  "$STAGE/dbsnap"
  "$STAGE/sysfiles"
  "$STAGE/pkglist"
)

EX=()
SCAN_PATHS=()
for p in "${PATHS[@]}"; do
  if [[ -e $p || -L $p ]]; then
    EX+=("$p")
    case $p in
      "$STAGE"/*) ;;
      *) SCAN_PATHS+=("$p") ;;
    esac
  else
    log "SKIP (missing): $p"
  fi
done

OTHER_STAGE="$H/.local/state/box-restic-secondary/stage"
[[ $ROLE == secondary ]] && OTHER_STAGE="$H/.local/state/box-restic/stage"

cat > "$STAGE/excludes" <<X
/workspace/backups
/workspace/scratch
/workspace/scratch-img
/workspace/box-restore-scratch
/workspace/cos*-restore-*
/workspace/box-canary.*
$H/sand-data/telemetry
$H/sand-data/plugin-data/*/venv
$H/sand-data/plugins/marketplaces/**/.git
$H/sand-data/search-index.db*
$H/sand-data/*.db
$H/sand-data/*.db-wal
$H/sand-data/*.db-shm
$H/sand-data/**/*.db
$H/sand-data/**/*.db-wal
$H/sand-data/**/*.db-shm
$H/sand-data/*.lock
$H/.beeper/apps
$H/.beeper/logs
$H/.beeper/run
$H/.beeper/profiles/*/*/logs
$H/.beeper/profiles/*/*/sdk-tmp
$H/.beeper/profiles/**/*.db
$H/.beeper/profiles/**/*.db-wal
$H/.beeper/profiles/**/*.db-shm
$H/.hermes/hermes-agent
$H/.hermes/tools
$H/.hermes/cache
$H/.hermes/installs
$H/.hermes/audio_cache
$H/.hermes/image_cache
$H/.hermes/logs
$H/.hermes/models
$H/.hermes/*.db
$H/.hermes/*.db-wal
$H/.hermes/*.db-shm
$H/.hermes/*.lock
$H/.gnupg/S.*
$H/.codex/*.sqlite
$H/.codex/*.sqlite-wal
$H/.codex/*.sqlite-shm
$H/.codex/*.lock
$H/.codex/tmp
$H/.codex/log
$H/.gemini/antigravity-cli/cache
$H/.gemini/antigravity-cli/log
$H/.gemini/antigravity-cli/bin
$H/.gemini/antigravity/bin
$H/.gemini/antigravity-cli/daemon
$H/.cursor/plugins/cache
$H/.config/google-chrome/Crash Reports
$H/.local/share/tailscale/dns-cache
$H/.local/share/uv
$H/.local/share/cursor-agent
$H/.local/share/codexbar-cli
$H/.local/share/antigravity-acp
$H/.local/share/briefs-mirror/*.db
$H/.local/share/briefs-mirror/*.db-wal
$H/.local/share/briefs-mirror/*.db-shm
$H/.local/share/briefs-mirror/*.lock
$H/.local/share/briefs-mirror/mirror-*
$H/.local/bin/agy
$H/.local/bin/beeper
$H/.local/bin/gh
$H/.local/bin/gitleaks
$H/.local/bin/just
$H/.local/bin/rclone
$H/.local/bin/restic
$H/.local/bin/secretspec
$H/.local/bin/shellcheck
$H/.local/bin/tailscale
$H/.local/bin/tailscaled
$H/.local/bin/tailscaled.bak-*
$H/.local/bin/tea
$H/.local/bin/yt-dlp
node_modules
target
.venv
venv
__pycache__
.cache
.pytest_cache
.mypy_cache
.ruff_cache
*.sock
tailscaled.log*.txt
$H/.local/state/box-restic/stage-restored-67f5cb76
$H/.local/state/box-backup-locks
$OTHER_STAGE
$STAGE/bk.json
$STAGE/bk.stderr
$STAGE/prune.stderr
$STAGE/excludes
$STAGE/excludes.unreadable
$STAGE/unreadable.json
$H/.cargo/registry
$H/.cargo/git
$H/.npm/_cacache
$H/.bun/install/cache
X

# Generic unreadable scan across included paths (excluding symlinks and static excludes).
# Covers unreadable platform files (including sand-data secrets): stages regular files readable via
# sudo -n into $STAGE/sysfiles<abs_path> (mode 600) and excludes originals; excludes unreadable dirs
# and files that sudo -n cannot read and records them as unreadable_excluded.
STAGED_UNREADABLE_FILES=()
UNREADABLE_EXCLUDED_PATHS=()

if (( ${#SCAN_PATHS[@]} > 0 )); then
  mapfile -d '' -t UNREADABLE_CANDS < <(
    find "${SCAN_PATHS[@]}" \
      \( -name node_modules -o -name target -o -name .venv -o -name venv -o -name __pycache__ \
         -o -name .cache -o -name .pytest_cache -o -name .mypy_cache -o -name .ruff_cache \
         -o -path "$STAGE" -o -path "$OTHER_STAGE" \
         -o -path /workspace/backups -o -path /workspace/scratch -o -path /workspace/scratch-img \
         -o -path "$H/.cargo/registry" -o -path "$H/.cargo/git" \
         -o -path "$H/.npm/_cacache" -o -path "$H/.bun/install/cache" \
         -o -path "$H/.hermes/hermes-agent" -o -path "$H/.hermes/tools" -o -path "$H/.hermes/cache" \
         -o -path "$H/.beeper/apps" -o -path "$H/.local/share/uv" \) -prune \
      -o -type l -prune \
      -o -type d \( ! -readable -o ! -executable \) -print0 -prune \
      -o -type f ! -readable -print0 2>/dev/null || true
  )

  if (( ${#UNREADABLE_CANDS[@]} > 0 )); then
    mapfile -d '' -t UNREADABLE_FILTERED < <(
      python3 - "$STAGE/excludes" "${UNREADABLE_CANDS[@]}" <<'PY'
import fnmatch, os, re, sys

excl_file = sys.argv[1]
cands = sys.argv[2:]

patterns = []
with open(excl_file, 'r', encoding='utf-8', errors='replace') as fh:
    for raw in fh:
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        patterns.append(line)

def glob_to_regex(pat):
    # Convert restic-style glob with ** support to regex matching full path or prefix.
    i, n = 0, len(pat)
    out = ['^']
    while i < n:
        if pat[i:i+2] == '**':
            if i + 2 < n and pat[i+2] == '/':
                out.append('(?:.*/)?')
                i += 3
            else:
                out.append('.*')
                i += 2
        elif pat[i] == '*':
            out.append('[^/]*')
            i += 1
        elif pat[i] == '?':
            out.append('[^/]')
            i += 1
        else:
            out.append(re.escape(pat[i]))
            i += 1
    out.append('(?:/.*)?$')
    return re.compile(''.join(out))

compiled = []
for p in patterns:
    if '/' not in p:
        compiled.append(('base', p))
    elif '*' in p or '?' in p or '[' in p:
        compiled.append(('regex', glob_to_regex(p)))
    else:
        compiled.append(('prefix', p.rstrip('/')))

def is_excluded(path):
    parts = path.strip('/').split('/')
    for kind, val in compiled:
        if kind == 'base':
            if any(fnmatch.fnmatchcase(part, val) for part in parts):
                return True
        elif kind == 'prefix':
            if path == val or path.startswith(val + '/'):
                return True
        else:
            if val.match(path):
                return True
    return False

seen = set()
for c in cands:
    if not c or c in seen:
        continue
    seen.add(c)
    if not is_excluded(c):
        sys.stdout.write(c + '\0')
PY
    )

    for u in "${UNREADABLE_FILTERED[@]}"; do
      [[ -n $u ]] || continue
      if [[ -d $u && ! -L $u ]]; then
        printf '%s\n' "$u" >> "$STAGE/excludes.unreadable"
        if [[ $H == /home/box && $u == /home/box/.local/share/watchdog-recovery/ssh ]] && stage_ssh_recovery; then
          STAGED_UNREADABLE_FILES+=("$u")
          log "staged unreadable directory via sudo: $u"
        else
          UNREADABLE_EXCLUDED_PATHS+=("$u")
          log "WARN: excluded unreadable directory: $u"
        fi
      elif [[ -f $u && ! -L $u ]]; then
        if sudo -n test -r "$u" 2>/dev/null && stage_sudo_file "$u"; then
          printf '%s\n' "$u" >> "$STAGE/excludes.unreadable"
          STAGED_UNREADABLE_FILES+=("$u")
          log "staged unreadable file via sudo: $u"
        else
          printf '%s\n' "$u" >> "$STAGE/excludes.unreadable"
          UNREADABLE_EXCLUDED_PATHS+=("$u")
          log "WARN: excluded unreadable file (cannot stage via sudo): $u"
        fi
      fi
    done
  fi
fi

STAGED_UNREADABLE_COUNT=${#STAGED_UNREADABLE_FILES[@]}
UNREADABLE_EXCLUDED_COUNT=${#UNREADABLE_EXCLUDED_PATHS[@]}
STAGED_UNREADABLE_JSON=$(jq -cn --args '$ARGS.positional[0:20]' "${STAGED_UNREADABLE_FILES[@]}")
UNREADABLE_EXCLUDED_JSON=$(jq -cn --args '$ARGS.positional[0:20]' "${UNREADABLE_EXCLUDED_PATHS[@]}")

EXF_ARGS=(--exclude-file "$STAGE/excludes")
if [[ -s $STAGE/excludes.unreadable ]]; then
  EXF_ARGS+=(--exclude-file "$STAGE/excludes.unreadable")
fi

log "backup -> $RESTIC_REPOSITORY (${#EX[@]} paths, staged_unreadable=$STAGED_UNREADABLE_COUNT, unreadable_excluded=$UNREADABLE_EXCLUDED_COUNT)"
rc=0
restic backup --retry-lock 10m --json --quiet --tag box --host grok-bot-box --group-by host,tags \
  "${EXF_ARGS[@]}" "${EX[@]}" > "$STAGE/bk.json" 2> "$STAGE/bk.stderr" || rc=$?

if [[ -s $STAGE/bk.stderr ]]; then
  cat "$STAGE/bk.stderr" >> "$LOG_FILE" 2>/dev/null || true
fi
STDERR_APPENDED=1

# Parse summary JSON from stdout and collect errors from BOTH stdout JSON and stderr.
SUM=$(jq -c 'select(.message_type=="summary")' "$STAGE/bk.json" 2>/dev/null | tail -n 1 || true)
ERR_REPORT=$(python3 - "$STAGE/bk.json" "$STAGE/bk.stderr" "$rc" <<'PY'
import json, re, sys

stdout_path, stderr_path, rc = sys.argv[1], sys.argv[2], int(sys.argv[3])
errors = []
seen = set()
plain_stderr = []

def add_err(item, msg):
    item = (item or "").strip()
    msg = (msg or "").strip()
    if not item and not msg:
        return
    key = (item, msg)
    if key not in seen:
        seen.add(key)
        errors.append({"item": item, "message": msg})

def extract_from_obj(obj):
    if not isinstance(obj, dict):
        return False
    if obj.get("message_type") == "error":
        item = obj.get("item") or ""
        err = obj.get("error")
        if isinstance(err, dict):
            err_msg = err.get("message") or ""
        elif err is not None:
            err_msg = str(err)
        else:
            err_msg = ""
        msg = obj.get("message") or err_msg
        add_err(item, msg)
        return True
    return True  # recognized JSON object

err_re = re.compile(r'(?i)(error|permission denied|fatal|failed|cannot|no such file|unable to)')

for path, is_stderr in ((stdout_path, False), (stderr_path, True)):
    try:
        fh = open(path, 'r', encoding='utf-8', errors='replace')
    except OSError:
        continue
    with fh:
        for raw in fh:
            line = raw.strip()
            if not line:
                continue
            parsed = False
            if line.startswith('{'):
                try:
                    obj = json.loads(line)
                    parsed = extract_from_obj(obj)
                except Exception:
                    parsed = False
            if not parsed and is_stderr:
                plain_stderr.append(line)
                if err_re.search(line):
                    add_err("", line)

if not errors and (rc == 3 or (rc != 0 and plain_stderr)):
    for line in plain_stderr:
        add_err("", line)
if not errors and rc == 3:
    add_err("", "restic exited with rc=3 (incomplete backup)")

print(json.dumps({"count": len(errors), "errors": errors[:20]}))
PY
)
ERR_COUNT=$(jq -r '.count' <<< "$ERR_REPORT")
ERRS=$(jq -c '.errors' <<< "$ERR_REPORT")

if (( rc != 0 && rc != 3 )); then
  log "ERROR: restic backup failed rc=$rc (errors=$ERR_COUNT)"
  RESULT_RECORDED=1
  write_failure_record "$rc" "restic backup failed (rc=$rc)" "$ERR_COUNT" "$ERRS"
  notify_wd "Backup failed ($ROLE)" "restic backup exited rc=$rc (errors=$ERR_COUNT)"
  ping_healthcheck "/fail"
  exit "$rc"
fi

if (( rc == 3 )); then
  log "WARNING: restic backup exited with rc=3 (incomplete/unreadable files: $ERR_COUNT)"
  jq -r '.[] | "  [rc3-error] \(.item): \(.message)"' <<< "$ERRS" | head -n 30 | while IFS= read -r l; do
    log "$l"
  done
fi

# Missing summary recovery: look up newest matching snapshot created at or after START_EPOCH.
RECOVERED_SUMMARY=false
SNAP_ID=""
if [[ -n $SUM ]]; then
  SNAP_ID=$(jq -r '.snapshot_id // empty' <<< "$SUM")
fi

if [[ -z $SUM || -z $SNAP_ID ]]; then
  log "WARN: restic produced no summary JSON (rc=$rc); attempting snapshot recovery from repo"
  REC_JSON=$(timeout 120 restic --no-lock snapshots --json --tag box --host grok-bot-box 2>>"$LOG_FILE" || true)
  REC_INFO=$(python3 -c '
import json, sys
from datetime import datetime
start_ep = int(sys.argv[1]) - 5
try:
    snaps = json.load(sys.stdin)
except Exception:
    sys.exit(0)
if not isinstance(snaps, list):
    sys.exit(0)
best = None
best_ep = -1.0
for s in snaps:
    t = s.get("time") or ""
    try:
        ep = datetime.fromisoformat(t).timestamp()
    except Exception:
        continue
    if ep >= start_ep and ep > best_ep:
        best_ep = ep
        best = s
if best is not None:
    bid = best.get("id") or best.get("short_id") or ""
    btime = best.get("time") or ""
    print(f"{bid}\t{btime}")
' "$START_EPOCH" <<< "$REC_JSON")
  if [[ -n $REC_INFO ]]; then
    IFS=$'\t' read -r SNAP_ID REC_TIME <<< "$REC_INFO"
    RECOVERED_SUMMARY=true
    SUM='{}'
    log "recovered snapshot from repo: snapshot_id=$SNAP_ID time=$REC_TIME"
  else
    log "ERROR: restic produced no summary JSON (rc=$rc) and no matching snapshot found in repo"
    RESULT_RECORDED=1
    write_failure_record 1 "restic produced no summary JSON (rc=$rc)" "$ERR_COUNT" "$ERRS"
    notify_wd "Backup failed ($ROLE)" "restic backup produced no summary JSON (rc=$rc) and recovery found none"
    ping_healthcheck "/fail"
    exit 1
  fi
fi

# forget/prune at most once per 20 hours (72000 s) per repo; failures must NOT hide saved snapshot.
# Before forget/prune, remove STALE restic locks only ("restic unlock", never --remove-all).
# After a cleanup failure, back off: do not retry (or re-alert) until 20 h after the failed attempt.
CLEANUP_OK=true
CLEANUP_ERROR=""
PRUNE_INTERVAL=72000
CLEANUP_FAIL_STAMP="${PRUNE_STAMP}-failed"
DO_PRUNE=1
now_ep=$(date +%s)
if [[ -r $PRUNE_STAMP ]]; then
  last_prune_ep=$(tr -d '[:space:]' < "$PRUNE_STAMP" 2>/dev/null || echo 0)
  if [[ $last_prune_ep =~ ^[0-9]+$ ]]; then
    prune_age=$(( now_ep - last_prune_ep ))
    if (( prune_age >= 0 && prune_age < PRUNE_INTERVAL )); then
      DO_PRUNE=0
      log "skip forget/prune (last prune $((prune_age/3600))h ago, <20h)"
    fi
  fi
fi
if (( DO_PRUNE )) && [[ -r $CLEANUP_FAIL_STAMP ]]; then
  last_fail_ep=$(tr -d '[:space:]' < "$CLEANUP_FAIL_STAMP" 2>/dev/null || echo 0)
  if [[ $last_fail_ep =~ ^[0-9]+$ ]]; then
    fail_age=$(( now_ep - last_fail_ep ))
    if (( fail_age >= 0 && fail_age < PRUNE_INTERVAL )); then
      DO_PRUNE=0
      log "skip forget/prune (last cleanup attempt failed $((fail_age/60))m ago; backing off until 20h after it)"
    fi
  fi
fi

if (( DO_PRUNE )); then
  log "forget/prune"
  unlock_rc=0
  restic unlock > /dev/null 2> "$STAGE/prune.stderr.unlock" || unlock_rc=$?
  if [[ -s $STAGE/prune.stderr.unlock ]]; then
    cat "$STAGE/prune.stderr.unlock" >> "$LOG_FILE" 2>/dev/null || true
  fi
  if (( unlock_rc != 0 )); then
    log "WARN: restic unlock (stale locks only) exited rc=$unlock_rc; continuing with forget/prune"
  fi
  rm -f "$STAGE/prune.stderr.unlock"
  prune_rc=0
  restic forget --retry-lock 10m --quiet --tag box --group-by host,tags \
    --keep-hourly 48 --keep-daily 14 --keep-weekly 8 --prune > /dev/null 2> "$STAGE/prune.stderr" || prune_rc=$?
  if [[ -s $STAGE/prune.stderr ]]; then
    cat "$STAGE/prune.stderr" >> "$LOG_FILE" 2>/dev/null || true
  fi
  if (( prune_rc == 0 )); then
    date +%s > "$PRUNE_STAMP"
    rm -f "$CLEANUP_FAIL_STAMP"
  else
    CLEANUP_OK=false
    date +%s > "$CLEANUP_FAIL_STAMP"
    prune_tail=$(tail -n 3 "$STAGE/prune.stderr" 2>/dev/null | tr '\n' ' ' | sed 's/[[:space:]]\+/ /g')
    CLEANUP_ERROR="forget/prune failed rc=$prune_rc${prune_tail:+: $prune_tail}"
    log "WARN: $CLEANUP_ERROR (snapshot $SNAP_ID was saved); next cleanup attempt in about 20h"
  fi
fi

# Repo stats: failure is tolerated and keeps previous repo_total_size_bytes.
PREV_TOTAL=$(read_prev_repo_total)
TOTAL=""
if stats_raw=$(timeout 180 restic --no-lock stats --mode raw-data --json 2>>"$LOG_FILE"); then
  TOTAL=$(jq -r 'if (.total_size | type) == "number" then .total_size else empty end' <<< "$stats_raw" 2>/dev/null || true)
fi
if [[ -z $TOTAL ]]; then
  log "WARN: restic stats failed; keeping previous repo_total_size_bytes (${PREV_TOTAL:-null})"
  TOTAL=${PREV_TOTAL:-null}
fi

HAS_WARNINGS=false
if (( rc == 3 || UNREADABLE_EXCLUDED_COUNT > 0 )); then
  HAS_WARNINGS=true
fi

FINISH_TS=$(date -Is)
SUMMARY_JSON=$(jq -n \
  --arg ts "$FINISH_TS" \
  --arg started "$STARTED" \
  --arg role "$ROLE" \
  --arg snap "$SNAP_ID" \
  --arg cleanup_error "$CLEANUP_ERROR" \
  --argjson s "$SUM" \
  --argjson total "$TOTAL" \
  --argjson rc "$rc" \
  --argjson warnings "$HAS_WARNINGS" \
  --argjson err_count "$ERR_COUNT" \
  --argjson errs "$ERRS" \
  --argjson staged_cnt "$STAGED_UNREADABLE_COUNT" \
  --argjson staged_list "$STAGED_UNREADABLE_JSON" \
  --argjson unrd_cnt "$UNREADABLE_EXCLUDED_COUNT" \
  --argjson unrd_list "$UNREADABLE_EXCLUDED_JSON" \
  --argjson cleanup_ok "$CLEANUP_OK" \
  --argjson recovered "$RECOVERED_SUMMARY" \
  '{
    timestamp: $ts,
    started: $started,
    last_success: $ts,
    exit_code: $rc,
    ok: ($rc == 0),
    warnings: $warnings,
    snapshot_id: $snap,
    role: $role,
    recovered_summary: $recovered,
    data_added_bytes: ($s.data_added // null),
    data_added_packed_bytes: ($s.data_added_packed // null),
    files_new: ($s.files_new // null),
    files_changed: ($s.files_changed // null),
    total_bytes_processed: ($s.total_bytes_processed // null),
    repo_total_size_bytes: $total,
    error_count: $err_count,
    errors: $errs,
    staged_unreadable: $staged_cnt,
    staged_unreadable_files: $staged_list,
    unreadable_excluded: $unrd_cnt,
    unreadable_excluded_paths: $unrd_list,
    cleanup_ok: $cleanup_ok,
    cleanup_error: (if $cleanup_error != "" then $cleanup_error else null end)
  }')

RESULT_RECORDED=1
write_last_run_atomic "$SUMMARY_JSON"
printf '%s\n' "$SUMMARY_JSON"

if [[ $CLEANUP_OK == false ]]; then
  notify_wd "Backup cleanup failed ($ROLE)" "snapshot=$SNAP_ID saved, but $CLEANUP_ERROR"
fi

if (( rc == 3 )); then
  SAMPLE=$(jq -r '[.[0:5][] | (if .item != "" then .item else .message end)] | join(", ")' <<< "$ERRS")
  notify_wd "Backup warning ($ROLE, rc=3)" "snapshot=$SNAP_ID errors=$ERR_COUNT unreadable_excluded=$UNREADABLE_EXCLUDED_COUNT sample=[$SAMPLE]"
  ping_healthcheck "/3"
  exit 3
fi

if (( UNREADABLE_EXCLUDED_COUNT > 0 )); then
  USAMPLE=$(jq -r '.[0:5] | join(", ")' <<< "$UNREADABLE_EXCLUDED_JSON")
  log "WARNING: snapshot=$SNAP_ID saved, but $UNREADABLE_EXCLUDED_COUNT unreadable path(s) could not be staged and were excluded: $USAMPLE"
  notify_wd "Backup warning ($ROLE): unreadable excluded" "snapshot=$SNAP_ID excluded=$UNREADABLE_EXCLUDED_COUNT sample=[$USAMPLE]"
else
  log "backup succeeded snapshot=$SNAP_ID"
  notify_wd "Backup succeeded ($ROLE)" "snapshot=$SNAP_ID"
fi

ping_healthcheck ""
exit 0
