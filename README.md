# Web Job Manager 1.3.0

A single-user, local-first browser dashboard for running Bash commands and scripts. Designed for Termux and Linux/Ubuntu. Uses Python 3.9+ and SQLite, with no pip dependencies. No root required. This release is not a public hosting platform or an isolated execution sandbox.

## Install on Termux

Download the ZIP to Android Downloads, then:

```bash
pkg install -y python bash unzip
termux-setup-storage
cd "$HOME"
unzip "$HOME/storage/downloads/WebJobManager-1.3.0.zip"
cd "$HOME/WebJobManager-1.3.0"
bash wjm.sh start
bash wjm.sh password
```

Grant storage permission when Android prompts. Open http://127.0.0.1:8770 in your browser. Enter the generated password. Use `termux-wake-lock` if available to help keep long-running jobs active; Android can still suspend or kill Termux, especially under battery management. Release it with `termux-wake-unlock` when finished. Do not put the SQLite data directory on shared Android storage.

## Upgrade from 1.2.0 or earlier

Version 1.3.0 adds 23 built-in templates and a save-only creation mode, while retaining job editing/deletion, the live resource panel and same-origin login fix. There is no new database schema change from 1.2.0. Older installations receive the existing additive ID-counter migration. Back up the data directory after stopping the old version (running jobs will be interrupted). Use your actual installed version directory in the first command.

```bash
cd "$HOME/WebJobManager-1.2.0"
bash wjm.sh stop && \
  cp -a "$HOME/.local/share/webjobmanager" "$HOME/webjobmanager-backup-$(date +%Y%m%d-%H%M%S)" && \
  cd "$HOME" && \
  unzip "$HOME/storage/downloads/WebJobManager-1.3.0.zip" && \
  cd "$HOME/WebJobManager-1.3.0" && bash wjm.sh start
```

Use the same WJM_DATA, WJM_PORT and WJM_WORKERS settings as before if customized. The default data directory remains unchanged; migration is automatic and does not reset your jobs or history. Close the old browser tab and sign in again. Open the server directly in a browser, not an embedded preview. If you must roll back, stop 1.3.0 and restore a pre-upgrade backup before starting an older release. Releases before 1.2.0 do not honor the ID counters and can reuse deleted IDs. Never run both against the same database.

## Ubuntu

```bash
sudo apt update
sudo apt install -y python3 bash unzip
unzip WebJobManager-1.3.0.zip
cd WebJobManager-1.3.0
bash wjm.sh start
bash wjm.sh password
```

For a remote Ubuntu machine, connect using an SSH tunnel from a trusted client: `ssh -N -L 8770:127.0.0.1:8770 USER@SERVER`. Keep both local and remote port numbers the same for Host-header validation. Then open http://127.0.0.1:8770 locally. Never run the manager as root or expose it directly to the Internet.

## CLI

```bash
bash wjm.sh start      # start in background
bash wjm.sh status     # status, PID and port
bash wjm.sh stop       # graceful shutdown; interrupts running jobs
bash wjm.sh serve      # run in foreground
bash wjm.sh password   # show local password; keep private
bash wjm.sh logs       # print server log path
```

Custom settings (stop the existing server before changing):

```bash
WJM_PORT=8771 WJM_WORKERS=3 bash wjm.sh start
```

`WJM_DATA` changes the persistent data directory. Set the same value for all management commands when using a nondefault directory. Defaults: port 8770, 2 workers, 1–16 configurable worker slots.

## Browser usage

Create a job with a descriptive name, a Bash command or multiline script, a working directory, priority (-100 through 100), timeout in seconds (0 means unlimited), and an optional recurring interval in minutes. Choose Queue immediately, Save only, or Schedule only (which requires a nonzero interval). Save only creates no run and leaves a nonzero interval paused until resumed. Recurring jobs can start immediately or at their next interval. Recurring automatic launches skip overlap and missed intervals; manual Run now actions may enqueue another run. Larger priorities run first when a worker is available. Running jobs are not preempted by high-priority jobs.

Examples (install the relevant tools separately):

```bash
df -h
find "$HOME" -maxdepth 2 -type f | head -100
bash "$HOME/scripts/backup.sh"
ffmpeg -i input.mp4 -c copy -movflags +faststart output.mp4
```

Use separate jobs for unrelated commands. Use foreground, noninteractive commands; stdin is closed. Do not use `sudo`, `nohup`, `setsid`, or background jobs with `&` inside a managed command if you expect cancellation to stop everything. Commands and logs may contain secrets: do not embed passwords or tokens in the command text. The run page shows the last 64 KiB of combined stdout/stderr, refreshed manually. Complete logs remain on disk. Cancel sends TERM to the process group, then KILL after a grace period. Processes that escape the group may survive. A hard kill of the manager can leave orphaned jobs; restart marks stale running records interrupted but does not kill unknown processes. Inspect before retrying.

## Built-in job templates (new in 1.3.0)

