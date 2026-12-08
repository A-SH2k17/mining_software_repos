"""Role of every person in one project.

    pmc_chair, pmc, committer  from Apache Whimsy (only for Apache projects)
    contributor                authored a commit or a pull request in this project
    reporter                   everyone else who shows up in the project's data

Apache IDs are matched by git email <id>@apache.org, Jira username == id, or the normalized display name.
The role belongs to the person, so every identity of a person active in the project gets a row. Bots get none.
"""

import requests

from .store import normalize_name

WHIMSY = "https://whimsy.apache.org/public"

# Every place an identity shows up in a project's data
ACTIVE_IDENTITIES_SQL = """
    SELECT reporter_id FROM issue WHERE project_id = %(p)s
    UNION SELECT assignee_id FROM issue WHERE project_id = %(p)s
    UNION SELECT author_id FROM `commit` WHERE project_id = %(p)s
    UNION SELECT committer_id FROM `commit` WHERE project_id = %(p)s
    UNION SELECT author_id FROM pull_request WHERE project_id = %(p)s
    UNION SELECT merged_by_id FROM pull_request WHERE project_id = %(p)s
    UNION SELECT author_id FROM comment WHERE project_id = %(p)s
    UNION SELECT author_id FROM review WHERE project_id = %(p)s
    UNION SELECT rc.author_id FROM review_comment rc JOIN review r USING (review_id) WHERE r.project_id = %(p)s
"""
CODE_AUTHORS_SQL = """
    SELECT author_id FROM `commit` WHERE project_id = %(p)s
    UNION SELECT author_id FROM pull_request WHERE project_id = %(p)s
"""


def apache_roles(project_id):
    """{apache_id: role} and {apache_id: full name}; empty if it is not an Apache project."""
    project = requests.get(f"{WHIMSY}/public_ldap_projects.json").json()["projects"].get(project_id)
    if project is None:
        return {}, {}
    committee = requests.get(f"{WHIMSY}/committee-info.json").json()["committees"].get(project_id, {})
    people = requests.get(f"{WHIMSY}/public_ldap_people.json").json()["people"]

    # Later assignments overwrite earlier ones, so the highest role wins
    roles = {}
    for apache_id in project["members"]:
        roles[apache_id] = "committer"
    for apache_id in project["owners"]:
        roles[apache_id] = "pmc"
    for apache_id in committee.get("chair", {}):
        roles[apache_id] = "pmc_chair"
    names = {apache_id: people.get(apache_id, {}).get("name") for apache_id in roles}
    return roles, names


def assign_roles(store):
    pid = store.pid
    roles, names = apache_roles(pid)
    role_by_email = {f"{apache_id}@apache.org": role for apache_id, role in roles.items()}
    role_by_name = {normalize_name(names[apache_id]): role for apache_id, role in roles.items()}

    active_ids = store.first_column_values(ACTIVE_IDENTITIES_SQL, {"p": pid})
    author_ids = store.first_column_values(CODE_AUTHORS_SQL, {"p": pid})
    store.cur.execute("SELECT i.identity_id, i.person_id, i.email, i.username, i.display_name "
                      "FROM identity i JOIN person p USING (person_id) WHERE NOT p.is_bot")
    identities = store.cur.fetchall()
    active_persons = {person for identity, person, *_ in identities if identity in active_ids}
    code_authors = {person for identity, person, *_ in identities if identity in author_ids}

    person_role = {}
    for identity, person, email, username, display_name in identities:
        role = (role_by_email.get((email or "").lower()) or roles.get((username or "").lower())
                or role_by_name.get(normalize_name(display_name)))
        if role:
            person_role[person] = role

    rows = []
    for identity, person, *_ in identities:
        if person in active_persons:
            role = person_role.get(person) or ("contributor" if person in code_authors else "reporter")
            rows.append((role, pid, identity))

    with store.transaction():  # replace the project's roles in one go
        store.execute("DELETE FROM Identity_Role WHERE project_id = ?", (pid,))
        if rows:
            store.cur.executemany("INSERT INTO Identity_Role (role_type, project_id, identity_id) "
                                  "VALUES (?, ?, ?)", rows)
