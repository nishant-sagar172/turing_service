-- A client's settings, agents and phone numbers are on its own row in clients (migration 0036). This also deletes the
-- plain webhook secrets, the extra prompt text and results_lookback_days, which the new version does not use.
DROP TABLE client_config, client_agent_config, client_phone_numbers;
SELECT 'client_config, client_agent_config and client_phone_numbers deleted';
