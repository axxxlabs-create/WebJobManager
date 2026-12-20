#!/usr/bin/env bash
# Local-only fresh installer for Web Job Manager 1.3.0.
set -euo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
with_tools=0
start=1
for arg in "$@"; do
  case "$arg" in
    --with-tools) with_tools=1 ;;
    --no-start) start=0 ;;
    --help|-h)
      cat <<'HELP'
Usage: bash install.sh [--with-tools] [--no-start]
  --with-tools  Install optional FFmpeg/curl/aria2/coreutils/procps packages.
  --no-start    Initialize the database without starting a server or workers.
Environment: WJM_DATA (default ~/.local/share/webjobmanager),
             WJM_PORT (default 8770), WJM_WORKERS (default 2).
Existing state is preserved. For an empty installation, set WJM_DATA to a new
private directory and reuse it with all wjm.sh commands.
HELP
      exit 0 ;;
    *) printf 'Unknown option: %s\n' "$arg" >&2; exit 2 ;;
  esac
done
if [ "$(id -u)" -eq 0 ]; then
  echo 'Run as a regular user, not root. Jobs have your OS permissions.' >&2
  exit 1
fi
is_termux=0
if command -v pkg >/dev/null 2>&1 && [ -n "${PREFIX:-}" ] && [[ "$PREFIX" == */com.termux/files/usr ]]; then
  is_termux=1
fi
if ! command -v python3 >/dev/null 2>&1; then
  if (( is_termux )); then
    pkg install -y python
  else
    echo 'Python 3.9+ is required. On Ubuntu: sudo apt install python3 bash' >&2
    exit 1
  fi
fi
python3 - <<'PY'
import sys, sqlite3, fcntl
if sys.version_info < (3, 9):
    sys.exit('Python 3.9 or newer is required.')
print('Python:', sys.version.split()[0], '| SQLite:', sqlite3.sqlite_version)
PY
# Check data path, settings and active lock without starting workers.
python3 - <<'PY'
import os, sys
from pathlib import Path
from jobmanager import running
try:
    port = int(os.environ.get('WJM_PORT', '8770'))
    workers = int(os.environ.get('WJM_WORKERS', '2'))
    if not (1024 <= port <= 65535 and 1 <= workers <= 16):
        raise ValueError
except ValueError:
    sys.exit('WJM_PORT must be 1024–65535; WJM_WORKERS must be 1–16.')
root = Path(os.environ.get('WJM_DATA', str(Path.home()/'.local/share/webjobmanager'))).expanduser().resolve()
if any(root == Path(p) or Path(p) in root.parents for p in ('/sdcard','/storage','/mnt/media_rw','/mnt/runtime','/mnt/user','/mnt/pass_through')):
    sys.exit('Keep WJM_DATA in private internal storage, not Android shared storage.')
if root.exists() and running(root):
    sys.exit(f'An instance is already running with {root}. Stop it using its original wjm.sh before installing, or use a separate WJM_DATA and unused port.')
print('Data directory:', root)
if (root/'jobs.sqlite3').exists():
    print('Existing database found; preserving jobs, schedules, password and logs.')
    print('Starting this instance can resume existing queued and scheduled work.')
else:
    print('No existing database; initializing an empty job queue.')
PY
if (( with_tools )); then
  if (( is_termux )); then
    pkg install -y coreutils procps ffmpeg curl aria2
  else
    echo 'Optional Ubuntu tools: sudo apt install coreutils procps ffmpeg curl aria2' >&2
    echo 'Install them separately, then rerun without --with-tools.' >&2
    exit 1
  fi
fi
chmod u+x wjm.sh install.sh
# Initialize schema and credentials (no job execution until start).
bash wjm.sh status
if (( start )); then
  bash wjm.sh start
  printf '\nOpen the address printed above in your browser.\n'
else
  printf '\nInitialized only. To launch: bash wjm.sh start\n'
fi
printf 'Get your private login password: bash wjm.sh password\n'
printf 'Built-in templates are available after signing in.\n'
printf 'Stop: bash wjm.sh stop | Status: bash wjm.sh status\n'
printf 'Use the same WJM_DATA, WJM_PORT and WJM_WORKERS for future commands if customized.\n'
