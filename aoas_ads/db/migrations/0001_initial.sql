-- 0001_initial.sql · AOAS Ads V4 初始库结构
-- 依据：契约 01-data-scope.md §1–§2、执行书 §3.1 DDL。
-- 命名对齐契约 01：ad_row 使用 campaign_id/group_id/target_id 等字段名。
-- 时间点使用带时区 ISO8601 文本；业务日 YYYY-MM-DD；金额整型微单位 *_u；比率小数。
-- 未知值保留 NULL（不得用 0 代替）。

CREATE TABLE scope (
  id TEXT PRIMARY KEY,
  store TEXT NOT NULL,
  market TEXT NOT NULL,
  product TEXT NOT NULL,
  currency TEXT NOT NULL DEFAULT '',
  tz TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  UNIQUE (store, market, product)
);

CREATE TABLE settings (
  key TEXT PRIMARY KEY,
  value_json TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE mapping_profile (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN ('ads', 'sif')),
  sheet_name TEXT NOT NULL DEFAULT '',
  header_fingerprint TEXT NOT NULL,
  mapping_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE (kind, sheet_name, header_fingerprint)
);

CREATE TABLE batch (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN ('ads', 'sif')),
  file_hash TEXT NOT NULL,
  logical_name TEXT NOT NULL,
  blob_key TEXT NOT NULL,
  imported_at TEXT NOT NULL,
  parser_ver TEXT NOT NULL,
  mapping_json TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('active', 'inactive', 'revoked')),
  revoked_at TEXT,
  row_count INTEGER NOT NULL DEFAULT 0 CHECK (row_count >= 0),
  duplicate_of TEXT REFERENCES batch(id),
  idempotency_key TEXT UNIQUE,
  CHECK ((state = 'revoked') = (revoked_at IS NOT NULL))
);
CREATE INDEX ix_batch_file_hash ON batch (file_hash, kind);
CREATE INDEX ix_batch_state ON batch (state, kind);

CREATE TABLE snapshot (
  id TEXT PRIMARY KEY,
  batch_id TEXT NOT NULL REFERENCES batch(id),
  scope_id TEXT NOT NULL REFERENCES scope(id),
  series TEXT NOT NULL CHECK (series IN ('ads', 'sif')),
  start_day TEXT NOT NULL CHECK (length(start_day) = 10 AND date(start_day) IS NOT NULL AND date(start_day) = start_day),
  end_day TEXT NOT NULL CHECK (length(end_day) = 10 AND date(end_day) IS NOT NULL AND date(end_day) = end_day),
  days INTEGER NOT NULL CHECK (days >= 1),
  observed_at TEXT,
  attribution TEXT NOT NULL DEFAULT '',
  coverage TEXT NOT NULL DEFAULT 'full',
  revision INTEGER NOT NULL CHECK (revision > 0),
  active INTEGER NOT NULL CHECK (active IN (0, 1)),
  created_at TEXT NOT NULL DEFAULT '',
  CHECK (start_day <= end_day),
  CHECK (days = 1 + CAST(julianday(end_day) - julianday(start_day) AS INTEGER)),
  CHECK (series <> 'sif' OR days = 1),
  UNIQUE (scope_id, series, start_day, end_day, attribution, coverage, revision)
);
CREATE UNIQUE INDEX ux_snapshot_current
  ON snapshot (scope_id, series, start_day, end_day, attribution, coverage)
  WHERE active = 1;
CREATE INDEX ix_snapshot_day ON snapshot (scope_id, series, days, end_day, active);
CREATE INDEX ix_snapshot_batch ON snapshot (batch_id);

