# Mining Software Repositories – multi-project miner

Mines open-source projects from **git**, **GitHub** and the **Apache Jira** into one harmonised MariaDB database
(`mining_software`). Several projects are mined in parallel, one process per project, and a stopped run continues
where it left off.

It was built for the *Mining Software Repositories* course and used for Apache **Ignite**, **ZooKeeper**,
**Superset** and **Airbyte**. The database it produces is the basis for the analyses in the exercises
(e.g. developer social networks and community smells).

## What gets mined

| Source | Data |
|---|---|
| git (PyDriller) | commits on the default branch, with their file changes |
| GitHub API | issues, pull requests, PR commits, PR/issue comments, reviews, inline review comments |
| Apache Jira | issues and their comments |
| Apache Whimsy | project roles: PMC chair, PMC member, committer |

On top of the raw data the miner also:

- **merges identities**: one `person` can have several `identity` rows (git e-mail, Jira username, GitHub login);
  accounts with the same normalised display name are merged, bots are flagged;
- **links artifacts**: which Jira/GitHub issues are mentioned by commits (`commit_issue`), PRs (`pr_issue`)
  and GitHub issues (`issue_issue`), e.g. `IGNITE-123` or `#123`;
- **assigns roles** per project: `pmc_chair`, `pmc`, `committer`, `contributor` (authored a commit or PR)
  and `reporter` (everyone else).

## Database schema

![ERD](docs/erd.png)

Persons and identities are shared by all projects; everything mined belongs to one `project`.
The full schema is in [`db/schema.sql`](db/schema.sql), the diagram source in [`docs/erd.mmd`](docs/erd.mmd).

| Table | Content |
|---|---|
| `project` | mined projects (`ignite`, `zookeeper`, ...) |
| `person`, `identity` | developers and their accounts in git / Jira / GitHub |
| `Identity_Role` | role of an identity in a project |
| `issue` | Jira and GitHub issues |
| `commit`, `file_change` | commits (main branch and PR-only) and changed files |
| `pull_request`, `pr_commit` | pull requests and their commits |
| `comment` | Jira comments, GitHub issue comments and PR conversation comments |
| `review`, `review_comment` | PR reviews and inline code comments (with reply threads) |
| `commit_issue`, `pr_issue`, `issue_issue` | links between artifacts and issues |

## Setup

Requirements: Python 3.10+ and Docker (or any MariaDB server).

```bash
# 1. Settings: GitHub token and database password (never committed, .env is git-ignored)
cp .env.example .env    # then fill in GITHUB_TOKEN and choose a DB_PASSWORD
set -a; source .env; set +a

# 2. MariaDB
docker run --name mariadb -e MARIADB_ROOT_PASSWORD="$DB_PASSWORD" -p 3306:3306 -d mariadb:latest
docker exec -i mariadb mariadb -u root -p"$DB_PASSWORD" < db/schema.sql

# 3. Python environment
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

The GitHub token is optional but strongly recommended (5000 instead of 60 API requests per hour).
`mine.py` reads `.env` itself, so the `source` line is only needed for the Docker commands.

`db/migrate_mining_software.sql` is only needed to upgrade an existing single-project database from an earlier
exercise to the multi-project schema; for a new database use `db/schema.sql`.

## Usage

```bash
python mine.py ignite                              # one project (= apache/ignite)
python mine.py ignite zookeeper superset --max 100 # three projects in parallel, at most 100 items per step
python mine.py apache/curator --steps git roles    # only some steps
python mine.py https://github.com/apache/airbyte   # owner/repo or a GitHub URL also work
```

| Option | Default | Meaning |
|---|---|---|
| `projects` | – | project name (`apache/<name>`), `owner/repo` or GitHub URL; several allowed |
| `--steps` | all | steps to run (see below) |
| `--max` | unlimited | max items per step (issues, commits, PRs, comments, ...) |
| `--workers` | 4 | projects mined at the same time |
| `--restart` | off | ignore the checkpoints and run every step again |
| `--github-token` | `GITHUB_TOKEN` | from the environment or `.env` |
| `--db-host`, `--db-port`, `--db-user`, `--db-name` | `DB_HOST`, `DB_PORT`, `DB_USER`, `DB_NAME` from `.env` (fallback `127.0.0.1`, `3306`, `root`, `mining_software`) | database connection |
| `--db-password` | `DB_PASSWORD` from `.env` | required, no default |

### Steps

The steps run in this order because of the foreign keys:

```
jira → github_issues → jira_refs → git → prs → commits → comments → reviews → review_comments → links → roles
```

| Step | What it does |
|---|---|
| `jira` | Jira issues of the project (newest first) and their comments |
| `github_issues` | GitHub issues (skipped when the repository has issues turned off) |
| `jira_refs` | older Jira issues that GitHub issues mention but that are not stored yet |
| `git` | clones/pulls the repository into `repos/<project>` and stores the main-branch commits and file changes |
| `prs` | pull requests (newest first), with merger and merge commit |
| `commits` | original commits of each PR and their file changes |
| `comments` | conversation comments of PRs and GitHub issues |
| `reviews` | review verdicts of each PR |
| `review_comments` | inline code comments, attached to their review |
| `links` | issue references in commits, PRs and GitHub issues |
| `roles` | project roles from Apache Whimsy and the mined activity |

Projects without an Apache Jira skip `jira` and `jira_refs`.

### Resuming

Progress is saved per project in `.checkpoints/<project>.json` (finished steps and, for the PR-based steps,
the PRs already processed). Running the same command again continues where it stopped; `--restart` starts over.
`jira_refs`, `links` and `roles` always run, so they pick up newly mined data. GitHub rate limits are handled
automatically: the miner waits with a countdown until the quota resets.

## Project structure

```
mine.py                 command-line entry point (one process per project)
miner/
  config.py             resolve a project argument (name / owner/repo / URL) via the GitHub and Jira APIs
  runner.py             runs the steps of one project in order, with checkpoints
  git_miner.py          clone/pull + commits and file changes (PyDriller)
  github_miner.py       issues, PRs, PR commits, comments, reviews, review comments
  jira_miner.py         Jira issues and comments
  links.py              which issues commits / PRs / GitHub issues mention
  roles.py              project roles (Apache Whimsy + activity)
  store.py              all database writes, identity handling
  http_client.py        GitHub/Jira HTTP access, retries, pagination, rate limits
  checkpoint.py         resume state per project
  utils.py              dates, text clipping, bot detection, progress bars
db/
  schema.sql            database schema (new database)
  migrate_mining_software.sql   one-time upgrade of the older single-project database
docs/
  erd.mmd / erd.png / erd.svg   entity-relationship diagram
```

Not in the repository (see `.gitignore`): `.env`, the cloned repositories in `repos/`, `.checkpoints/` and
database dumps.

## License

[MIT](LICENSE)
