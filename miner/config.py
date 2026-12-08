"""Turn a project argument (ignite / apache/ignite / https://github.com/apache/ignite) into a Project."""

from dataclasses import dataclass
from typing import Optional

import requests


@dataclass
class Project:
    project_id: str          # ignite
    project_name: str        # Ignite
    github_repo: str         # apache/ignite
    git_url: str             # https://github.com/apache/ignite.git
    branch: str              # master
    has_issues: bool         # GitHub issues turned on (ZooKeeper: no)
    jira_key: Optional[str]  # IGNITE, or None if the project has no ASF Jira


def resolve(arg, github_token=None):
    repo = arg.removesuffix(".git").split("github.com/")[-1]
    if "/" not in repo:
        repo = f"apache/{repo}"
    name = repo.split("/")[1]

    headers = {"Authorization": f"Bearer {github_token}"} if github_token else {}
    info = requests.get(f"https://api.github.com/repos/{repo}", headers=headers, timeout=60).json()
    jira = {p["key"]: p["name"] for p in
            requests.get("https://issues.apache.org/jira/rest/api/2/project", timeout=60).json()}
    jira_key = name.upper() if name.upper() in jira else None

    ##creates a project class, the project name is the name of the jira project if it exists else it is the default name
    return Project(project_id=name.lower(), project_name=jira.get(jira_key, name), github_repo=repo,
                   git_url=f"https://github.com/{repo}.git", branch=info["default_branch"],
                   has_issues=info["has_issues"], jira_key=jira_key)