CREATE TABLE ad_row (
  id TEXT PRIMARY KEY,
  snap TEXT NOT NULL REFERENCES snapshot(id),
  src_row INTEGER NOT NULL CHECK (src_row >= 1),
  entity TEXT NOT NULL,
  campaign_id TEXT,
  campaign_name TEXT,
  group_id TEXT,
  group_name TEXT,
  target_id TEXT,
  target_name TEXT,
  sku TEXT,
  sku_list_json TEXT,
  asin TEXT,
  raw_term TEXT,
  term TEXT,
  match_type TEXT,
  target_kind TEXT,
  state TEXT,
  bid_u INTEGER CHECK (bid_u IS NULL OR bid_u >= 0),
  impressions INTEGER CHECK (impressions IS NULL OR impressions >= 0),
  clicks INTEGER CHECK (clicks IS NULL OR clicks >= 0),
  spend_u INTEGER,
  sales_u INTEGER,
  orders INTEGER,
  raw_json TEXT NOT NULL DEFAULT '{}',
  UNIQUE (snap, src_row)
);
CREATE INDEX ix_ad_row_term ON ad_row (snap, term, entity, match_type);
CREATE INDEX ix_ad_row_entity ON ad_row (snap, entity);
CREATE INDEX ix_ad_row_target ON ad_row (campaign_id, group_id, entity, target_id);

CREATE TABLE rank_day (
  snap TEXT NOT NULL REFERENCES snapshot(id),
  term TEXT NOT NULL,
  label TEXT NOT NULL,
  variant TEXT NOT NULL DEFAULT '',
  position INTEGER CHECK (position IS NULL OR position > 0),
  status TEXT NOT NULL CHECK (status IN ('ranked', 'not_indexed', 'zero', 'blank', 'dash', 'invalid')),
  detail TEXT,
  translation TEXT,
  organic_share REAL,
  total_share REAL,
  weekly_volume INTEGER,
  aba_rank INTEGER,
  sp_rank INTEGER,
  sp_campaign TEXT,
  suggested_bid_u INTEGER,
  click_cvr REAL,
  competition TEXT,
  extra_json TEXT NOT NULL DEFAULT '{}',
  src_row INTEGER NOT NULL CHECK (src_row >= 1),
  PRIMARY KEY (snap, term, variant),
  CHECK ((status = 'ranked' AND position IS NOT NULL) OR (status <> 'ranked' AND position IS NULL))
);
CREATE INDEX ix_rank_day_term ON rank_day (term);

CREATE TABLE tracked (
  scope_id TEXT NOT NULL REFERENCES scope(id),
  term TEXT NOT NULL,
  tag TEXT NOT NULL,
  label TEXT NOT NULL DEFAULT '',
  enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
  note TEXT,
  since_day TEXT,
  until_day TEXT,
  updated_at TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (scope_id, term, tag)
);
CREATE INDEX ix_tracked_scope ON tracked (scope_id, enabled);

CREATE TABLE job (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('queued', 'running', 'ready', 'failed', 'cancelled')),
  stage TEXT NOT NULL DEFAULT '',
  processed INTEGER CHECK (processed IS NULL OR processed >= 0),
  total INTEGER CHECK (total IS NULL OR total >= 0),
  cancellable INTEGER NOT NULL DEFAULT 1 CHECK (cancellable IN (0, 1)),
  result_id TEXT,
  error_json TEXT,
  payload_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX ix_job_state ON job (state);

-- 第二阶段（规则/复核/导出/动作）占位表：首批只建结构，不启用业务。
CREATE TABLE rule_set (
  id TEXT PRIMARY KEY,
  owner TEXT NOT NULL,
  ver INTEGER NOT NULL CHECK (ver > 0),
  created_at TEXT NOT NULL,
  state TEXT NOT NULL,
  rules_json TEXT NOT NULL,
  UNIQUE (owner, ver)
);

CREATE TABLE review (
  id TEXT PRIMARY KEY,
  snap TEXT NOT NULL REFERENCES snapshot(id),
  rules TEXT NOT NULL REFERENCES rule_set(id),
  created_at TEXT NOT NULL,
  status TEXT NOT NULL,
  revision INTEGER NOT NULL DEFAULT 1 CHECK (revision > 0)
);
CREATE INDEX ix_review_snap ON review (snap);

CREATE TABLE candidate (
  review_id TEXT NOT NULL REFERENCES review(id),
  row_id TEXT NOT NULL REFERENCES ad_row(id),
  rule_key TEXT NOT NULL,
  why TEXT NOT NULL,
  proposed_json TEXT NOT NULL,
  selected INTEGER NOT NULL DEFAULT 0 CHECK (selected IN (0, 1)),
  final_json TEXT,
  note TEXT,
  PRIMARY KEY (review_id, row_id)
);

