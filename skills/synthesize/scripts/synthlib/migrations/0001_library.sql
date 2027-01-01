CREATE TABLE migrations (name TEXT PRIMARY KEY, applied_at TEXT NOT NULL);

CREATE TABLE library (library_id TEXT PRIMARY KEY, created_at TEXT NOT NULL);

CREATE TABLE revisions (revision INTEGER PRIMARY KEY, action TEXT NOT NULL, created_at TEXT NOT NULL);

CREATE TABLE sources (
  source_id TEXT PRIMARY KEY,
  revision INTEGER NOT NULL REFERENCES revisions
);

CREATE TABLE locators (
  locator_id TEXT PRIMARY KEY,
  source_id TEXT NOT NULL REFERENCES sources,
  locator TEXT NOT NULL,
  key_version INTEGER NOT NULL,
  key TEXT NOT NULL,
  loose_key TEXT NOT NULL,
  revision INTEGER NOT NULL REFERENCES revisions
);
CREATE INDEX locators_by_key ON locators (key_version, key);
CREATE INDEX locators_by_loose_key ON locators (key_version, loose_key);
CREATE INDEX locators_by_source ON locators (source_id);

CREATE TABLE source_revisions (
  source_revision_id TEXT PRIMARY KEY,
  source_id TEXT NOT NULL REFERENCES sources,
  label TEXT,
  title TEXT,
  author TEXT,
  published TEXT,
  role TEXT NOT NULL CHECK (role IN ('source', 'synthesis')),
  origin TEXT CHECK (origin IN ('supplied', 'discovered')),
  access TEXT,
  file_name TEXT,
  content_sha256 TEXT,
  stored_file TEXT,
  request_sha256 TEXT NOT NULL,
  revision INTEGER NOT NULL REFERENCES revisions,
  CHECK (stored_file IS NULL OR content_sha256 IS NOT NULL)
);
CREATE INDEX source_revisions_by_source ON source_revisions (source_id, revision);
CREATE INDEX source_revisions_by_content ON source_revisions (content_sha256);

CREATE TABLE extents (
  extent_id TEXT PRIMARY KEY,
  source_revision_id TEXT NOT NULL REFERENCES source_revisions,
  channel TEXT NOT NULL,
  unit TEXT NOT NULL,
  first INTEGER NOT NULL,
  last INTEGER CHECK (last >= first),
  UNIQUE (source_revision_id, channel)
);

CREATE TABLE packets (
  packet_id TEXT PRIMARY KEY,
  source_revision_id TEXT NOT NULL REFERENCES source_revisions,
  assignment TEXT,
  packet_sha256 TEXT NOT NULL UNIQUE,
  packet TEXT NOT NULL,
  revision INTEGER NOT NULL REFERENCES revisions
);
CREATE INDEX packets_by_source_revision ON packets (source_revision_id);
CREATE INDEX packets_by_assignment ON packets (assignment);

CREATE TABLE passages (
  passage_no INTEGER PRIMARY KEY,
  passage_id TEXT NOT NULL UNIQUE,
  source_revision_id TEXT NOT NULL REFERENCES source_revisions,
  channel TEXT NOT NULL,
  first INTEGER NOT NULL,
  last INTEGER NOT NULL CHECK (last >= first),
  heading TEXT,
  text TEXT,
  revision INTEGER NOT NULL REFERENCES revisions
);
CREATE INDEX passages_by_range ON passages (source_revision_id, channel, first);

CREATE TABLE findings (
  finding_id TEXT PRIMARY KEY REFERENCES passages (passage_id),
  packet_id TEXT NOT NULL REFERENCES packets,
  kind TEXT NOT NULL CHECK (kind IN ('quotation', 'reported result', 'inference')),
  region TEXT,
  conditions TEXT,
  limits TEXT,
  quote_check TEXT CHECK (quote_check IN ('matched', 'not checkable'))
);
CREATE INDEX findings_by_packet ON findings (packet_id);

CREATE TABLE coverage (
  coverage_id TEXT PRIMARY KEY,
  packet_id TEXT NOT NULL REFERENCES packets,
  source_revision_id TEXT NOT NULL REFERENCES source_revisions,
  channel TEXT NOT NULL,
  first INTEGER NOT NULL,
  last INTEGER CHECK (last >= first),
  gap_reason TEXT,
  affects TEXT,
  CHECK (affects IS NULL OR gap_reason IS NOT NULL)
);
CREATE INDEX coverage_by_source_revision ON coverage (source_revision_id);

CREATE TABLE text_index (indexed_through INTEGER NOT NULL);
INSERT INTO text_index VALUES (0);

CREATE VIEW searchable AS
SELECT passage_no, heading, text || coalesce(char(10) || conditions, '') || coalesce(char(10) || limits, '') AS body
FROM passages LEFT JOIN findings ON finding_id = passage_id
WHERE text IS NOT NULL;
