-- A client the old version added after the migrations has its settings, agents and numbers only in the old tables.
-- Every other client has its Bolna key on its own row by now.
CREATE TEMP TABLE late ON COMMIT DROP AS
SELECT id FROM clients WHERE voice_engine_api_key_enc IS NULL;
-- The old version made the settings row only once something was set: without one, the client used the server's AI model.
UPDATE clients
   SET analysis_llm_provider = :'provider',
       analysis_llm_model = coalesce(nullif(:'model', ''),
           CASE :'provider' WHEN 'anthropic' THEN 'claude-haiku-4-5-20251001' ELSE 'gpt-5.6-luna' END)
 WHERE id IN (SELECT id FROM late) AND id NOT IN (SELECT client_id FROM client_config)
   AND analysis_llm_provider = 'openai' AND analysis_llm_model = 'gpt-5.6-luna';
UPDATE client_config
   SET analysis_llm_provider = coalesce(nullif(analysis_llm_provider, ''), :'provider'),
       analysis_llm_model = coalesce(nullif(analysis_llm_model, ''), nullif(:'model', ''),
           CASE coalesce(nullif(analysis_llm_provider, ''), :'provider')
               WHEN 'anthropic' THEN 'claude-haiku-4-5-20251001' ELSE 'gpt-5.6-luna' END)
 WHERE client_id IN (SELECT id FROM late) AND (coalesce(analysis_llm_provider, '') = '' OR coalesce(analysis_llm_model, '') = '');
DO $$
BEGIN
    EXECUTE (SELECT 'UPDATE clients c SET ' || string_agg(format('%1$I = coalesce(s.%1$I, c.%1$I)', o.column_name), ', ')
                    || ' FROM client_config s WHERE s.client_id = c.id AND c.id IN (SELECT id FROM late)'
               FROM information_schema.columns o JOIN information_schema.columns n
                 ON n.table_schema = 'public' AND n.table_name = 'clients' AND n.column_name = o.column_name
              WHERE o.table_schema = 'public' AND o.table_name = 'client_config'
                AND o.column_name NOT IN ('id', 'created_at', 'updated_at'));
END $$;
UPDATE clients c SET agents = a.agents
  FROM (SELECT client_id, jsonb_object_agg(voice_agent_id, jsonb_build_object('enabled', enabled,
                   'display_name', display_name, 'variable_overrides', variable_overrides)) AS agents
          FROM client_agent_config GROUP BY client_id) a
 WHERE a.client_id = c.id AND c.id IN (SELECT id FROM late);
UPDATE clients c SET phone_numbers = p.numbers
  FROM (SELECT u.client_id, jsonb_agg(n.phone_number ORDER BY n.phone_number) AS numbers
          FROM client_phone_numbers u JOIN phone_number_catalog n ON n.id = u.phone_number_id GROUP BY u.client_id) p
 WHERE p.client_id = c.id AND c.id IN (SELECT id FROM late);
SELECT 'copied for ' || string_agg(c.slug, ', ' ORDER BY c.slug) FROM clients c WHERE c.id IN (SELECT id FROM late);
