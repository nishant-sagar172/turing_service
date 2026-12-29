-- The hours each agent already has in Bolna, from the copy the version before kept, and each client's from its agents'.
-- A second run finds nothing: the agents' hours are noted by then.
CREATE TEMP TABLE found ON COMMIT DROP AS
SELECT voice_agent_id, (hours->>'call_start_hour')::int AS start_hour, (hours->>'call_end_hour')::int AS end_hour
  FROM (SELECT voice_agent_id, call_start_hour,
               coalesce(nullif(snapshot->'calling_guardrails', 'null'), snapshot->'agent_config'->'calling_guardrails') AS hours
          FROM agent_catalog) a
 WHERE call_start_hour IS NULL
   AND hours->>'call_start_hour' ~ '^([01]?[0-9]|2[0-3])$' AND hours->>'call_end_hour' ~ '^([01]?[0-9]|2[0-3])$';
UPDATE agent_catalog a SET call_start_hour = f.start_hour, call_end_hour = f.end_hour
  FROM found f WHERE f.voice_agent_id = a.voice_agent_id;
-- Several agents with different hours: the hours they have in common.
CREATE TEMP TABLE kept ON COMMIT DROP AS
SELECT u.client_id, max(f.start_hour) AS start_hour, min(f.end_hour) AS end_hour
  FROM found f JOIN client_agent_config u ON u.voice_agent_id = f.voice_agent_id AND u.enabled
 GROUP BY u.client_id HAVING max(f.start_hour) < min(f.end_hour);
UPDATE client_config s SET call_start_hour = k.start_hour, call_end_hour = k.end_hour
  FROM kept k WHERE k.client_id = s.client_id;
SELECT coalesce((SELECT 'kept from Bolna for ' || string_agg(c.slug, ', ' ORDER BY c.slug) || '; '
                   FROM kept k JOIN clients c ON c.id = k.client_id), '')
       || coalesce('calls allowed: ' || string_agg(c.slug || ' ' || s.call_start_hour || ':00-' || s.call_end_hour || ':00', ', ' ORDER BY c.slug), 'no clients yet')
  FROM client_config s JOIN clients c ON c.id = s.client_id;
