"""Commits on the main branch + their file changes, via PyDriller."""

import logging
import shutil
from pathlib import Path

from git import RemoteProgress, Repo  # GitPython, installed with pydriller
from pydriller import Repository

from .utils import progress

log = logging.getLogger("mine")

# PyDriller ModificationType -> schema change_type
CHANGE_TYPES = {"ADD": "added", "MODIFY": "modified", "DELETE": "deleted", "RENAME": "renamed", "COPY": "copied"}


class GitProgress(RemoteProgress):
    """Shows clone/pull progress as one tqdm bar per git stage (counting, receiving, resolving, ...)."""

    STAGES = {RemoteProgress.COUNTING: "counting objects", RemoteProgress.COMPRESSING: "compressing objects",
              RemoteProgress.RECEIVING: "receiving objects", RemoteProgress.RESOLVING: "resolving deltas",
              RemoteProgress.CHECKING_OUT: "checking out files", RemoteProgress.FINDING_SOURCES: "finding sources",
              RemoteProgress.WRITING: "writing objects"}

    def __init__(self):
        super().__init__()
        self.bar = None
        self.stage = None

    def update(self, op_code, cur_count, max_count=None, message=""):
        stage = op_code & self.OP_MASK
        if stage != self.stage:
            self.close()
            self.stage = stage
            self.bar = progress(total=int(max_count) if max_count else None,
                                desc=f"git {self.STAGES.get(stage, 'working')}", unit="obj")
        if max_count:
            self.bar.total = int(max_count)
        self.bar.n = int(cur_count)
        if message:
            self.bar.set_postfix_str(message.strip(", "))  # e.g. "45.2 MiB | 8.1 MiB/s"
        self.bar.refresh()

    def close(self):
        if self.bar is not None:
            self.bar.close()
            self.bar = None


class GitMiner:
    def __init__(self, store, repo_url, clone_dir, branch="master", fresh_clone=False):
        self.store = store
        self.repo_url = repo_url
        self.repo_path = str(clone_dir)
        self.branch = branch
        self.fresh_clone = fresh_clone

    def clone_repo(self):
        """Clone the repository into clone_dir, or pull it if it is already there."""
        path = Path(self.repo_path)
        if self.fresh_clone and path.exists():
            log.info("git: removing old clone %s", path)
            shutil.rmtree(path)
        git_progress = GitProgress()
        try:
            if (path / ".git").exists():
                log.info("git: updating existing clone %s", path)
                Repo(path).remote("origin").pull(self.branch, progress=git_progress)
            else:
                log.info("git: cloning %s into %s (this takes a while)", self.repo_url, path)
                Repo.clone_from(self.repo_url, path, branch=self.branch, progress=git_progress)
        finally:
            git_progress.close()

    def fetch_git(self, max_commits=None):
        """Commits on the main branch (newest first), stored with in_main_history = TRUE.

        Projects that squash-merge PRs (like Ignite) get the file changes of merged PRs this way.
        """
        self.clone_repo()
        total = int(Repo(self.repo_path).git.rev_list("--count", self.branch))
        repo = Repository(self.repo_path, only_in_branch=self.branch, order="reverse")
        count = 0
        bar = progress(total=total, limit=max_commits, desc="git commits", unit="commit")
        for c in repo.traverse_commits():
            if max_commits is not None and count >= max_commits:
                break
            # Identities first: other workers must see them, so they are not created inside the transaction
            author_id = self.store.git_identity(c.author.name, c.author.email)
            committer_id = self.store.git_identity(c.committer.name, c.committer.email)
            with self.store.transaction():  # commit + its file changes, all or nothing
                if self.store.insert_commit(c.hash, c.msg, author_id, c.author_date,
                                            committer_id, c.committer_date, True):
                    for m in c.modified_files:  # empty for merge commits
                        self.store.insert_file_change(c.hash, m.old_path, m.new_path, m.added_lines,
                                                      m.deleted_lines,
                                                      CHANGE_TYPES.get(m.change_type.name, "modified"))
            count += 1
            bar.update()
        bar.close()
        log.info("git: done, %d commits", count)
