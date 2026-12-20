"""Read-only Linux/Android resource metrics; no external programs or dependencies."""
import math
import os
import sys
from pathlib import Path
import threading
import time


def read_text(path):
    try:
        return Path(path).read_text(encoding='ascii', errors='replace')
    except OSError:
        return ''


def cpu_ticks():
    # Linux aggregate counters, excluding guest time (already included in user/nice).
    for line in read_text('/proc/stat').splitlines():
        if line.startswith('cpu '):
            try:
                fields = [int(n) for n in line.split()[1:9]]
                if len(fields) >= 4 and min(fields) >= 0:
                    return sum(fields), sum(fields[3:5])  # idle + iowait
            except ValueError:
                pass
            break
    return None


def cpu_percent(before, after):
    if before is None or after is None:
        return None
    total = after[0] - before[0]
    idle = after[1] - before[1]
    if total <= 0 or not 0 <= idle <= total:
        return None
    return round(100 * (total - idle) / total, 1)


def meminfo(text):
    fields = {}
    for line in text.splitlines():
        name, sep, rest = line.partition(':')
        parts = rest.split()
        if sep and len(parts) == 2 and parts[1] == 'kB':
            try:
                value = int(parts[0])
                if value >= 0:
                    fields[name] = value * 1024
            except ValueError:
                pass
    return fields


def memory_metrics(fields):
    total = fields.get('MemTotal')
    available = fields.get('MemAvailable')
    source = 'MemAvailable'
    if total and available is None and all(k in fields for k in ('MemFree', 'Buffers', 'Cached')):
        available = fields['MemFree'] + fields['Buffers'] + fields['Cached']
        available += fields.get('SReclaimable', 0) - fields.get('Shmem', 0)
        available = max(0, min(total, available))
        source = 'estimated (free + reclaimable cache)'
    if not total or available is None or not 0 <= available <= total:
        available = None
    return total, available, source


def size(n):
    if n is None:
        return 'Unavailable'
    n = float(n)
    for unit in ('B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB'):
        if n < 1024 or unit == 'PiB':
            return f'{n:.1f} {unit}' if unit != 'B' else f'{n:.0f} B'
        n /= 1024


