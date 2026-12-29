-- Results are sent until the client takes them, however old. client_config.no_response_hours replaced this.
ALTER TABLE client_config DROP COLUMN results_lookback_days;
SELECT 'one column deleted';