CREATE TABLE export_run (
  id TEXT PRIMARY KEY,
  review_id TEXT NOT NULL REFERENCES review(id),
  token TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL,
  file_key TEXT,
  file_hash TEXT,
  state TEXT NOT NULL,
  manifest_json TEXT NOT NULL
);

CREATE TABLE action (
  id TEXT PRIMARY KEY,
  export_id TEXT NOT NULL REFERENCES export_run(id),
  row_id TEXT NOT NULL REFERENCES ad_row(id),
  before_json TEXT NOT NULL,
  desired_json TEXT NOT NULL,
  UNIQUE (export_id, row_id)
);

CREATE TABLE event (
  id TEXT PRIMARY KEY,
  scope_id TEXT REFERENCES scope(id) ON DELETE SET NULL,
  at TEXT NOT NULL,
  kind TEXT NOT NULL,
  action_id TEXT REFERENCES action(id),
  term TEXT,
  evidence_snap TEXT REFERENCES snapshot(id),
  detail_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX ix_event_scope_term_at ON event (scope_id, term, at);

-- 一致性约束（执行书 §3.1）：candidate 行所属快照与 review.snap 必须一致。
CREATE TRIGGER trg_candidate_snapshot_insert
BEFORE INSERT ON candidate
FOR EACH ROW
WHEN EXISTS (
  SELECT 1 FROM ad_row r JOIN review v ON v.id = NEW.review_id
  WHERE r.id = NEW.row_id AND r.snap <> v.snap
)
BEGIN
  SELECT RAISE(ABORT, 'candidate_snapshot_mismatch');
END;

CREATE TRIGGER trg_candidate_snapshot_update
BEFORE UPDATE OF review_id, row_id ON candidate
FOR EACH ROW
WHEN EXISTS (
  SELECT 1 FROM ad_row r JOIN review v ON v.id = NEW.review_id
  WHERE r.id = NEW.row_id AND r.snap <> v.snap
)
BEGIN
  SELECT RAISE(ABORT, 'candidate_snapshot_mismatch');
END;

-- action 的 row_id 必须属于同一 export_run 对应 review 的候选清单。
CREATE TRIGGER trg_action_in_review_insert
BEFORE INSERT ON action
FOR EACH ROW
WHEN NOT EXISTS (
  SELECT 1 FROM export_run e
  JOIN candidate c ON c.review_id = e.review_id
  WHERE e.id = NEW.export_id AND c.row_id = NEW.row_id
)
BEGIN
  SELECT RAISE(ABORT, 'action_not_in_review');
END;

CREATE TRIGGER trg_action_in_review_update
BEFORE UPDATE OF export_id, row_id ON action
FOR EACH ROW
WHEN NOT EXISTS (
  SELECT 1 FROM export_run e
  JOIN candidate c ON c.review_id = e.review_id
  WHERE e.id = NEW.export_id AND c.row_id = NEW.row_id
)
BEGIN
  SELECT RAISE(ABORT, 'action_not_in_review');
END;

-- event 的证据快照/动作必须与事件范围一致。
CREATE TRIGGER trg_event_scope_insert
BEFORE INSERT ON event
FOR EACH ROW
WHEN (
  NEW.scope_id IS NOT NULL AND NEW.evidence_snap IS NOT NULL AND
  COALESCE((SELECT s.scope_id FROM snapshot s WHERE s.id = NEW.evidence_snap), '') <> NEW.scope_id
)
OR (
  NEW.scope_id IS NOT NULL AND NEW.action_id IS NOT NULL AND EXISTS (
    SELECT 1 FROM action a
    JOIN ad_row r ON r.id = a.row_id
    JOIN snapshot s ON s.id = r.snap
    WHERE a.id = NEW.action_id AND s.scope_id <> NEW.scope_id
  )
)
BEGIN
  SELECT RAISE(ABORT, 'event_scope_mismatch');
END;
