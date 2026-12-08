"""All database writes for the multi-project schema (db/schema.sql).

One Store = one database connection for one project. Several Stores (one per worker process)
write at the same time; persons and identities are shared, so creating them is guarded by a
database-wide lock (GET_LOCK), and never happens inside an open transaction.
"""

import re
from contextlib import contextmanager

import mariadb  # official MariaDB Connector/Python, uses ? placeholders

from .utils import MEDIUMTEXT_MAX, clip, is_bot, to_dt

# Names the miner fills in for missing accounts (normalized); they say nothing about who the person is
PLACEHOLDER_NAMES = {"unknown", "deleteduser"}
# The same normalization as normalize_name(), done by the database
NORMALIZED_NAME_SQL = "REGEXP_REPLACE(LOWER(i.display_name), '[ ._-]', '')"
IDENTITY_LOCK = "msr_identity"


def normalize_name(name):
    """'Anton Vinogradov' / 'anton-vinogradov' -> 'antonvinogradov'."""
    return re.sub(r"[ ._-]", "", name.lower()) if name else ""


class Store:
    def __init__(self, db, project):
        """db: dict(host, port, user, password, database); project: miner.config.Project."""
        self.conn = mariadb.connect(**db, autocommit=True)
        self.conn.auto_reconnect = True  # long runs: reconnect if the connection drops
        self.cur = self.conn.cursor()
        self.cur.execute("SET NAMES utf8mb4")  # emojis etc. in commit messages and comments
        self.project = project
        self.pid = project.project_id
        self.identities = {}  # (source, key) -> identity_id
        self.person_of = {}   # identity_id -> person_id

        # Already stored keys, so the script can be re-run without duplicates / FK errors
        self.shas = self.first_column_values("SELECT sha FROM `commit`")  # SHAs are global
        self.issues = {
            "jira": self.first_column_values("SELECT `key` FROM issue WHERE project_id=? AND source='jira'",
                                             (self.pid,)),
            "github": self.first_column_values("SELECT `key` FROM issue WHERE project_id=? AND source='github'",
                                               (self.pid,))}
        self.prs = self.first_column_values("SELECT pr_number FROM pull_request WHERE project_id=?", (self.pid,))
        self.review_ids = self.first_column_values("SELECT review_id FROM review")
        self.review_comment_ids = self.first_column_values("SELECT review_comment_id FROM review_comment")

    def close(self):
        self.conn.close()

    def first_column_values(self, sql, args=()):
        self.cur.execute(sql, args)
        return {row[0] for row in self.cur.fetchall()}

    @contextmanager
    def transaction(self):
        """All statements inside are saved together or not at all (e.g. a commit and its file changes)."""
        self.cur.execute("START TRANSACTION")
        try:
            yield
        except BaseException:  # also Ctrl+C
            self.cur.execute("ROLLBACK")
            raise
        self.cur.execute("COMMIT")

    def execute(self, sql, args=()):
        self.cur.execute(sql, args)
        return self.cur.lastrowid

    # ---- identities (shared by all projects)
    def identity(self, source, key, display_name=None, bot=False, person_id=None):
        """Get or create the identity for an account (git email / Jira username / GitHub login).

        Without a key (e.g. a git commit with an empty email) the key column stays NULL
        and the account is matched by its display name instead.
        A new account joins the person of an existing account with the same display name.
        """
        key = key or None
        if key is None:
            display_name = display_name or "unknown"
        column = {"git": "email", "jira": "username", "github": "login"}[source]
        cache_key = (source, key.lower() if key else f"name:{display_name.lower()}")
        if cache_key in self.identities:
            return self.identities[cache_key]
        # The lock stops two workers from creating the same identity. Never call this inside a
        # transaction: the other workers would not see the new identity until the commit.
        self.cur.execute("SELECT GET_LOCK(?, 60)", (IDENTITY_LOCK,))
        try:
            if key is not None:
                self.cur.execute(f"SELECT identity_id, person_id FROM identity WHERE source=? AND {column}=?",
                                 (source, key))
            else:
                self.cur.execute(f"SELECT identity_id, person_id FROM identity "
                                 f"WHERE source=? AND {column} IS NULL AND display_name=?", (source, display_name))
            row = self.cur.fetchone()
            if row is None:
                if person_id is None and not bot:
                    person_id = self.person_with_name(display_name)
                if person_id is None:
                    person_id = self.execute("INSERT INTO person (is_bot) VALUES (?)", (bot,))
                identity_id = self.execute(
                    f"INSERT INTO identity (person_id, source, {column}, display_name) "
                    "VALUES (?, ?, ?, ?)", (person_id, source, key, display_name))
                row = (identity_id, person_id)
        finally:
            self.cur.execute("SELECT RELEASE_LOCK(?)", (IDENTITY_LOCK,))
        self.identities[cache_key] = row[0]
        self.person_of[row[0]] = row[1]
        return row[0]

    def person_with_name(self, display_name):
        """Person (not a bot) of an existing account with the same normalized display name; None if none."""
        name = normalize_name(display_name)
        if not name or name in PLACEHOLDER_NAMES:
            return None
        self.cur.execute("SELECT i.person_id FROM identity i JOIN person p ON p.person_id = i.person_id "
                         f"WHERE {NORMALIZED_NAME_SQL} = ? AND NOT p.is_bot LIMIT 1", (name,))
        row = self.cur.fetchone()
        return row[0] if row else None

    def github_identity(self, user):
        if not user:  # deleted accounts show up as null
            return self.identity("github", "ghost", "Deleted user")
        login = user["login"]
        return self.identity("github", login, login, bot=user.get("type") == "Bot" or is_bot(login))

    def jira_identity(self, user):
        if not user:
            return None
        name = user.get("name") or user.get("key")
        return self.identity("jira", name, user.get("displayName"), bot=is_bot(name))

    def git_identity(self, name, email, github_user=None):
        identity_id = self.identity("git", email, name, bot=is_bot(name, email))
        # GitHub tells us which login belongs to this email -> attach it to the same person
        if github_user and ("github", github_user["login"].lower()) not in self.identities:
            self.identity("github", github_user["login"], github_user["login"],
                          bot=github_user.get("type") == "Bot",
                          person_id=self.person_of[identity_id])
        return identity_id

    # ---- project
    def save_project(self):
        p = self.project
        self.execute("INSERT INTO project (project_id, project_name) VALUES (?, ?) "
                     "ON DUPLICATE KEY UPDATE project_name=VALUES(project_name)", (p.project_id, p.project_name))

    # ---- issues
    def insert_jira_issue(self, key, summary, description, status, created, resolved,
                          issue_type, priority, resolution, assignee_id, reporter_id):
        self.execute(
            "INSERT INTO issue (project_id, source, `key`, summary, description, status, created_date, "
            "resolution_date, type, priority, resolution, assignee_id, reporter_id) "
            "VALUES (?, 'jira', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON DUPLICATE KEY UPDATE status=VALUES(status), resolution_date=VALUES(resolution_date), "
            "resolution=VALUES(resolution), assignee_id=VALUES(assignee_id)",
            (self.pid, key, clip(summary), clip(description, MEDIUMTEXT_MAX), status, to_dt(created),
             to_dt(resolved), issue_type, priority, resolution, assignee_id, reporter_id))
        self.issues["jira"].add(key)

    def insert_github_issue(self, key, summary, description, status, created, closed, assignee_id, reporter_id):
        self.execute(
            "INSERT INTO issue (project_id, source, `key`, summary, description, status, created_date, "
            "resolution_date, assignee_id, reporter_id) VALUES (?, 'github', ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON DUPLICATE KEY UPDATE status=VALUES(status), resolution_date=VALUES(resolution_date)",
            (self.pid, key, clip(summary), clip(description, MEDIUMTEXT_MAX), status, to_dt(created),
             to_dt(closed), assignee_id, reporter_id))
        self.issues["github"].add(key)

    # ---- commits
    def insert_commit(self, sha, message, author_id, author_date, committer_id, committer_date, in_main):
        """Returns True if the commit is new (then its file changes still have to be stored)."""
        if sha in self.shas:
            if in_main:
                self.execute("UPDATE `commit` SET in_main_history=TRUE WHERE sha=?", (sha,))
            return False
        # INSERT IGNORE: another project's worker may have stored the same SHA a moment ago
        self.execute("INSERT IGNORE INTO `commit` (sha, project_id, message, author_id, author_date, committer_id, "
                     "committer_date, in_main_history) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                     (sha, self.pid, clip(message, MEDIUMTEXT_MAX), author_id, to_dt(author_date), committer_id,
                      to_dt(committer_date), in_main))
        self.shas.add(sha)
        return self.cur.rowcount == 1

    def insert_file_change(self, sha, old_path, new_path, additions, deletions, change_type):
        self.execute("INSERT INTO file_change (commit_sha, old_path, new_path, additions, deletions, change_type) "
                     "VALUES (?, ?, ?, ?, ?, ?)", (sha, old_path, new_path, additions, deletions, change_type))

    # ---- pull requests
    def insert_pull_request(self, number, author_id, merged_by_id, merge_sha, title, body, state,
                            created, closed, merged, is_merged):
        self.execute(
            "INSERT INTO pull_request (project_id, pr_number, author_id, merged_by_id, merge_commit_sha, title, "
            "body, state, created_date, closed_date, merged_date, is_merged) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON DUPLICATE KEY UPDATE title=VALUES(title), body=VALUES(body), merged_by_id=VALUES(merged_by_id), "
            "merge_commit_sha=VALUES(merge_commit_sha), "
            "state=VALUES(state), closed_date=VALUES(closed_date), merged_date=VALUES(merged_date), "
            "is_merged=VALUES(is_merged)",
            (self.pid, number, author_id, merged_by_id, merge_sha, clip(title), clip(body, MEDIUMTEXT_MAX), state,
             to_dt(created), to_dt(closed), to_dt(merged), is_merged))
        self.prs.add(number)

    def insert_pr_commit(self, number, sha):
        self.execute("INSERT IGNORE INTO pr_commit (project_id, pr_number, commit_sha) VALUES (?, ?, ?)",
                     (self.pid, number, sha))

    # ---- comments and reviews
    def insert_comment(self, source, source_comment_id, author_id, body, created,
                       issue_source=None, issue_key=None, pr_number=None):
        """Upsert by (source, source_comment_id): re-runs pick up edits instead of duplicating."""
        self.execute("INSERT INTO comment (project_id, source, source_comment_id, author_id, body, created_date, "
                     "issue_source, issue_key, pr_number) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                     "ON DUPLICATE KEY UPDATE body=VALUES(body)",
                     (self.pid, source, int(source_comment_id), author_id, clip(body, MEDIUMTEXT_MAX),
                      to_dt(created), issue_source, issue_key, pr_number))

    def insert_review(self, review_id, number, author_id, state, body, submitted):
        """Returns False if the review was already stored."""
        if review_id in self.review_ids:
            return False
        self.execute("INSERT IGNORE INTO review (review_id, project_id, pr_number, author_id, state, body, "
                     "submitted_date) VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (review_id, self.pid, number, author_id, state, clip(body, MEDIUMTEXT_MAX), to_dt(submitted)))
        self.review_ids.add(review_id)
        return True

    def insert_review_comment(self, comment_id, review_id, author_id, commit_sha, path, line, body,
                              created, reply_to):
        """Returns False if the comment was skipped (already stored or its review is unknown)."""
        if review_id not in self.review_ids or comment_id in self.review_comment_ids:
            return False
        # The commented commit may have been force-pushed away, a reply may point to an unknown comment -> NULL
        self.execute(
            "INSERT IGNORE INTO review_comment (review_comment_id, review_id, author_id, commit_sha, path, line, "
            "body, created_date, in_reply_to_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (comment_id, review_id, author_id, commit_sha if commit_sha in self.shas else None, path, line,
             clip(body, MEDIUMTEXT_MAX), to_dt(created), reply_to if reply_to in self.review_comment_ids else None))
        self.review_comment_ids.add(comment_id)
        return True

    # ---- links (links.py decides what is linked; these only read the searched texts and save the result)
    def load_commit_messages(self):
        """[(sha, message)] of the project's commits."""
        self.cur.execute("SELECT sha, message FROM `commit` WHERE project_id = ?", (self.pid,))
        return self.cur.fetchall()

    def load_pr_texts(self):
        """[(pr_number, title + body)] of the project's PRs."""
        self.cur.execute("SELECT pr_number, title, body FROM pull_request WHERE project_id = ?", (self.pid,))
        return [(number, f"{title}\n{body or ''}") for number, title, body in self.cur.fetchall()]

    def load_github_issue_texts(self):
        """[(issue number, title + description)] of the project's GitHub issues."""
        self.cur.execute("SELECT `key`, summary, description FROM issue WHERE project_id = ? AND source = 'github'",
                         (self.pid,))
        return [(key, f"{summary}\n{description or ''}") for key, summary, description in self.cur.fetchall()]


    def save_links(self, commit_links, pr_links, issue_links):
        """Save the project's links: its old links are deleted and these inserted, in one transaction
        (so links that are no longer found, e.g. after a regex fix, disappear).

        commit_links: [(sha, issue_source, issue_key, mention_type)]
        pr_links:     [(pr_number, issue_source, issue_key, mention_type)]
        issue_links:  [(issue_source, issue_key, linked_project_id, linked_source, linked_key, mention_type)]
        """
        pid = self.pid
        with self.transaction():
            self.execute("DELETE FROM commit_issue WHERE project_id = ?", (pid,))
            self.execute("DELETE FROM pr_issue WHERE project_id = ?", (pid,))
            self.execute("DELETE FROM issue_issue WHERE project_id = ?", (pid,))
            if commit_links:
                self.cur.executemany(
                    "INSERT INTO commit_issue (commit_sha, project_id, issue_source, issue_key, mention_type) "
                    "VALUES (?, ?, ?, ?, ?)", [(sha, pid, *rest) for sha, *rest in commit_links])
            if pr_links:
                self.cur.executemany(
                    "INSERT INTO pr_issue (project_id, pr_number, issue_source, issue_key, mention_type) "
                    "VALUES (?, ?, ?, ?, ?)", [(pid, *link) for link in pr_links])
            if issue_links:
                self.cur.executemany(
                    "INSERT INTO issue_issue (project_id, issue_source, issue_key, linked_project_id, linked_source, "
                    "linked_key, mention_type) VALUES (?, ?, ?, ?, ?, ?, ?)", [(pid, *link) for link in issue_links])
