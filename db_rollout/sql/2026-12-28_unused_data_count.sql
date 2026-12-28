SELECT 'campaigns: recipient lists' AS "to delete", count(recipients_snapshot) AS "rows with data" FROM batches
UNION ALL SELECT 'calls: provider''s raw records', count(raw_payload) FROM calls
UNION ALL SELECT 'call analysis: AI''s raw replies', count(raw_llm_response) FROM call_analysis
UNION ALL SELECT 'agents: provider copies', count(snapshot) FROM agent_catalog
UNION ALL SELECT 'phone numbers: provider copies', count(snapshot) FROM phone_number_catalog
UNION ALL SELECT 'request log', count(*) FROM request_logs
UNION ALL SELECT 'agent alerts', count(*) FROM agent_drift_events
UNION ALL SELECT 'clients: approved by', count(approved_by) FROM clients
UNION ALL SELECT 'client settings: visible fields', count(visible_fields) FROM client_config
UNION ALL SELECT 'client settings: free-form JSON', count(settings) FROM client_config
UNION ALL SELECT 'agents: first seen', count(first_seen_at) FROM agent_catalog
UNION ALL SELECT 'calls: cost in cents', count(cost_cents) FROM calls
UNION ALL SELECT 'campaigns: mode (always "batch")', count(mode) FROM batches
UNION ALL SELECT 'campaigns: retry settings copy', count(retry_config) FROM batches
UNION ALL SELECT 'API keys: expiry date (never checked)', count(expires_at) FROM client_api_keys;
