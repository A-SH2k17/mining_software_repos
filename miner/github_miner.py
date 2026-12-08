"""GitHub issues, pull requests, PR commits, comments, reviews and review comments."""

import logging

import requests

from .utils import progress

log = logging.getLogger("mine")

GITHUB_API = "https://api.github.com"

# GitHub file status -> schema change_type
CHANGE_TYPES = {"added": "added", "modified": "modified", "removed": "deleted", "renamed": "renamed",
                "copied": "copied", "changed": "mode_changed", "unchanged": "modified"}
REVIEW_STATES = {"APPROVED": "approved", "CHANGES_REQUESTED": "changes_requested",
                 "COMMENTED": "commented", "DISMISSED": "dismissed"}


def _remaining(limit, count):
    return None if limit is None else limit - count


class GitHubMiner:
    def __init__(self, store, http, repo):
        self.store = store
        self.http = http
        self.repo = repo
        self.base = f"{GITHUB_API}/repos/{repo}"

    def _count(self, query):
        """Total number of issues/PRs from the search API (only for the progress bar)."""
        try:
            return self.http.get(f"{GITHUB_API}/search/issues",
                                 {"q": f"repo:{self.repo} {query}", "per_page": 1}).json()["total_count"]
        except (requests.HTTPError, KeyError):
            return None

    @staticmethod
    def _todo(pr_numbers, checkpoint, step):
        """PRs this step still has to handle (a resumed run skips the finished ones)."""
        done = checkpoint.done_prs(step)
        if done:
            log.info("%s: %d PRs already done, skipping them", step, len(done & set(pr_numbers)))
        return [n for n in pr_numbers if n not in done]

    # ---- issues and pull requests
    def fetch_github_issues(self, max_issues=None):
        """GitHub issues (the /issues endpoint also returns PRs, those are skipped)."""
        count = 0
        bar = progress(total=self._count("is:issue"), limit=max_issues, desc="github issues", unit="issue")
        try:
            for item in self.http.paginate(f"{self.base}/issues", {"state": "all"}):
                if "pull_request" in item:
                    continue
                if max_issues is not None and count >= max_issues:
                    break
                assignee = self.store.github_identity(item["assignee"]) if item.get("assignee") else None
                self.store.insert_github_issue(
                    str(item["number"]), item.get("title"), item.get("body"), item.get("state"),
                    item.get("created_at"), item.get("closed_at"), assignee,
                    self.store.github_identity(item.get("user")))
                count += 1
                bar.update()
        except requests.HTTPError as err:  # 410 Gone when issues are disabled for the repo
            log.warning("github issues not available: %s", err)
        bar.close()
        log.info("github issues: done, %d issues", count)

    def fetch_github_pull_req(self, max_prs=None):
        """Pull requests (newest first). Merged PRs get merged_by and their squash commit."""
        count = 0
        prs = self.http.paginate(f"{self.base}/pulls", {"state": "all"}, max_items=max_prs)
        for pr in progress(prs, total=self._count("is:pr"), limit=max_prs, desc="pull requests", unit="pr"):
            is_merged = pr.get("merged_at") is not None
            merged_by_id = merge_sha = None
            if is_merged:
                detail = self.http.get(pr["url"]).json()  # list endpoint lacks merged_by
                if detail.get("merged_by"):
                    merged_by_id = self.store.github_identity(detail["merged_by"])
                merge_sha = detail.get("merge_commit_sha")
                # Usually already stored by GitMiner; otherwise take it from GitHub
                if merge_sha and not self._store_commit(merge_sha, in_main=True):
                    merge_sha = None
            self.store.insert_pull_request(
                pr["number"], self.store.github_identity(pr.get("user")), merged_by_id, merge_sha,
                pr.get("title"), pr.get("body"), pr.get("state"), pr.get("created_at"), pr.get("closed_at"),
                pr.get("merged_at"), is_merged)
            count += 1
        log.info("prs: done, %d pull requests", count)

    # ---- commits
    def fetch_github_commit(self, pr_numbers, checkpoint):
        """Original commits of each PR (merged or not) + their file changes. Max 250 commits per PR."""
        count = 0
        bar = progress(self._todo(pr_numbers, checkpoint, "commits"), desc="pr commits", unit="pr")
        for number in bar:
            for c in self.http.paginate(f"{self.base}/pulls/{number}/commits"):
                if self._store_commit(c["sha"], in_main=False):
                    self.store.insert_pr_commit(number, c["sha"])
                    count += 1
            checkpoint.mark_pr("commits", number)
            bar.set_postfix(commits=count)
        log.info("commits: done, %d PR commits", count)

    def _store_commit(self, sha, in_main):
        """Fetch one commit with its file changes. Returns False if GitHub does not know it."""
        if sha in self.store.shas:
            self.store.insert_commit(sha, None, None, None, None, None, in_main)  # only updates in_main_history
            return True
        try:
            data = self.http.get(f"{self.base}/commits/{sha}").json()
        except requests.HTTPError as err:
            log.warning("commit %s not available: %s", sha, err)
            return False
        git = data["commit"]
        # Identities first: other workers must see them, so they are not created inside the transaction
        author_id = self.store.git_identity(git["author"]["name"], git["author"]["email"], data.get("author"))
        committer_id = self.store.git_identity(git["committer"]["name"], git["committer"]["email"],
                                               data.get("committer"))
        with self.store.transaction():  # commit + its file changes, all or nothing
            if self.store.insert_commit(sha, git["message"], author_id, git["author"]["date"],
                                        committer_id, git["committer"]["date"], in_main):
                # Note: GitHub returns at most 300 files per commit on this endpoint
                for f in data.get("files", []):
                    status = f["status"]
                    self.store.insert_file_change(
                        sha,
                        f.get("previous_filename") or (None if status == "added" else f["filename"]),
                        None if status == "removed" else f["filename"],
                        f.get("additions"), f.get("deletions"),
                        CHANGE_TYPES.get(status, "modified"))
        return True

    # ---- comments and reviews
    def fetch_github_comments(self, pr_numbers, checkpoint, max_comments=None):
        """Conversation comments of PRs and GitHub issues (/issues/{n}/comments covers both)."""
        parents = ([("pr", n) for n in self._todo(pr_numbers, checkpoint, "comments")]
                   + [("issue", k) for k in sorted(self.store.issues["github"])])
        count = 0
        bar = progress(parents, desc="comments", unit="pr/issue")
        for kind, number in bar:
            remaining = _remaining(max_comments, count)
            if remaining is not None and remaining <= 0:
                break
            for c in self.http.paginate(f"{self.base}/issues/{number}/comments", max_items=remaining):
                self.store.insert_comment(
                    "github", c["id"], self.store.github_identity(c.get("user")), c.get("body"),
                    c.get("created_at"),
                    issue_source="github" if kind == "issue" else None,
                    issue_key=str(number) if kind == "issue" else None,
                    pr_number=number if kind == "pr" else None)
                count += 1
            if kind == "pr":
                checkpoint.mark_pr("comments", number)
            bar.set_postfix(comments=count)
        bar.close()
        log.info("comments: done, %d comments", count)

    def fetch_github_review(self, pr_numbers, checkpoint, max_reviews=None):
        """Review verdicts of each PR (pending reviews are skipped)."""
        count = 0
        bar = progress(self._todo(pr_numbers, checkpoint, "reviews"), desc="reviews", unit="pr")
        for number in bar:
            remaining = _remaining(max_reviews, count)
            if remaining is not None and remaining <= 0:
                break
            for r in self.http.paginate(f"{self.base}/pulls/{number}/reviews", max_items=remaining):
                state = REVIEW_STATES.get(r.get("state"))
                if state and self.store.insert_review(r["id"], number, self.store.github_identity(r.get("user")),
                                                      state, r.get("body"), r.get("submitted_at")):
                    count += 1
            checkpoint.mark_pr("reviews", number)
            bar.set_postfix(reviews=count)
        bar.close()
        log.info("reviews: done, %d reviews", count)

    def fetch_github_review_comments(self, pr_numbers, checkpoint, max_review_comments=None):
        """Inline code comments of each PR, attached to their review (oldest first, so replies resolve)."""
        count = 0
        bar = progress(self._todo(pr_numbers, checkpoint, "review_comments"), desc="review comments", unit="pr")
        for number in bar:
            remaining = _remaining(max_review_comments, count)
            if remaining is not None and remaining <= 0:
                break
            for c in self.http.paginate(f"{self.base}/pulls/{number}/comments",
                                        {"sort": "created", "direction": "asc"}, max_items=remaining):
                commit_sha = c.get("commit_id") if c.get("commit_id") in self.store.shas else c.get("original_commit_id")
                if self.store.insert_review_comment(
                        c["id"], c.get("pull_request_review_id"), self.store.github_identity(c.get("user")),
                        commit_sha, c.get("path"), c.get("line") or c.get("original_line"), c.get("body"),
                        c.get("created_at"), c.get("in_reply_to_id")):
                    count += 1
            checkpoint.mark_pr("review_comments", number)
            bar.set_postfix(review_comments=count)
        bar.close()
        log.info("review comments: done, %d review comments", count)
