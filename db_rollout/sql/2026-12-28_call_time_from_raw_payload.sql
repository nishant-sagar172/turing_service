-- Calls saved before voice_created_at existed: the time from the provider's raw record.
-- updated_at is left as it is: this is not a change to the call.
SET LOCAL timezone = 'UTC';  -- a time without an offset is UTC, as the app reads it
WITH filled AS (
    UPDATE calls
       SET voice_created_at = (raw_payload->>'created_at')::timestamptz
     WHERE voice_created_at IS NULL
       AND pg_input_is_valid(raw_payload->>'created_at', 'timestamptz')
    RETURNING 1
)
SELECT count(*) || ' calls given their call time' FROM filled;
