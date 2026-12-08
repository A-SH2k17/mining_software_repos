"""Mining one project from start to end (mine.py runs this once per project, in its own process).

Order of the steps matters because of the foreign keys:
    jira -> github_issues -> jira_refs -> git -> prs -> commits -> comments -> reviews -> review_comments
    -> links -> roles
jira_refs fetches the older Jira issues that GitHub issues mention (jira only takes the newest --max).
jira_refs, links and roles run on every start (they pick up newly mined data); jira_refs only asks Jira
for issues that are still missing.
"""

import logging
import time
from pathlib import Path

from tqdm.contrib.logging import logging_redirect_tqdm

from . import utils
from .checkpoint import Checkpoint
from .git_miner import GitMiner
from .github_miner import GitHubMiner
from .http_client import HttpClient
from .jira_miner import JiraMiner
from .links import link_issues
from .roles import assign_roles
from .store import Store
from .utils import fmt_duration

STEPS = ["jira", "github_issues", "jira_refs", "git", "prs", "commits", "comments", "reviews", "review_comments", "links",
         "roles"]
GITHUB_STEPS = {"github_issues", "prs", "commits", "comments", "reviews", "review_comments"}
ALWAYS_RUN = {"jira_refs", "links", "roles"}
WORK_DIR = Path(__file__).resolve().parent.parent  # repos/ and .checkpoints/ go next to mine.py

log = logging.getLogger("mine")


def mine_project(project, options, position):
    pid = project.project_id
    logging.basicConfig(level=logging.INFO, format=f"%(asctime)s %(levelname)s [{pid}] %(message)s")
    logging.getLogger("pydriller").setLevel(logging.WARNING)  # it logs every commit
    utils.BAR_PREFIX = f"[{pid}]"
    utils.BAR_POSITION = position
    limit = options["max"]

    store = Store(options["db"], project)
    store.save_project()
    http = HttpClient(options["github_token"])
    jira = JiraMiner(store, http, project.jira_key)
    git = GitMiner(store, project.git_url, WORK_DIR / "repos" / pid, project.branch)
    github = GitHubMiner(store, http, project.github_repo)
    checkpoint = Checkpoint(WORK_DIR / ".checkpoints" / f"{pid}.json", limit, options["restart"])

    def pr_numbers():
        # The PR-based steps work on the project's PRs in the database (newest first, bounded by --max)
        return sorted(store.prs, reverse=True)[:limit]

    runners = {
        "jira": lambda: jira.fetch_jira(limit),
        "github_issues": lambda: github.fetch_github_issues(limit),
        "jira_refs": lambda: jira.fetch_referenced_jira_issues(),
        "git": lambda: git.fetch_git(limit),
        "prs": lambda: github.fetch_github_pull_req(limit),
        "commits": lambda: github.fetch_github_commit(pr_numbers(), checkpoint),
        "comments": lambda: github.fetch_github_comments(pr_numbers(), checkpoint, limit),
        "reviews": lambda: github.fetch_github_review(pr_numbers(), checkpoint, limit),
        "review_comments": lambda: github.fetch_github_review_comments(pr_numbers(), checkpoint, limit),
        "links": lambda: link_issues(store),
        "roles": lambda: assign_roles(store),
    }
    skip = set()
    if not project.jira_key:
        skip.update({"jira", "jira_refs"})
    if not project.has_issues:
        skip.add("github_issues")  # issues turned off: the endpoint would only return PRs, page after page

    selected = [step for step in STEPS if step in options["steps"]]
    start = time.time()
    log.info("starting %s (%s, branch %s, Jira %s): %d steps, --max %s", project.project_name, project.github_repo,
             project.branch, project.jira_key or "none", len(selected), limit or "unlimited")
    with logging_redirect_tqdm():  # log lines print above the progress bars
        for i, step in enumerate(selected, 1):
            if step in skip:
                log.info("[%d/%d] %s: not available for this project, skipping", i, len(selected), step)
                continue
            if step not in ALWAYS_RUN and checkpoint.step_done(step):
                log.info("[%d/%d] %s: already finished in an earlier run, skipping", i, len(selected), step)
                continue
            log.info("[%d/%d] %s: starting", i, len(selected), step)
            step_start = time.time()
            runners[step]()
            checkpoint.mark_step(step)
            quota = f" | GitHub API: {http.quota_status()}" if step in GITHUB_STEPS else ""
            log.info("[%d/%d] %s: finished in %s%s", i, len(selected), step,
                     fmt_duration(time.time() - step_start), quota)
    log.info("all steps finished in %s", fmt_duration(time.time() - start))
    store.close()
