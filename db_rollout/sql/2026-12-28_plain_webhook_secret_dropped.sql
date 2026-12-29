-- The webhook secret is now stored encrypted (webhook_secret_enc).
ALTER TABLE client_config DROP COLUMN webhook_secret;
SELECT 'plain webhook secrets deleted';
