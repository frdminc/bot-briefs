# restic backup of the box → Google Drive (trial, runs alongside box-backup.sh)

Status (2026-10-21): tools installed, script written and smoke-tested against a throwaway local repo.
**Blocked: rclone has no Google Drive OAuth token yet.** The existing nightly backup is untouched:
/home/box/bin/box-backup.sh, Drive folder "Grok Bot backups" (<FOLDER_ID_BACKUPS>).

- Binaries: ~/.local/bin/restic (0.19.1), ~/.local/bin/rclone (v1.75.2)
- Repo: `rclone:gdrive:Grok Bot restic` (rclone creates the folder on `restic init`)
- Password: env BOX_BACKUP_PASSPHRASE via RESTIC_PASSWORD_COMMAND='printenv BOX_BACKUP_PASSPHRASE'.
  LOSE IT = LOSE THE REPO.
- Script: /home/box/bin/box-restic-backup.sh. It backs up, runs forget --keep-daily 14 --keep-weekly 8 --prune,
  and prints JSON (snapshot_id, data_added_bytes, data_added_packed_bytes, repo_total_size_bytes, …).
- Coverage: the union of box-backup.sh's plain and secret sets with the same excludes, and SQLite DBs
  (sand-data, .beeper/profiles) taken as online-backup snapshots in a private mktemp dir
  (/tmp/box-restic-stage.XXXXXXXX/dbsnap). Because that path changes each run, backup and forget both use
  --group-by host,tags so parent-snapshot matching and retention still work. /workspace files that match credential patterns are NOT excluded
  here (they were excluded from the old plain archive only because it was unencrypted).

## Remaining step (operator)
1. On the Mac: `brew install rclone` then `rclone authorize "drive"`, sign in as the Google account, and copy the
   JSON token it prints ({"access_token":...,"refresh_token":...}).
2. Paste it through a secret request (box env secret, e.g. RCLONE_GDRIVE_TOKEN). Never paste it in chat.
3. The agent then runs:
   `umask 077; printf '[gdrive]\ntype = drive\nscope = drive\ntoken = %s\n' "$RCLONE_GDRIVE_TOKEN" >> ~/.config/rclone/rclone.conf`
   (writes the token into the 0600 rclone config via a shell builtin, so it never appears in any process's argv;
   avoid `rclone config create ... token="$TOKEN"`, which puts it on the command line), then `rclone lsd gdrive:`, `restic init`, two backups,
   `restic check`, a restore test, and adds a nightly cron/routine.

## Smoke test (local repo /tmp, since deleted)
first backup 448 MB processed → 125 MB packed; unchanged re-run added ~0.13 MB; check: no errors; restore of
~/bin + ~/.bashrc: byte-identical.

## Restore
`restic -r "rclone:gdrive:Grok Bot restic" restore latest --target / [--include PATH]`

## Security notes (repo version)
- The old `box-backup.sh` "plain" archive is **not encrypted**. Retire it in favour of restic (which encrypts
  everything), or set `BOX_BACKUP_ENCRYPT_PLAIN=1` so it is gpg-encrypted like the secrets archive.
- Give gpg and restic a **dedicated passphrase file** readable only by the backup job's user
  (`chmod 600`; `BOX_BACKUP_PASSPHRASE_FILE`, `RESTIC_PASSWORD_FILE`), not an env var that every agent on the box
  inherits. Use different passphrases for the two tools, and keep a copy offline: lose it = lose the backups.
- `box-restic-backup.sh` uses `mktemp -d` for its staging dir and a private lock dir instead of fixed `/tmp` paths.
- `SECRET_RE` in `box-backup.sh` also catches Telegram bot tokens, Slack/Discord webhook URLs, webhook keys and
  generic Bearer/token/Basic auth headers.

## Backup reliability update (late December 2026)

This section supersedes older schedule, lock and restore notes above. Identifying host names, account names and snapshot ids are left out.

