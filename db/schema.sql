-- Harmonized multi-project schema (based on ex3/schema.sql + the project / Identity_Role tables from ex4).
-- Persons and identities are shared by all projects; everything mined belongs to one project.
-- Run: docker exec -i mariadb mariadb -u root -p"$DB_PASSWORD" < db/schema.sql

CREATE DATABASE IF NOT EXISTS mining_software CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE mining_software;

CREATE TABLE IF NOT EXISTS project (
    project_id   VARCHAR(255) PRIMARY KEY,   -- e.g. ignite
    project_name VARCHAR(255) NOT NULL       -- e.g. Ignite
);

-- One real human (or bot), merged from several identities
CREATE TABLE IF NOT EXISTS person (
    person_id INT AUTO_INCREMENT PRIMARY KEY,
    is_bot    BOOLEAN NOT NULL DEFAULT FALSE
);

-- One account in one source
CREATE TABLE IF NOT EXISTS identity (
    identity_id  INT AUTO_INCREMENT PRIMARY KEY,
    person_id    INT NOT NULL,
    source       ENUM('git','jira','github') NOT NULL,
    email        VARCHAR(255),  -- git (NULL if the commit has no email -> matched by display_name)
    username     VARCHAR(255),  -- Jira
    login        VARCHAR(255),  -- GitHub
    display_name VARCHAR(255),  -- same name (ignoring case, spaces, . - _) = same person
    FOREIGN KEY (person_id) REFERENCES person(person_id)
);

-- Role of a person in a project (pmc_chair, pmc, committer, contributor, reporter)
CREATE TABLE IF NOT EXISTS Identity_Role (
    role_type   VARCHAR(255) NOT NULL,
    project_id  VARCHAR(255) NOT NULL,
    identity_id INT(11) NOT NULL,
    FOREIGN KEY (identity_id) REFERENCES identity (identity_id) ON DELETE CASCADE,
    FOREIGN KEY (project_id) REFERENCES project (project_id) ON DELETE CASCADE,
    PRIMARY KEY (project_id, identity_id)
);

-- Jira and GitHub issues in one table. GitHub issue numbers repeat across repos -> project_id is in the key
CREATE TABLE IF NOT EXISTS issue (
    project_id      VARCHAR(255) NOT NULL,
    source          ENUM('jira','github') NOT NULL,
    `key`           VARCHAR(32) NOT NULL,  -- IGNITE-123 (Jira) or issue number (GitHub)
    summary         TEXT,
    description     MEDIUMTEXT,
    status          VARCHAR(64),
    created_date    DATETIME,
    resolution_date DATETIME,              -- closed_at for GitHub
    type            VARCHAR(64),           -- Jira only
    priority        VARCHAR(64),           -- Jira only
    resolution      VARCHAR(64),           -- Jira only
    assignee_id     INT NULL,
    reporter_id     INT NOT NULL,
    PRIMARY KEY (project_id, source, `key`),
    FOREIGN KEY (project_id)  REFERENCES project(project_id),
    FOREIGN KEY (assignee_id) REFERENCES identity(identity_id),
    FOREIGN KEY (reporter_id) REFERENCES identity(identity_id)
);

-- A SHA is unique everywhere; project_id is the project the commit was mined for
CREATE TABLE IF NOT EXISTS `commit` (
    sha             CHAR(40) PRIMARY KEY,
    project_id      VARCHAR(255) NOT NULL,
    message         MEDIUMTEXT,
    author_id       INT NOT NULL,
    author_date     DATETIME,
    committer_id    INT NOT NULL,
    committer_date  DATETIME,
    in_main_history BOOLEAN NOT NULL,  -- true = on the default branch (git), false = only in a PR (GitHub)
    FOREIGN KEY (project_id)   REFERENCES project(project_id),
    FOREIGN KEY (author_id)    REFERENCES identity(identity_id),
    FOREIGN KEY (committer_id) REFERENCES identity(identity_id)
);

-- PR numbers repeat across repos -> project_id is in the key
CREATE TABLE IF NOT EXISTS pull_request (
    project_id       VARCHAR(255) NOT NULL,
    pr_number        INT NOT NULL,
    author_id        INT NOT NULL,
    merged_by_id     INT NULL,
    merge_commit_sha CHAR(40) NULL,
    title            TEXT,
    body             MEDIUMTEXT,             -- searched for issue references (links step)
    state            VARCHAR(32),
    created_date     DATETIME,
    closed_date      DATETIME,
    merged_date      DATETIME,
    is_merged        BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (project_id, pr_number),
    FOREIGN KEY (project_id)       REFERENCES project(project_id),
    FOREIGN KEY (author_id)        REFERENCES identity(identity_id),
    FOREIGN KEY (merged_by_id)     REFERENCES identity(identity_id),
    FOREIGN KEY (merge_commit_sha) REFERENCES `commit`(sha)
);

CREATE TABLE IF NOT EXISTS file_change (
    file_change_id INT AUTO_INCREMENT PRIMARY KEY,
    commit_sha     CHAR(40) NOT NULL,
    old_path       VARCHAR(1024),
    new_path       VARCHAR(1024),
    additions      INT,
    deletions      INT,
    change_type    ENUM('added','modified','deleted','renamed','copied','mode_changed'),
    FOREIGN KEY (commit_sha) REFERENCES `commit`(sha)
);

