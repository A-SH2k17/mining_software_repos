"""Jira issues and their comments."""

import logging

from .links import extract_jira_keys
from .utils import progress

log = logging.getLogger("mine")

JIRA_API = "https://issues.apache.org/jira/rest/api/2"
FIELDS = "summary,description,status,created,resolutiondate,issuetype,priority,resolution," \
         "assignee,reporter,creator,comment"


def _name(field):
    return (field or {}).get("name")


class JiraMiner:
    def __init__(self, store, http, project):
        self.store = store
        self.http = http
        self.project = project

    def fetch_jira(self, max_issues=None):
        """Jira issues of the project (newest first) + their comments."""
        params = {"jql": f"project={self.project} ORDER BY created DESC", "fields": FIELDS}
        total = self.http.get(f"{JIRA_API}/search", {"jql": params["jql"], "maxResults": 0},
                              self.http.jira_headers).json().get("total")
        count = 0
        issues = self.http.paginate(f"{JIRA_API}/search", params, kind="jira",
                                    max_items=max_issues, items_key="issues")
        for issue in progress(issues, total=total, limit=max_issues, desc="jira issues", unit="issue"):
            self._store_issue(issue)
            count += 1
        log.info("jira: done, %d issues", count)

    def fetch_referenced_jira_issues(self):
        """Jira issues of the project that GitHub issues mention but that are not stored yet
        (fetch_jira only takes the newest --max issues), so the links step can link them."""
        mentioned = {key for _, text in self.store.load_github_issue_texts()
                     for key in extract_jira_keys(text, self.project)}
        missing = sorted(mentioned - self.store.issues["jira"], key=lambda k: int(k.split("-")[1]))
        if not missing:
            log.info("jira_refs: all %d mentioned Jira issues are already stored", len(mentioned))
            return
        count = 0
        for i in range(0, len(missing), 50):  # keep the JQL short
            # unknown keys (deleted issues, typos) are skipped by Jira instead of failing the query
            params = {"jql": f"key in ({', '.join(missing[i:i + 50])})", "fields": FIELDS, "validateQuery": "warn"}
            for issue in self.http.paginate(f"{JIRA_API}/search", params, kind="jira", items_key="issues"):
                if issue["key"].startswith(f"{self.project}-"):  # a moved issue comes back under its new key
                    self._store_issue(issue)
                    count += 1
        log.info("jira_refs: %d of %d mentioned Jira issues were missing, %d fetched",
                 len(missing), len(mentioned), count)

    def _store_issue(self, issue):
        key, f = issue["key"], issue["fields"]
        reporter = (self.store.jira_identity(f.get("reporter")) or self.store.jira_identity(f.get("creator"))
                    or self.store.identity("jira", "unknown"))
        self.store.insert_jira_issue(
            key, f.get("summary"), f.get("description"), _name(f.get("status")), f.get("created"),
            f.get("resolutiondate"), _name(f.get("issuetype")), _name(f.get("priority")),
            _name(f.get("resolution")), self.store.jira_identity(f.get("assignee")), reporter)
        self._store_comments(key, f.get("comment") or {})  # upserted, so re-runs add new comments

    def _store_comments(self, key, comment_field):
        comments = comment_field.get("comments", [])
        if comment_field.get("total", 0) > len(comments):  # search truncated them
            comments = self.http.paginate(f"{JIRA_API}/issue/{key}/comment", kind="jira", items_key="comments")
        for c in comments:
            author = self.store.jira_identity(c.get("author")) or self.store.identity("jira", "unknown")
            self.store.insert_comment("jira", c["id"], author, c.get("body"), c.get("created"),
                                      issue_source="jira", issue_key=key)