### Retired plain archives
- `box-backup.sh` (legacy unencrypted tar archives) is retired. It now prints a retirement message and exits 1. Use `box-restic-backup.sh`.
- A daily cleanup job removes only the old `/workspace/backups/box-backup-YYYYMMDD-HHMM.tar.gz` archives and their `.part-NN` pieces.

### Secondary repository (independent of Google Drive)
- A second restic repository lives on a separate VPS over SFTP (`sftp:<backup-vps>:/root/<box>-restic`), reached over SSH, preferring the tailnet. It uses the same restic password as the primary.
- `box-restic-backup-secondary.sh` runs `box-restic-backup.sh` with `RESTIC_REPOSITORY` set to the secondary repo, so includes, excludes and retention match. The role is auto-detected from `RESTIC_REPOSITORY` / `BOX_BACKUP_ROLE`.
- Each role has its own state dir (`~/.local/state/box-restic`, `box-restic-secondary`, `box-restic-critical`), staging dir, log, lock and `last-run.json`. Locks are fixed paths under `~/.local/state/box-backup-locks/`, not per-session `XDG_RUNTIME_DIR`. A busy lock exits 75, which the scheduled wrappers treat as success.

### Schedule
- Monit calls `wd-backup-primary`, `wd-backup-secondary` and `wd-backup-critical` every 10 cycles (about 5 min). Each wrapper uses elapsed time since the last success: primary >= 55 min, secondary >= 115 min, critical >= 13 min. After a failed attempt, retry no sooner than 15 min.
- Critical state: every 15 min, `box-restic-critical.sh`, primary repo, tag `critical` (shared agent data, agents, user memory, workflows, `~/.local/state`, backup and monit config). Critical skips caused by a busy lock are recorded; if the last critical success is older than 45 min, the skip exits 1 and alerts.
- Retention for tag `box`: keep-hourly 48, keep-daily 14, keep-weekly 8. Tag `critical`: keep-hourly 48, keep-daily 14, keep-weekly 4.

### Coverage
- Also backed up: `~/src`, `~/.local/state` (rollback marker, watchdog state), `~/.local/lib`, `~/repo-sync-backups`, `~/backups`, `~/Applications`, `~/Downloads`, `~/attic`, `~/.bash_history`, and tool dirs under `~/`.
- Root-readable-only system files are staged via `sudo -n` into the staging `sysfiles/` dir: platform secret files, `/etc/ssh` host keys and the guest sshd config, `/etc/passwd`, `/etc/group`, `/etc/sudoers*`, apt sources, and the other Unix accounts' home and drop directories. Package lists (`npm ls -g`, `pip3 list --user`, `apt-mark showmanual`, `dpkg --get-selections`) are staged too.
- Deliberately not backed up: the browser profile, module and toolchain caches, and platform image content under `/usr/local` and most of `/etc`.

### Errors and cleanup
- Per-file errors are counted from both stdout JSON and stderr, so `error_count` is no longer 0 when restic exits 3.
- Unreadable files are staged if `sudo -n` can read them; otherwise they are excluded and recorded as `unreadable_excluded`, which sets `warnings`.
- If restic exits 0 or 3 without summary JSON, the script looks up the newest matching snapshot created since the run started (`recovered_summary: true`).
- forget/prune runs at most once per 20 h per repo. Before it, `restic unlock` removes only stale locks (never `--remove-all`). If cleanup fails, the snapshot is still recorded as saved with `cleanup_ok: false`, one alert is sent, and the next cleanup attempt waits 20 h.
- restic calls use `--retry-lock`; listings and monitors use `--no-lock`.

