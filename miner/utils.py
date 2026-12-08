"""Small shared helpers: dates, text clipping, bot detection, progress bars."""

import time
from datetime import datetime, timezone

from tqdm import tqdm

BOT_MARKERS = ("[bot]", "noreply@github.com", "dependabot", "github-actions", "tcbot")

# Set per project (see runner.py): every bar shows the project and gets its own terminal line
BAR_PREFIX = ""
BAR_POSITION = None


def to_dt(value):
    """ISO string / datetime -> naive UTC datetime (what MariaDB DATETIME expects)."""
    if value is None:
        return None
    if not isinstance(value, datetime):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            value = datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%f%z")  # Jira: 2015-02-03T10:00:00.000+0000
    if value.tzinfo:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


TEXT_MAX = 65535             # TEXT: 64 KB
MEDIUMTEXT_MAX = 16777215    # MEDIUMTEXT: 16 MB


def clip(text, max_bytes=TEXT_MAX):
    """Cut text to the column size (in bytes), without splitting a character."""
    if text is None:
        return None
    raw = text.encode("utf-8")
    return text if len(raw) <= max_bytes else raw[:max_bytes].decode("utf-8", "ignore")


def progress(iterable=None, total=None, limit=None, **kwargs):
    """tqdm bar; total is capped by --max (limit) so the bar ends where the step ends."""
    if limit is not None:
        total = limit if total is None else min(total, limit)
    kwargs["desc"] = f"{BAR_PREFIX} {kwargs.get('desc', '')}"
    # Own line per project; a finished bar is removed (the log line "done, N ..." keeps the result)
    return tqdm(iterable, total=total, dynamic_ncols=True, position=BAR_POSITION, leave=False, **kwargs)


def fmt_duration(seconds):
    """3725 -> '1h 02m 05s', 95 -> '1m 35s', 7 -> '7s'."""
    seconds = int(round(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h {minutes:02d}m {secs:02d}s"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def countdown(seconds, message):
    """Wait with a live bar that counts the remaining time down, e.g. 'GitHub rate limit, continuing in 12m 03s'."""
    seconds = int(round(seconds))
    if seconds <= 0:
        return
    end = time.time() + seconds
    message = f"{BAR_PREFIX} {message}"
    with tqdm(total=seconds, desc=f"{message} {fmt_duration(seconds)}", unit="s", dynamic_ncols=True,
              bar_format="⏳ {desc} |{bar}| {percentage:3.0f}%", position=BAR_POSITION, leave=False) as bar:
        while (left := end - time.time()) > 0:
            time.sleep(min(1, left))
            bar.n = min(seconds, int(seconds - max(left - 1, 0)))
            bar.set_description_str(f"{message} {fmt_duration(max(end - time.time(), 0))}", refresh=False)
            bar.refresh()


def is_bot(*values):
    return any(marker in (v or "").lower() for v in values for marker in BOT_MARKERS)
