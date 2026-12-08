-- One-time migration: turn the ex3 database mining_software into the multi-project schema (schema.sql).
-- All existing rows are kept and belong to the project 'ignite'.
-- Backup made before running it: mining_software_backup.sql
-- Run: docker exec -i mariadb mariadb -u root -p"$DB_PASSWORD" < db/migrate_mining_software.sql

USE mining_software;

-- 2. drop the foreign keys that point to the keys we are about to change
--    (MariaDB named them 1, 2, 3 ... per table)
ALTER TABLE comment      DROP FOREIGN KEY `2`, DROP FOREIGN KEY `3`;   -- -> issue, -> pull_request
ALTER TABLE commit_issue DROP FOREIGN KEY `2`;                         -- -> issue
ALTER TABLE pr_issue     DROP FOREIGN KEY `1`, DROP FOREIGN KEY `2`;   -- -> pull_request, -> issue
ALTER TABLE pr_commit    DROP FOREIGN KEY `1`;                         -- -> pull_request
ALTER TABLE review       DROP FOREIGN KEY `1`;                         -- -> pull_request

-- 3. add project_id (existing rows = ignite) and make it part of the keys
ALTER TABLE issue
    ADD COLUMN project_id VARCHAR(255) NOT NULL DEFAULT 'ignite' FIRST,
    DROP PRIMARY KEY,
    ADD PRIMARY KEY (project_id, source, `key`),
    ADD FOREIGN KEY (project_id) REFERENCES project(project_id);

ALTER TABLE `commit`
    ADD COLUMN project_id VARCHAR(255) NOT NULL DEFAULT 'ignite' AFTER sha,
    ADD FOREIGN KEY (project_id) REFERENCES project(project_id);

ALTER TABLE pull_request
    ADD COLUMN project_id VARCHAR(255) NOT NULL DEFAULT 'ignite' FIRST,
    DROP PRIMARY KEY,
    ADD PRIMARY KEY (project_id, pr_number),
    ADD FOREIGN KEY (project_id) REFERENCES project(project_id);

ALTER TABLE comment
    ADD COLUMN project_id VARCHAR(255) NOT NULL DEFAULT 'ignite' AFTER comment_id,
    ADD FOREIGN KEY (project_id) REFERENCES project(project_id),
    ADD FOREIGN KEY (project_id, issue_source, issue_key) REFERENCES issue(project_id, source, `key`),
    ADD FOREIGN KEY (project_id, pr_number) REFERENCES pull_request(project_id, pr_number);

ALTER TABLE review
    ADD COLUMN project_id VARCHAR(255) NOT NULL DEFAULT 'ignite' AFTER review_id,
    ADD FOREIGN KEY (project_id, pr_number) REFERENCES pull_request(project_id, pr_number);

ALTER TABLE commit_issue
    ADD COLUMN project_id VARCHAR(255) NOT NULL DEFAULT 'ignite' AFTER commit_sha,
    DROP PRIMARY KEY,
    ADD PRIMARY KEY (commit_sha, project_id, issue_source, issue_key),
    ADD FOREIGN KEY (project_id, issue_source, issue_key) REFERENCES issue(project_id, source, `key`);

ALTER TABLE pr_issue
    ADD COLUMN project_id VARCHAR(255) NOT NULL DEFAULT 'ignite' FIRST,
    DROP PRIMARY KEY,
    ADD PRIMARY KEY (project_id, pr_number, issue_source, issue_key),
    ADD FOREIGN KEY (project_id, pr_number) REFERENCES pull_request(project_id, pr_number),
    ADD FOREIGN KEY (project_id, issue_source, issue_key) REFERENCES issue(project_id, source, `key`);

ALTER TABLE pr_commit
    ADD COLUMN project_id VARCHAR(255) NOT NULL DEFAULT 'ignite' FIRST,
    DROP PRIMARY KEY,
    ADD PRIMARY KEY (project_id, pr_number, commit_sha),
    ADD FOREIGN KEY (project_id, pr_number) REFERENCES pull_request(project_id, pr_number);

-- 4. new rows must say which project they belong to
ALTER TABLE issue        ALTER COLUMN project_id DROP DEFAULT;
ALTER TABLE `commit`     ALTER COLUMN project_id DROP DEFAULT;
ALTER TABLE pull_request ALTER COLUMN project_id DROP DEFAULT;
ALTER TABLE comment      ALTER COLUMN project_id DROP DEFAULT;
ALTER TABLE review       ALTER COLUMN project_id DROP DEFAULT;
ALTER TABLE commit_issue ALTER COLUMN project_id DROP DEFAULT;
ALTER TABLE pr_issue     ALTER COLUMN project_id DROP DEFAULT;
ALTER TABLE pr_commit    ALTER COLUMN project_id DROP DEFAULT;

-- 5. PR body, searched for issue references by the links step (fill it by re-running the prs step)
ALTER TABLE pull_request ADD COLUMN body MEDIUMTEXT NULL AFTER title;

-- 6. GitHub issue -> Jira issue links (filled by the links step)
CREATE TABLE IF NOT EXISTS issue_issue (
    project_id        VARCHAR(255) NOT NULL,
    issue_source      ENUM('jira','github') NOT NULL,
    issue_key         VARCHAR(32) NOT NULL,
    linked_project_id VARCHAR(255) NOT NULL,
    linked_source     ENUM('jira','github') NOT NULL,
    linked_key        VARCHAR(32) NOT NULL,
    mention_type      ENUM('primary','reference') NOT NULL,
    PRIMARY KEY (project_id, issue_source, issue_key, linked_project_id, linked_source, linked_key),
    FOREIGN KEY (project_id, issue_source, issue_key) REFERENCES issue(project_id, source, `key`),
    FOREIGN KEY (linked_project_id, linked_source, linked_key) REFERENCES issue(project_id, source, `key`)
);
