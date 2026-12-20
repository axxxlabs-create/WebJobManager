# Web Job Manager 1.3.0 — Fresh installation package

The application is the existing 1.3.0 release, including its 23 configurable job templates. This distribution adds an installer; there is no new application version or new database schema. No root, virtual environment, pip dependencies or separate web server are required.

## Termux: new installation

Download `WebJobManager-1.3.0-Fresh.zip` to Android Downloads. Run:

```bash
pkg install -y python bash unzip
termux-setup-storage
cd "$HOME" && unzip "$HOME/storage/downloads/WebJobManager-1.3.0-Fresh.zip" && cd "$HOME/WebJobManager-1.3.0-Fresh" && bash install.sh
```

Grant shared storage access when prompted. The archive is unpacked into Termux's private home, not Android shared storage. Use the URL printed by the installer (normally `http://127.0.0.1:8770`). Run `bash wjm.sh password` to get the private login password. The built-in job templates are at `/templates` after login. None run automatically on a newly initialized database.

Optional template dependencies can be installed at the same time using `bash install.sh --with-tools` on Termux, or separately using `pkg install -y coreutils procps ffmpeg curl aria2`. yt-dlp is optional and is not installed automatically. To initialize without launching workers, use `bash install.sh --no-start`.

## Existing installations

This installer never deletes your previous state. If the existing default database is found, its jobs, schedules and password are reused. An active instance holding the selected database lock must be stopped using its original launcher's `bash wjm.sh stop` before continuing. Stopping interrupts running jobs. Back up the entire private state directory after stopping, before starting the fresh package. Existing queued and recurring work may resume on start; use `--no-start` if you do not want workers to start yet. Do not run two versions against the same database. An unrelated process occupying the port will cause startup to fail; consult `server.log` or choose an unused port.

## Completely empty installation (keep old data)

From the extracted package, use a *new, unused* private directory and (if the old manager is running) an unused port:

```bash
export WJM_DATA="$(mktemp -d "$HOME/webjobmanager-fresh-data.XXXXXX")"
export WJM_PORT=8771
bash install.sh
bash wjm.sh password
printf 'Keep this data path for later: %s\n' "$WJM_DATA"
```

Open `http://127.0.0.1:8771`. Save the data path printed above and export that same path and port in future sessions before running any launcher command. Do not regenerate it each time. You can also set `WJM_WORKERS` (1–16; default 2). A separate state directory has independent credentials, empty job/history tables, and logs; it does not erase any old data.

## Ubuntu/Debian

As a regular user: `sudo apt install python3 bash unzip`, then extract the ZIP and `bash install.sh`. Optional template tools can be installed through apt (`coreutils procps ffmpeg curl aria2`). Never run this shell execution service as root. Keep it on loopback; remote access should use a trusted SSH tunnel. See README.md for complete details, security boundaries, and operating commands.

## Tests

`python3 -m unittest -v` tests the application using temporary databases. It does not require Android permissions or remote downloads. The installer is designed for Termux and Linux; this package is verified using Linux, not a physical Android device.
