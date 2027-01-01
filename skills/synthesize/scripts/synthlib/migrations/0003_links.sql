CREATE TABLE questions (
  question_id TEXT PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  text TEXT NOT NULL,
  author TEXT NOT NULL,
  revision INTEGER NOT NULL REFERENCES revisions
);

CREATE TABLE claims (
  claim_id TEXT PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  question_id TEXT NOT NULL REFERENCES questions,
  text TEXT NOT NULL,
  scope TEXT NOT NULL,
  author TEXT NOT NULL,
  revision INTEGER NOT NULL REFERENCES revisions
);
CREATE INDEX claims_by_question ON claims (question_id);

CREATE TABLE studies (
  study_id TEXT PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  text TEXT NOT NULL,
  unknown_dependence TEXT,
  author TEXT NOT NULL,
  revision INTEGER NOT NULL REFERENCES revisions
);

CREATE VIEW named_records AS
SELECT name, question_id AS record_id FROM questions
UNION ALL SELECT name, claim_id FROM claims
UNION ALL SELECT name, study_id FROM studies;

CREATE TABLE links (
  link_id TEXT PRIMARY KEY,
  from_id TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('supports', 'challenges', 'qualifies', 'reports', 'derives', 'supersedes')),
  to_id TEXT NOT NULL,
  reason TEXT NOT NULL,
  author TEXT NOT NULL,
  revision INTEGER NOT NULL REFERENCES revisions,
  CHECK (from_id != to_id),
  UNIQUE (from_id, kind, to_id, author, reason)
);
CREATE INDEX links_by_target ON links (to_id, kind);

CREATE TABLE exclusions (
  exclusion_id TEXT PRIMARY KEY,
  question_id TEXT NOT NULL REFERENCES questions,
  record_id TEXT NOT NULL,
  reason TEXT NOT NULL,
  author TEXT NOT NULL,
  revision INTEGER NOT NULL REFERENCES revisions,
  UNIQUE (question_id, record_id, author, reason)
);
