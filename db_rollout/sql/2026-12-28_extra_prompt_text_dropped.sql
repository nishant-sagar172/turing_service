-- One prompt for all clients: the text per client is not used any more.
ALTER TABLE client_config DROP COLUMN analysis_prompt_hint;
SELECT 'client_config.analysis_prompt_hint deleted';
