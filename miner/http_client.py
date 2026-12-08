"""HTTP access to GitHub and Jira, including the shared paginate function."""

import logging
import time
from datetime import datetime

import requests

from .utils import countdown, fmt_duration

log = logging.getLogger("mine")

RETRY_STATUS = (429, 500, 502, 503, 504)
QUOTA_WARNINGS = (1000, 500, 100, 20)  # tell the user when the GitHub quota drops below these


class HttpClient:
    def __init__(self, github_token=None):
        self.session = requests.Session()
        self.github_headers = {"Accept": "application/vnd.github+json"}
        self.jira_headers = {"Accept": "application/json"}
        self.quota_remaining = None
        self.quota_limit = None
        self.quota_reset = None
        self._warned = set()
        if github_token:
            self.github_headers["Authorization"] = f"Bearer {github_token}"
        else:
            log.warning("no GitHub token: only 60 requests/hour, the GitHub steps will mostly wait")

    def get(self, url, params=None, headers=None, retries=5):
        """GET with retries on errors, and a live countdown while waiting for the GitHub rate limit."""
        headers = headers or self.github_headers
        source = "GitHub" if headers is self.github_headers else "Jira"
        attempt = 0
        while True:
            try:
                resp = self.session.get(url, params=params, headers=headers, timeout=60)
            except (requests.ConnectionError, requests.Timeout) as err:
                attempt += 1
                if attempt > retries:
                    raise
                log.warning("%s: network problem (%s), retry %d/%d", source, type(err).__name__, attempt, retries)
                countdown(5 * 2 ** (attempt - 1), f"{source} retry {attempt}/{retries} in")
                continue

            if source == "GitHub":
                self._track_quota(resp)
                wait = self._rate_limit_wait(resp)
                if wait is not None:  # rate limits do not count as failed attempts
                    countdown(wait, "GitHub rate limit, continuing in")
                    log.info("GitHub: rate limit wait over, continuing")
                    continue

            if resp.status_code in RETRY_STATUS:
                attempt += 1
                if attempt > retries:
                    log.error("%s: %s still failing after %d retries: %s", source, resp.status_code, retries, url)
                    resp.raise_for_status()
                wait = int(resp.headers.get("Retry-After", 5 * 2 ** (attempt - 1)))
                log.warning("%s: server answered %s, retry %d/%d", source, resp.status_code, attempt, retries)
                countdown(wait, f"{source} retry {attempt}/{retries} in")
                continue

            resp.raise_for_status()
            return resp

    def _rate_limit_wait(self, resp):
        """Seconds to wait if GitHub refused the request because of a rate limit, else None."""
        if resp.status_code not in (403, 429):
            return None
        if resp.headers.get("X-RateLimit-Remaining") == "0":
            reset = int(resp.headers.get("X-RateLimit-Reset", time.time() + 60))
            wait = max(reset - time.time() + 5, 5)
            log.warning("GitHub: hourly rate limit used up (%s requests). Waiting until %s (%s)",
                        resp.headers.get("X-RateLimit-Limit", "?"), datetime.fromtimestamp(reset).strftime("%H:%M:%S"),
                        fmt_duration(wait))
            return wait
        if "Retry-After" in resp.headers:  # secondary rate limit: too many requests too fast
            wait = int(resp.headers["Retry-After"])
            log.warning("GitHub: secondary rate limit (too many requests too fast), waiting %s", fmt_duration(wait))
            return wait
        return None

    def _track_quota(self, resp):
        """Remember the GitHub quota from the response headers and warn when it runs low."""
        if "X-RateLimit-Remaining" not in resp.headers or resp.headers.get("X-RateLimit-Resource") == "search":
            return
        self.quota_remaining = int(resp.headers["X-RateLimit-Remaining"])
        self.quota_limit = int(resp.headers.get("X-RateLimit-Limit", 0))
        self.quota_reset = int(resp.headers.get("X-RateLimit-Reset", 0))
        for threshold in QUOTA_WARNINGS:
            if self.quota_remaining <= threshold and threshold not in self._warned:
                self._warned.add(threshold)
                log.warning("GitHub: only %d of %d requests left this hour (resets at %s)",
                            self.quota_remaining, self.quota_limit, self.quota_reset_time())
                break
        if self.quota_remaining > max(QUOTA_WARNINGS):
            self._warned.clear()  # quota was reset, warn again next time it runs low

    def quota_reset_time(self):
        return datetime.fromtimestamp(self.quota_reset).strftime("%H:%M:%S") if self.quota_reset else "?"

    def quota_status(self):
        """Human-readable GitHub quota, e.g. '4211/5000 requests left, resets at 14:32:05'."""
        if self.quota_remaining is None:
            try:  # /rate_limit itself does not use up the quota
                self._track_quota(self.session.get("https://api.github.com/rate_limit",
                                                   headers=self.github_headers, timeout=30))
            except requests.RequestException:
                return "unknown"
        if self.quota_remaining is None:
            return "unknown"
        return f"{self.quota_remaining}/{self.quota_limit} requests left, resets at {self.quota_reset_time()}"

    def paginate(self, url, params=None, kind="github", max_items=None, items_key=None, page_size=100):
        """Yield items from a paginated GitHub or Jira endpoint, stopping after max_items.

        github: follows the Link: rel="next" header (page/per_page).
        jira:   uses startAt/maxResults/total; items are under items_key (default "issues").
        """
        params = dict(params or {})
        count = 0
        if kind == "github":
            params["per_page"] = page_size
            while url:
                resp = self.get(url, params, self.github_headers)
                data = resp.json()
                for item in (data[items_key] if items_key else data):
                    yield item
                    count += 1
                    if max_items is not None and count >= max_items:
                        return
                url = resp.links.get("next", {}).get("url")
                params = None  # the next URL already carries the query string
        elif kind == "jira":
            start = 0
            while True:
                data = self.get(url, {**params, "startAt": start, "maxResults": page_size}, self.jira_headers).json()
                items = data.get(items_key or "issues", [])
                for item in items:
                    yield item
                    count += 1
                    if max_items is not None and count >= max_items:
                        return
                start += len(items)
                if not items or start >= data.get("total", 0):
                    return
        else:
            raise ValueError(f"unknown kind {kind!r}")
