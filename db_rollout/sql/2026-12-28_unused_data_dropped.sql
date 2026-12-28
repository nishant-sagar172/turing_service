-- What the app no longer uses. Run after the version of 2026-12-28 is live.
ALTER TABLE batches DROP COLUMN recipients_snapshot;
ALTER TABLE calls DROP COLUMN raw_payload;
ALTER TABLE call_analysis DROP COLUMN raw_llm_response;
ALTER TABLE agent_catalog DROP COLUMN snapshot;
ALTER TABLE phone_number_catalog DROP COLUMN snapshot;
ALTER TABLE clients DROP COLUMN approved_by;
ALTER TABLE client_config DROP COLUMN visible_fields;
ALTER TABLE client_config DROP COLUMN settings;
ALTER TABLE agent_catalog DROP COLUMN first_seen_at;
ALTER TABLE calls DROP COLUMN cost_cents;
ALTER TABLE batches DROP COLUMN mode;
ALTER TABLE batches DROP COLUMN retry_config;
ALTER TABLE client_api_keys DROP COLUMN expires_at;
DROP TABLE request_logs;
DROP TABLE agent_drift_events;
SELECT 'thirteen columns, the request log and the agent alerts deleted';