-- Jira comments, GitHub issue comments and PR conversation comments; parent is an issue or a PR
CREATE TABLE IF NOT EXISTS comment (
    comment_id        INT AUTO_INCREMENT PRIMARY KEY,
    project_id        VARCHAR(255) NOT NULL,
    source            ENUM('jira','github') NOT NULL,
    source_comment_id BIGINT NOT NULL,
    author_id         INT NOT NULL,
    body              MEDIUMTEXT,
    created_date      DATETIME,
    issue_source      ENUM('jira','github') NULL,
    issue_key         VARCHAR(32) NULL,
    pr_number         INT NULL,
    UNIQUE KEY uq_comment_source (source, source_comment_id),
    FOREIGN KEY (project_id) REFERENCES project(project_id),
    FOREIGN KEY (author_id) REFERENCES identity(identity_id),
    FOREIGN KEY (project_id, issue_source, issue_key) REFERENCES issue(project_id, source, `key`),
    FOREIGN KEY (project_id, pr_number) REFERENCES pull_request(project_id, pr_number),
    CONSTRAINT chk_comment_issue_pair CHECK ((issue_source IS NULL) = (issue_key IS NULL)),
    CONSTRAINT chk_comment_parent CHECK ((issue_key IS NOT NULL) <> (pr_number IS NOT NULL))
);

CREATE TABLE IF NOT EXISTS review (
    review_id      BIGINT PRIMARY KEY,  -- GitHub review id (unique on all of GitHub)
    project_id     VARCHAR(255) NOT NULL,
    pr_number      INT NOT NULL,
    author_id      INT NOT NULL,
    state          ENUM('approved','changes_requested','commented','dismissed'),
    body           MEDIUMTEXT,
    submitted_date DATETIME,
    FOREIGN KEY (project_id, pr_number) REFERENCES pull_request(project_id, pr_number),
    FOREIGN KEY (author_id) REFERENCES identity(identity_id)
);

CREATE TABLE IF NOT EXISTS review_comment (
    review_comment_id BIGINT PRIMARY KEY,  -- GitHub comment id
    review_id         BIGINT NOT NULL,
    author_id         INT NOT NULL,
    commit_sha        CHAR(40) NULL,
    path              VARCHAR(1024),
    line              INT,
    body              MEDIUMTEXT,
    created_date      DATETIME,
    in_reply_to_id    BIGINT NULL,
    FOREIGN KEY (review_id)      REFERENCES review(review_id),
    FOREIGN KEY (author_id)      REFERENCES identity(identity_id),
    FOREIGN KEY (commit_sha)     REFERENCES `commit`(sha),
    FOREIGN KEY (in_reply_to_id) REFERENCES review_comment(review_comment_id)
);

CREATE TABLE IF NOT EXISTS commit_issue (
    commit_sha   CHAR(40) NOT NULL,
    project_id   VARCHAR(255) NOT NULL,
    issue_source ENUM('jira','github') NOT NULL,
    issue_key    VARCHAR(32) NOT NULL,
    mention_type ENUM('primary','reference') NOT NULL,
    PRIMARY KEY (commit_sha, project_id, issue_source, issue_key),
    FOREIGN KEY (commit_sha) REFERENCES `commit`(sha),
    FOREIGN KEY (project_id, issue_source, issue_key) REFERENCES issue(project_id, source, `key`)
);

CREATE TABLE IF NOT EXISTS pr_issue (
    project_id   VARCHAR(255) NOT NULL,
    pr_number    INT NOT NULL,
    issue_source ENUM('jira','github') NOT NULL,
    issue_key    VARCHAR(32) NOT NULL,
    mention_type ENUM('primary','reference') NOT NULL,
    PRIMARY KEY (project_id, pr_number, issue_source, issue_key),
    FOREIGN KEY (project_id, pr_number) REFERENCES pull_request(project_id, pr_number),
    FOREIGN KEY (project_id, issue_source, issue_key) REFERENCES issue(project_id, source, `key`)
);

-- GitHub issue -> Jira issue it mentions (IGNITE-123 / ZOOKEEPER-45 ... in its title or description).
-- The Jira issue may belong to another mined project, so both sides carry their own project_id.
CREATE TABLE IF NOT EXISTS issue_issue (
    project_id        VARCHAR(255) NOT NULL,           -- project of the mentioning issue
    issue_source      ENUM('jira','github') NOT NULL,  -- 'github' (only GitHub issues are searched)
    issue_key         VARCHAR(32) NOT NULL,
    linked_project_id VARCHAR(255) NOT NULL,           -- project of the mentioned issue
    linked_source     ENUM('jira','github') NOT NULL,  -- 'jira'
    linked_key        VARCHAR(32) NOT NULL,
    mention_type      ENUM('primary','reference') NOT NULL,
    PRIMARY KEY (project_id, issue_source, issue_key, linked_project_id, linked_source, linked_key),
    FOREIGN KEY (project_id, issue_source, issue_key) REFERENCES issue(project_id, source, `key`),
    FOREIGN KEY (linked_project_id, linked_source, linked_key) REFERENCES issue(project_id, source, `key`)
);

CREATE TABLE IF NOT EXISTS pr_commit (
    project_id VARCHAR(255) NOT NULL,
    pr_number  INT NOT NULL,
    commit_sha CHAR(40) NOT NULL,
    PRIMARY KEY (project_id, pr_number, commit_sha),
    FOREIGN KEY (project_id, pr_number) REFERENCES pull_request(project_id, pr_number),
    FOREIGN KEY (commit_sha) REFERENCES `commit`(sha)
);
