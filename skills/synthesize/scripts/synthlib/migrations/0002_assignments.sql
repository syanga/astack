CREATE TABLE assignments (
  assignment_id TEXT PRIMARY KEY,
  source_revision_id TEXT NOT NULL REFERENCES source_revisions,
  channel TEXT NOT NULL,
  first INTEGER NOT NULL,
  last INTEGER CHECK (last >= first),
  context_first INTEGER NOT NULL,
  context_last INTEGER,
  role TEXT NOT NULL,
  replicate INTEGER NOT NULL CHECK (replicate >= 1),
  recipe TEXT NOT NULL,
  revision INTEGER NOT NULL REFERENCES revisions
);
CREATE INDEX assignments_by_range ON assignments (source_revision_id, channel, first);

CREATE TABLE held_packets (
  held_id TEXT PRIMARY KEY,
  assignment TEXT NOT NULL,
  source_revision_id TEXT NOT NULL REFERENCES source_revisions,
  packet_sha256 TEXT NOT NULL UNIQUE,
  packet TEXT NOT NULL,
  file_name TEXT,
  revision INTEGER NOT NULL REFERENCES revisions
);
CREATE INDEX held_packets_by_assignment ON held_packets (assignment);

CREATE TABLE assignment_steps (
  step_id TEXT PRIMARY KEY,
  assignment TEXT NOT NULL,
  version INTEGER NOT NULL CHECK (version >= 1),
  action TEXT NOT NULL CHECK (action IN ('assign', 'accept', 'hold', 'settle', 'fail')),
  state TEXT NOT NULL CHECK (state IN ('assigned', 'accepted', 'failed')),
  attempt INTEGER NOT NULL,
  due TEXT,
  packet_id TEXT REFERENCES packets,
  held_id TEXT REFERENCES held_packets,
  reason TEXT,
  reviewer TEXT,
  overrode TEXT,
  revision INTEGER NOT NULL REFERENCES revisions,
  created_at TEXT NOT NULL,
  UNIQUE (assignment, version)
);
CREATE INDEX assignment_steps_by_held_packet ON assignment_steps (held_id);

CREATE VIEW assignment_states AS
SELECT * FROM assignment_steps AS step
WHERE version = (SELECT max(version) FROM assignment_steps AS every WHERE every.assignment = step.assignment);

CREATE VIEW open_holds AS
SELECT held_packets.*, step.version AS held_at_version, step.reason AS why
FROM held_packets JOIN assignment_steps AS step USING (held_id)
WHERE step.action = 'hold' AND NOT EXISTS (
  SELECT 1 FROM assignment_steps AS later
  WHERE later.assignment = step.assignment AND later.action = 'settle' AND later.version > step.version);
