-- Preserve the existing bit assignments, primary key and retention index.
-- Wrangler applies this migration as one transaction.
CREATE TABLE usage_days_new (
    installation_id TEXT NOT NULL,
    day TEXT NOT NULL,
    version_major INTEGER NOT NULL,
    version_minor INTEGER NOT NULL,
    version_patch INTEGER NOT NULL,
    features INTEGER NOT NULL CHECK(features BETWEEN 0 AND 15),
    updated_at TEXT NOT NULL,
    PRIMARY KEY(installation_id, day)
);

INSERT INTO usage_days_new
    (installation_id, day, version_major, version_minor, version_patch, features, updated_at)
SELECT installation_id, day, version_major, version_minor, version_patch, features, updated_at
FROM usage_days;

DROP TABLE usage_days;
ALTER TABLE usage_days_new RENAME TO usage_days;
CREATE INDEX usage_day ON usage_days(day, installation_id);
