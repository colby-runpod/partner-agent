-- Apply separately after deployment approval, with the migration identity.
-- Operational transport state only. Preserve legacy delivery receipts.
CREATE TABLE IF NOT EXISTS partner_agent.posting_delivery (
    namespace TEXT NOT NULL,
    id TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY (namespace,id)
);
GRANT SELECT, INSERT, UPDATE ON partner_agent.posting_delivery TO agent_runtime;

-- Import legacy receipts and uncertain sends BEFORE starting the new poster.
-- Only the Team Partner Agent namespace; preserve original tables for audit/rollback.
INSERT INTO partner_agent.posting_delivery(namespace,id,data)
SELECT 'team-partner-posting-v1', id,
  CASE WHEN COALESCE(ts,'') <> ''
    THEN json_build_object('state','sent','ts',ts,'channel',snapshot::json->>'channel')::text
    ELSE json_build_object('state','sending','channel',snapshot::json->>'channel','legacy_hold',true)::text
  END
FROM partner_agent.outbox_delivery
WHERE namespace='T06F03V8NUQ:U0C7372ET45'
AND (COALESCE(ts,'') <> '' OR state IN ('sending','sync','deciding'))
ON CONFLICT(namespace,id) DO NOTHING;
