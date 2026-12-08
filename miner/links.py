"""The links step: which issues do commits, PRs and GitHub issues mention?

This file only decides WHAT is linked (regexes + matching). Reading the texts and writing the
rows is done by the Store:
    store.load_commit_messages / load_pr_texts / load_github_issue_texts   -> the texts to search
    store.save_links                                                        -> saves the links

    table          searched text                 references                    links to
    commit_issue   commit message                IGNITE-123 (any case), #123   Jira issue / GitHub issue
    pr_issue       PR title + body               IGNITE-123 (any case), #123   Jira issue / GitHub issue
    issue_issue    GitHub issue title + body     IGNITE-123 (upper case)       Jira issue

Rules for all three:
  - IGNITE is the project's own Jira key (project.jira_key); projects without Jira only get #123 links.
  - #123 only links if 123 is a GitHub issue (PRs share the numbers; a PR number is no issue link).
  - Only issues that are in the database are linked (the jira_refs step fetches the older Jira issues
    that GitHub issues mention).
  - The first issue mentioned in a text is 'primary', the rest 'reference'.
  - Runs after everything is mined and rebuilds the project's links from scratch every time,
    so a link is found no matter in which order (or with which --max) the data was mined.
"""

import re

# ---------------------------------------------------------------- regexes

# #123, but not part of a word, a URL path or an HTML entity (abc#1, /pull/#1, &#123;)
GITHUB_REF = re.compile(r"(?<![\w/&])#(\d+)\b")


def jira_ref(jira_key):
    """Commits and PRs: IGNITE-123 or ignite-123, but not branch/version names such as ignite-2.16."""
    return re.compile(rf"(?<![\w-]){re.escape(jira_key)}-(\d+)(?!\d|\.\d)", re.IGNORECASE)


def strict_jira_ref(jira_key):
    """GitHub issues: IGNITE-123 only.

    Lower case ignite-3 / ignite-1:47500 / superset-1 | are product names, host names and docker
    containers in issue texts, not Jira keys. Not IGNITE-2.16 or IGNITE-1x either;
    a branch name such as IGNITE-123_fix counts as a mention of IGNITE-123.
    """
    return re.compile(rf"(?<![\w-]){re.escape(jira_key)}-(\d+)(?![A-Za-z0-9]|\.\d)")


# ---------------------------------------------------------------- matching (text -> mentioned issues)

def rank_mentions(issues):
    """[a, b, c] -> [(a, 'primary'), (b, 'reference'), (c, 'reference')]"""
    return [(issue, "primary" if i == 0 else "reference") for i, issue in enumerate(issues)]


def extract_jira_keys(text, jira_key):
    """Upper case Jira keys of the project in text (e.g. a GitHub issue), in order, without duplicates.
    Also used by the jira_refs step to find the Jira issues it still has to fetch."""
    keys = [f"{jira_key}-{m.group(1)}" for m in strict_jira_ref(jira_key).finditer(text or "")]
    return list(dict.fromkeys(keys))


def find_issues(text, jira_key, known_issues):
    """[((source, key), mention_type)] of the stored issues a commit message / PR text mentions.

    known_issues: store.issues = {"jira": {...keys}, "github": {...numbers}}
    """
    found = []  # (position in text, source, key) so Jira and GitHub mentions keep their order
    if jira_key:
        found += [(m.start(), "jira", f"{jira_key}-{m.group(1)}")
                  for m in jira_ref(jira_key).finditer(text or "")]
    found += [(m.start(), "github", m.group(1)) for m in GITHUB_REF.finditer(text or "")]

    issues = []
    for _, source, key in sorted(found):
        if key in known_issues[source] and (source, key) not in issues:
            issues.append((source, key))
    return rank_mentions(issues)


def find_referenced_jira_issues(text, jira_key, known_issues):
    """[(jira_key, mention_type)] of the stored Jira issues a GitHub issue text mentions."""
    return rank_mentions([key for key in extract_jira_keys(text, jira_key) if key in known_issues["jira"]])


# ---------------------------------------------------------------- one function per link table

def build_commit_links(store, jira_key):
    """commit_issue rows: [(sha, issue_source, issue_key, mention_type)]"""
    return [(sha, source, key, mention)
            for sha, message in store.load_commit_messages()
            for (source, key), mention in find_issues(message, jira_key, store.issues)]


def build_pr_links(store, jira_key):
    """pr_issue rows: [(pr_number, issue_source, issue_key, mention_type)]"""
    return [(number, source, key, mention)
            for number, text in store.load_pr_texts()
            for (source, key), mention in find_issues(text, jira_key, store.issues)]


def build_issue_links(store, jira_key):
    """issue_issue rows (GitHub issue -> Jira issue of the same project):
    [(issue_source, issue_key, linked_project_id, linked_source, linked_key, mention_type)]"""
    if not jira_key:
        return []
    return [("github", number, store.pid, "jira", jira_issue, mention)
            for number, text in store.load_github_issue_texts()
            for jira_issue, mention in find_referenced_jira_issues(text, jira_key, store.issues)]


def link_issues(store):
    """The links step: find every link of the project and replace the stored ones."""
    jira_key = store.project.jira_key  # IGNITE, or None
    store.save_links(
        commit_links=build_commit_links(store, jira_key),
        pr_links=build_pr_links(store, jira_key),
        issue_links=build_issue_links(store, jira_key))
