CREATE TABLE goals (
  goal_id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  version INTEGER NOT NULL CHECK (version >= 1),
  objective TEXT NOT NULL,
  constraints TEXT NOT NULL,
  author TEXT NOT NULL,
  revision INTEGER NOT NULL REFERENCES revisions,
  UNIQUE (name, version)
);

CREATE TABLE reports (
  report_id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  version INTEGER NOT NULL CHECK (version >= 1),
  title TEXT NOT NULL,
  goal_id TEXT NOT NULL REFERENCES goals,
  cutoff TEXT NOT NULL,
  searched TEXT NOT NULL,
  author TEXT NOT NULL,
  proposal_sha256 TEXT NOT NULL UNIQUE,
  revision INTEGER NOT NULL UNIQUE REFERENCES revisions,
  UNIQUE (name, version)
);
CREATE INDEX reports_by_goal ON reports (goal_id);

CREATE TABLE report_inputs (
  input_id TEXT PRIMARY KEY,
  report_id TEXT NOT NULL REFERENCES reports,
  name TEXT NOT NULL,
  text TEXT NOT NULL,
  provided TEXT,
  missing TEXT,
  revision INTEGER NOT NULL REFERENCES revisions,
  CHECK ((provided IS NULL) != (missing IS NULL)),
  UNIQUE (report_id, name)
);

CREATE TABLE arguments (
  argument_id TEXT PRIMARY KEY,
  report_id TEXT NOT NULL REFERENCES reports,
  name TEXT NOT NULL,
  conclusion TEXT NOT NULL,
  reasoning TEXT NOT NULL,
  revision INTEGER NOT NULL REFERENCES revisions,
  UNIQUE (report_id, name)
);

CREATE TABLE report_points (
  point_id TEXT PRIMARY KEY,
  report_id TEXT NOT NULL REFERENCES reports,
  argument_id TEXT REFERENCES arguments,
  role TEXT NOT NULL CHECK (role IN ('premise', 'rival', 'objection', 'reversal', 'experience')),
  claim_id TEXT REFERENCES claims,
  text TEXT,
  revision INTEGER NOT NULL REFERENCES revisions,
  CHECK ((role = 'premise') = (claim_id IS NOT NULL)),
  CHECK ((claim_id IS NULL) != (text IS NULL)),
  CHECK ((role = 'experience') = (argument_id IS NULL))
);
CREATE INDEX report_points_by_report ON report_points (report_id);
CREATE INDEX report_points_by_claim ON report_points (claim_id);

CREATE TABLE point_evidence (
  evidence_id TEXT PRIMARY KEY,
  point_id TEXT NOT NULL REFERENCES report_points,
  finding_id TEXT NOT NULL REFERENCES findings,
  revision INTEGER NOT NULL REFERENCES revisions,
  UNIQUE (point_id, finding_id)
);
CREATE INDEX point_evidence_by_finding ON point_evidence (finding_id);

CREATE TABLE reviews (
  review_id TEXT PRIMARY KEY,
  point_id TEXT NOT NULL REFERENCES report_points,
  reviewer TEXT NOT NULL,
  reviewed_revision INTEGER NOT NULL REFERENCES revisions,
  reason TEXT NOT NULL,
  revision INTEGER NOT NULL REFERENCES revisions
);
CREATE INDEX reviews_by_point ON reviews (point_id);

CREATE TABLE steps (
  step_id TEXT PRIMARY KEY,
  report_id TEXT NOT NULL REFERENCES reports,
  name TEXT NOT NULL,
  action TEXT NOT NULL,
  basis TEXT NOT NULL CHECK (basis IN ('supported practice', 'adaptation', 'hypothesis', 'open choice')),
  validation TEXT NOT NULL,
  fallback TEXT NOT NULL,
  experiment TEXT,
  revision INTEGER NOT NULL REFERENCES revisions,
  UNIQUE (report_id, name)
);

CREATE TABLE step_needs (
  need_id TEXT PRIMARY KEY,
  step_id TEXT NOT NULL REFERENCES steps,
  argument_id TEXT REFERENCES arguments,
  input_id TEXT REFERENCES report_inputs,
  after_step_id TEXT REFERENCES steps,
  revision INTEGER NOT NULL REFERENCES revisions,
  CHECK ((argument_id IS NOT NULL) + (input_id IS NOT NULL) + (after_step_id IS NOT NULL) = 1)
);
CREATE INDEX step_needs_by_step ON step_needs (step_id);
CREATE INDEX step_needs_by_argument ON step_needs (argument_id);
CREATE INDEX step_needs_by_input ON step_needs (input_id);