Open **Built-in job templates → Browse 23 job templates** on the dashboard (or `/templates`). Filter by category, select **Configure**, fill in server-side paths or a URL, and select **Preview editable job**. The generated command is fully editable, with the normal job name, working directory, priority, timeout and recurrence controls. **Save only** is the preview default. It creates a definition but no run or active schedule. Select **Queue immediately** to execute, or **Schedule only** with a positive interval to start after that interval. You can also run or edit a saved template from the main dashboard. Browsing and previewing never creates a job or executes a shell command. No default jobs are pre-enqueued during installation or migration.

| Category | Templates |
|---|---|
| System (4) | System information, memory/CPU snapshot, process list, package-upgrade check |
| Storage (5) | Filesystem capacity, largest files, largest directories, file type inventory, exact duplicate report |
| Backups (1) | Timestamped compressed directory backup |
| Database (2) | SQLite integrity check, SQLite online backup |
| Files (2) | SHA-256 checksum, recent log lines |
| Media (6) | ffprobe metadata, MP4 remux/fast start, H.264/AAC conversion, batch MP4 remux, JPEG screen captures at one frame per second, JPEG thumbnail |
| Downloads (3) | Direct HTTP(S) via curl, single-URL yt-dlp download, aria2 HTTP(S) download |

Core Python templates need no pip packages. Install optional tools only if you need their templates. In Termux:

```bash
pkg install -y coreutils procps ffmpeg curl aria2
```

Install yt-dlp separately using your preferred trusted distribution. On Ubuntu, the analogous packages can be installed through apt. Executable availability is checked on the manager server; this does not guarantee codecs, platform privileges, tool versions, or remote-site compatibility. Package update checking only lists upgrades from existing package metadata; it does not update repositories or install packages.

- Paths containing spaces and shell metacharacters are quoted when generated. Enter actual paths (such as `/sdcard/Download` or `~/storage/downloads`); the preview validates them. Output file parent directories must exist. Directory backup and SQLite backup can create their destination directory. Batch remux needs a different existing output directory. The screenshot template requires a new output directory. Select a backup directory outside the source tree. A general filesystem archive is not a consistent live database backup; use the SQLite-specific template for SQLite data.
- Storage reports include hidden files, skip directory symlinks, and never delete duplicates. Reports are observations, not snapshots: concurrently modified files and inaccessible paths may affect results. Large scans and backup archives can consume CPU, RAM and disk space. Check the live resource monitor before launching.
- FFmpeg conversion and remux preserve input files and use `-n` to refuse overwrite. The batch job skips existing outputs and reports failures. Compatible source codecs are required for lossless remux. H.264 conversion re-encodes and may lose quality; requires libx264 and AAC support. Direct downloads use exclusive file creation, and downloaders disable automatic overwrite where supported. Use only URLs and content you are authorized to download. Existing downloads may be skipped or resumed by the external downloader.
- A failed or canceled write job can leave partial output. Inspect files and logs before retrying. Fixed-output jobs are normally one-time jobs; repeated runs may fail or skip existing outputs. Timestamped backups create new archives each run and have no automatic retention or cleanup. No templates automatically erase, upgrade packages, expose the server, or launch on installation. Once a command is edited manually, these template safeguards no longer necessarily apply. Commands are not sandboxed.
- Saved generated commands are self-contained, with inline Python code where needed; they do not reference the versioned template module. Keep the Python executable and optional tools available. Optional tool commands do not install their own dependencies.

## Edit and delete jobs

In **Saved jobs and schedules**, select **Edit** to change the name, shell command, working directory, priority, timeout, recurring interval, or enabled state. The same form is accessible from **Run history** and each run detail page. **Save changes** updates the definition without creating a new run. The checked-by-default **Also update runs still queued when saving** option updates those queued command snapshots too; uncheck it to change future runs only. Already running and finished runs retain their original command, priority, timeout and other execution fields. If a worker claims a queued run before the edit commits, that run is treated as running and left unchanged. An unchanged active interval keeps its existing next-run time; changing the interval or enabling a paused schedule calculates the next time from saving. Setting the interval to zero stops recurrence. **Run now** uses the latest saved definition; **Run again** on finished history retries that original run's snapshot, not the edited definition.

- **Delete job** permanently removes a saved job, its schedule, all its queued runs and completed history, and corresponding output logs. It removes all associated runs existing at confirmation time. It cannot delete a job with a running instance. Pause recurring schedules, cancel any running instances, and wait for them to finish before deleting.
- **Delete run** permanently removes just one queued or completed run and its output log; a queued run removed this way will never be claimed. It leaves the saved definition, other runs, and recurring schedule intact. If a running instance must be removed, cancel it and wait for it to finish first.
- Both operations use a separate confirmation page and require the confirmation checkbox, an authenticated session, a CSRF token, and a same-origin request if an Origin header is present. A GET request never deletes records. Database writes serialize against worker claims, scheduling and retries, and check run state again when confirming. No user files produced by commands are deleted. There is no undo or trash. Deletion is logical SQLite record removal and file unlinking, not forensic secure erasure.
- Output-log cleanup runs after database commit. If filesystem permissions prevent removing a log, the browser reports its run ID; the database deletion still stands. Monotonic ID allocation prevents another run from inheriting a deleted run's log. A process crash during log cleanup can leave orphan logs; inspect the data logs directory if necessary. Keep backups if history matters.