def duration(seconds):
    if seconds is None or not math.isfinite(seconds) or seconds < 0:
        return 'Unavailable'
    minutes = int(seconds // 60)
    days, minutes = divmod(minutes, 1440)
    hours, minutes = divmod(minutes, 60)
    return (f'{days}d ' if days else '') + f'{hours}h {minutes}m'


def card(ident, title, value, detail, percent=None):
    return dict(id=ident, title=title, value=value, detail=detail, percent=percent)


def capacity_card(ident, title, total, available, detail=''):
    if total is None or available is None or not 0 <= available <= total:
        return card(ident, title, 'Unavailable', (f'{size(total)} total; ' if total is not None else '') + detail)
    if total == 0:
        return card(ident, title, 'Not configured', detail)
    pct = round(100 * (total - available) / total, 1)
    return card(ident, title, f'{pct:.1f}% used', f'{size(available)} available / {size(total)} total' + (f' · {detail}' if detail else ''), pct)


def disk_card(ident, title, path):
    try:
        if not path.is_dir() or not os.access(path, os.R_OK | os.X_OK):
            raise OSError('path not accessible')
        s = os.statvfs(path)
        block_size = s.f_frsize or s.f_bsize
        total = s.f_blocks * block_size
        available = s.f_bavail * block_size
        if total <= 0 or not 0 <= available <= total:
            raise OSError('invalid capacity')
        pct = round(100 * (total - available) / total, 1)
        return card(ident, title, f'{pct:.1f}% used/reserved', f'{size(available)} available / {size(total)} total · {path}', pct)
    except OSError:
        return card(ident, title, 'Unavailable', f'{path} · missing or inaccessible')


def boot_uptime():
    try:
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    except (AttributeError, OSError, ValueError):
        try:
            return float(read_text('/proc/uptime').split()[0])
        except (ValueError, IndexError):
            return None


class ResourceMonitor:
    """Sample on demand, with a shared 2-second cache and serialized CPU deltas."""
    def __init__(self, root):
        self.root = Path(root)
        self.started = time.monotonic()
        self.android = sys.platform == 'android' or 'com.termux' in str(Path.home()) or bool(os.environ.get('TERMUX_VERSION'))
        if not self.android:
            try:
                self.android = Path('/sdcard').exists()
            except OSError:
                pass
        self.lock = threading.Lock()
        self.previous_cpu = cpu_ticks()
        self.previous_time = self.started
        self.previous_process = time.process_time()
        self.last_sample = None
        self.cached = []
        self.sampled_at = None

    def sample(self):
        with self.lock:
            t = time.monotonic()
            if self.last_sample is not None and t - self.last_sample < 2:
                return self.sampled_at, [dict(c) for c in self.cached]
            elapsed = t - self.previous_time
            ticks = cpu_ticks()
            process = time.process_time()
            pct = cpu_percent(self.previous_cpu, ticks) if elapsed >= 0.5 else None
            process_pct = round(100 * (process - self.previous_process) / elapsed, 1) if elapsed >= 0.5 else None
            if elapsed >= 0.5 or ticks is None:
                self.previous_cpu, self.previous_time, self.previous_process = ticks, t, process
            try:
                cores = os.cpu_count()
            except OSError:
                cores = None
            cpu_detail = f'{cores} logical CPUs' if cores else 'CPU count unavailable'
            if pct is not None:
                cpu_detail += f' · {100-pct:.1f}% idle (includes I/O wait)'
            else:
                cpu_detail += ' · sampling or OS access restricted'
            cards = [card('cpu', 'System CPU', f'{pct:.1f}% busy' if pct is not None else 'Unavailable', cpu_detail, pct)]
            m = meminfo(read_text('/proc/meminfo'))
            total, available, source = memory_metrics(m)
            cards.append(capacity_card('ram', 'RAM', total, available, source if available is not None else 'OS memory data unavailable'))
            cards.append(capacity_card('swap', 'Swap', m.get('SwapTotal'), m.get('SwapFree'), 'Includes compressed swap where enabled'))
            cards.append(disk_card('storage', 'Job data storage', self.root))
            cards.append(disk_card('home', 'Home storage', Path.home()))
            if self.android:
                cards.append(disk_card('shared', 'Android shared storage', Path('/sdcard')))
            try:
                loads = os.getloadavg()
                load = ' / '.join(f'{v:.2f}' for v in loads) if all(math.isfinite(v) and v >= 0 for v in loads) else 'Unavailable'
            except (OSError, AttributeError):
                load = 'Unavailable'
            cards.append(card('load', 'Load average', load, '1 / 5 / 15 minutes · not a CPU percentage'))
            rss = meminfo(read_text('/proc/self/status')).get('VmRSS')
            cards.append(card('manager', 'Manager process', size(rss), (f'{process_pct:.1f}% of one CPU core' if process_pct is not None else 'CPU sampling') + ' · excludes child jobs'))
            cards.append(card('uptime', 'Uptime', duration(boot_uptime()), f'Manager running: {duration(t-self.started)}'))
            self.last_sample, self.sampled_at, self.cached = t, time.time(), cards
            return self.sampled_at, [dict(c) for c in cards]

    def snapshot(self, workers, counts):
        sampled_at, cards = self.sample()
        running = counts.get('running', 0)
        free = max(0, workers - running)
        cards.insert(0, card('workers', 'Worker availability', f'{free} / {workers} free', f'{running} running · {counts.get("queued", 0)} queued', min(100, round(100 * running / workers, 1))))
        return {'sampled_at': sampled_at, 'cards': cards}
