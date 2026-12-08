"""
Mine one or more projects (GitHub + ASF Jira + Apache roles) into the mining_software database.
Several projects are mined at the same time, one process per project.

Database: the ex3 database was moved to this schema with db/migrate_mining_software.sql;
for a new, empty database run db/schema.sql instead.

Examples:
    python mine.py ignite
    python mine.py ignite zookeeper superset --max 100
    python mine.py apache/curator --steps git roles
"""

import argparse
import os
import time
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import RLock
from pathlib import Path

from dotenv import load_dotenv
from tqdm import tqdm

from miner import STEPS, mine_project, resolve
from miner.utils import fmt_duration


def parse_args():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("projects", nargs="+", help="project name (= apache/<name>), owner/repo or GitHub URL")
    p.add_argument("--steps", nargs="+", choices=STEPS, default=STEPS, help="steps to run (default: all)")
    p.add_argument("--max", type=int, help="max items per step (issues, commits, PRs, comments, ...)")
    p.add_argument("--workers", type=int, default=4, help="projects mined at the same time (default: 4)")
    p.add_argument("--restart", action="store_true", help="ignore the checkpoints and run every step again")
    p.add_argument("--github-token", default=os.environ.get("GITHUB_TOKEN"), help="default: GITHUB_TOKEN from the environment or .env")
    # Database settings come from the environment / .env (see .env.example); the password has no default
    env = os.environ.get
    p.add_argument("--db-host", default=env("DB_HOST", "127.0.0.1"), help="default: DB_HOST or 127.0.0.1")
    p.add_argument("--db-port", type=int, default=int(env("DB_PORT", "3306")), help="default: DB_PORT or 3306")
    p.add_argument("--db-user", default=env("DB_USER", "root"), help="default: DB_USER or root")
    p.add_argument("--db-password", default=env("DB_PASSWORD"), help="default: DB_PASSWORD from the environment or .env")
    p.add_argument("--db-name", default=env("DB_NAME", "mining_software"), help="default: DB_NAME or mining_software")
    args = p.parse_args()
    if args.db_password is None:
        p.error("no database password: set DB_PASSWORD in .env (see .env.example) or pass --db-password")
    return args


def main():
    load_dotenv(Path(__file__).resolve().parent / ".env")  # GITHUB_TOKEN, DB_* settings
    args = parse_args()
    start = time.time()
    projects = [resolve(arg, args.github_token) for arg in args.projects]
    options = dict(
        steps=args.steps, max=args.max, restart=args.restart, github_token=args.github_token,
        db=dict(host=args.db_host, port=args.db_port, user=args.db_user, password=args.db_password,
                database=args.db_name))

    # One lock for all processes, so their progress bars do not write over each other
    with ProcessPoolExecutor(max_workers=args.workers, initializer=tqdm.set_lock, initargs=(RLock(),)) as pool:
        # position = the terminal line of the project's progress bars
        jobs = [pool.submit(mine_project, project, options, position) for position, project in enumerate(projects)]
        for job in jobs:
            job.result()  # re-raises an error of that project
    print(f"all {len(projects)} projects finished in {fmt_duration(time.time() - start)}")


if __name__ == "__main__":
    main()