## Live system resource panel

The dashboard includes a read-only resource panel. It shows initial server-rendered readings, then fetches `/api/resources` every three seconds while the tab is visible. Manual refresh is also available. System readings are shared in a two-second cache; worker counts are queried on each update. No job form fields are reset. The authenticated API and JavaScript are served from the same origin and no cross-origin access is enabled. A stale-data notice appears after a failed update; session expiry stops polling until you sign in again.

| Reading | Meaning |
|---|---|
| System CPU | Busy percentage across visible CPUs using `/proc/stat` deltas. Idle includes I/O wait; first sample may be unavailable. The logical CPU count is not a promise of usable cores. |
| RAM | Total and available memory, plus used percentage based on `MemAvailable`. Older kernels use a labeled cache-based estimate if sufficient fields exist. |
| Swap | Total, available and used swap, including zram where reported by the OS. Zero configured capacity displays Not configured. |
| Job data / home storage | Total filesystem capacity, bytes available to the manager's user, and percentage used or reserved. |
| Android shared storage | `/sdcard` filesystem capacity where accessible. Grant Android storage access with `termux-setup-storage` if needed. |
| Load average | 1-, 5-, and 15-minute system load, not a CPU percentage. |
| Manager process | Current resident memory and process CPU as a percentage of one logical CPU (may exceed 100% for multithreaded execution); excludes job subprocesses. |
| Uptime | System uptime and time since the manager started. |
| Worker availability | Configured slots, free slots, running jobs, queued jobs. |

Android may deny reads of `/proc/stat`, `/proc/meminfo` or other system-wide counters. Unavailable readings are shown as such, never fabricated as zero. This is also true of inaccessible storage paths. Storage cards can describe the same underlying filesystem, so do not sum them. Metrics reflect what the running OS exposes (including possible container/namespace limitations). CPU averages cover the elapsed period between samples; after inactivity the first update may span a longer interval. No root, Termux:API, or Python packages are required.

This release monitors resources only; it does not enforce memory/disk quotas, dynamically change worker counts, pause jobs at resource thresholds, collect historical charts, or measure each job's own process-tree resource usage. Worker slots indicate queue capacity, not a guarantee of sufficient CPU or RAM.

## Data and logs

Default state is `~/.local/share/webjobmanager/`:

- `jobs.sqlite3` — definitions, queue and execution history
- `logs/` — complete run output, `<run-id>.log`
- `server.log` — service messages
- `password.txt` — generated local password (private)

Back up the entire data directory after stopping the manager. Logs accumulate without automatic rotation; check available disk space periodically. The dashboard shows 200 latest job definitions and paginated run history. Automatic retries, dependencies/DAGs, cron calendar expressions, live streaming, OS boot integration and multi-user permissions are not included. This server is for local trusted use only; it runs commands with the current OS user's full privileges and cannot sandbox untrusted scripts.

## Test

`python test_jobmanager.py` runs a temporary local HTTP server and tests the same-origin referrer policy, same-origin POSTs, rejection of null and external origins, authorization, CSRF, host validation, command output, success/failure, retry, priority, cancellation, timeout, interval scheduling, graceful shutdown and persisted history. It also verifies authenticated resource endpoints, same-origin asset delivery, worker availability during queue activity, and rejection of unauthenticated/cross-origin metric requests. Run `python -m unittest -v test_crud test_resources test_jobmanager` to include edit/delete, ID migration, log cleanup failure, metric arithmetic, caching, storage and restricted-OS fallback tests. The HTTP integration test additionally checks edit forms, queued snapshots, unchanged historical snapshots, deletion confirmation, active-run protection, log removal and CSRF/cross-origin rejection. The test adjusts a scheduled timestamp in its temporary database to avoid waiting one minute. No existing user database is modified. Tested in the supplied Linux environment with Python 3.13; on-device Termux verification is still required. Browser automation was blocked by the test environment; the HTTP integration tests exercise the server-side behavior, not a real browser.

Template tests: `python -m unittest -v test_templates` checks all 23 commands with Bash syntax checking, path quoting, storage reports, archive/SQLite backups, invalid inputs, authentication, same-origin CSRF protection, preview safety and save/run/schedule behavior. Run `python -m unittest -v` for the complete suite. Separate local smoke tests exercised all six FFmpeg templates on a generated video and direct curl download/overwrite protection using a local HTTP server. yt-dlp and aria2 real-network transfers were not tested. Native Termux/browser execution is unverified.
