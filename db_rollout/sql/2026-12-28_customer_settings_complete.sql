-- A client added by the old version after the migrations has no settings, or empty ones.
INSERT INTO client_config (id, client_id, analysis_llm_provider, analysis_llm_model)
SELECT gen_random_uuid(), id, :'provider', :'model' FROM clients
ON CONFLICT (client_id) DO NOTHING;
UPDATE client_config
   SET analysis_llm_provider = coalesce(analysis_llm_provider, :'provider'),
       analysis_llm_model = coalesce(analysis_llm_model, :'model'),
       default_workflow_code = coalesce(default_workflow_code, 'opd')
 WHERE analysis_llm_provider IS NULL OR analysis_llm_model IS NULL OR default_workflow_code IS NULL;
ALTER TABLE client_config
    ALTER COLUMN analysis_llm_provider SET NOT NULL,
    ALTER COLUMN analysis_llm_model SET NOT NULL,
    ALTER COLUMN default_workflow_code SET NOT NULL;
SELECT 'every client has its settings (' || count(*) || ')' FROM client_config;