### Restore
- `/home/box/bin/box-restore.sh [--repo primary|secondary] [--snapshot latest|ID] [--critical-only] [--target DIR] [--paths-only] [--list] [--apply-system] [--merge-home=missing|replace] [--merge-home-dry-run]`.
- Default (`latest`): newest snapshot tagged `box` (full) in the chosen repo; if a `critical` snapshot is newer, it is overlaid on top. The secondary repo has no `critical` snapshots. `--snapshot ID` restores exactly that snapshot.
- Default target is a scratch dir under `/workspace/scratch`, which is excluded from backups. The script refuses `--target /`, `/home`, `/home/box`, `/etc`, `/usr`.
- Default is a dry run for package and system-file steps; `--apply-system` applies them. `--merge-home=missing` (default) restores only files missing from live `/home/box`; `--merge-home=replace` first moves differing live files aside. Live-only files are never deleted.
- Do not use bare `restic restore latest`, which can pick a critical-only snapshot.
- A cold-start procedure for a wiped box is kept with `box-restore.sh` on the secondary host and on Drive. Those copies contain no secrets.

### Monitors (two independent checks)
- `backup-freshness` (hourly) reads repo snapshots: primary `box` <= 2.5 h, primary any tag <= 1.5 h, secondary <= 4.5 h.
- `backup-monitor` (hourly) reads the jobs' own local run records, independent of repository snapshot times: primary 2.5 h, secondary 4.5 h, critical 1 h, canary 8 days, plus prolonged critical skipping.
- Weekly canary (Sunday 06:20): `box-backup-canary.sh` restores a few canary files from the latest snapshot of each repo into scratch, runs `restic check`, and compares the restored backup script with `restic dump`. It uses `--no-lock` so a concurrent backup does not fail it.
- Rollback detection: a scan compares a local generation marker with off-box copies and records `/home/box/.local/state/rollback-detected` when the box is older than the off-box state. After a rollback, list snapshots and choose deliberately before restoring.

### External dead-man's switch (Healthchecks.io)
- URL files (0600, dir 0700): `~/.config/box-backup/healthcheck-url` (primary), `healthcheck-url-secondary`, `healthcheck-url-rollback`. Never log or echo the URLs.
- Primary and secondary backups send `/start` after taking the lock, a success ping at the end, `/fail` on failure, and `/3` on rc=3 warnings. A run that exits because another run holds the lock does not ping. Critical backups do not ping, so they cannot hide a missed full backup.
- The rollback scan pings its check on ok runs, and `/fail` when a rollback is detected or while the rollback marker remains. If neither off-box mirror is reachable it sends no ping, so the check goes late and alerts.

## Backup recovery update (2026-12-30)

This section supersedes the earlier note that the secondary repository prefers the tailnet.

- **Secondary SSH route:** if the userspace tailscaled daemon restarts after a box pause, it can interrupt an in-flight SFTP upload. The secondary backup therefore uses the VPS's SSH route at `<backup-vps>`, keeping the same pinned host key. The tailnet route remains available as an override.
- **Retries and stale locks:** before each secondary run, remove only stale restic locks with `restic unlock` (never `--remove-all`). If the SSH connection is lost, wait 20 seconds, remove stale locks, and retry once.
- **Separate critical lock:** critical backups use their own `~/.local/state/box-backup-locks/critical.lock`, so a primary backup that starts at the same time (for example, after a box pause) does not make the critical backup skip. restic itself allows concurrent backups to one repository; forget/prune takes the exclusive lock and waits with `--retry-lock`.
- **Recovery alerts:** a successful critical backup with clean cleanup sends a success notification, which closes an earlier failure alert.
- **SSH recovery data:** both primary and secondary full backups save the root-only SSH recovery directory `/home/box/.local/share/watchdog-recovery/ssh` as a private archive (mode 0600), preserving ownership and permissions. The original directory is unchanged. If staging fails, the backup reports the excluded directory as a warning. `box-restore.sh --apply-system` restores this archive before starting Monit and the watchdog, only if the destination does not exist.
- **GitHub CLI credentials:** encrypted full backups include the GitHub CLI configuration and the global Git configuration. Critical backups also include the private GitHub CLI recovery copy. Treat these backups as secret.
