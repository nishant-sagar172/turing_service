-- Saved and never read. The call itself has its agent and campaign, and analyzed_at the time.
ALTER TABLE calls DROP COLUMN voice_created_at;
ALTER TABLE call_analysis
    DROP COLUMN IF EXISTS agent_id,
    DROP COLUMN IF EXISTS batch_id,
    DROP COLUMN IF EXISTS created_at,
    DROP COLUMN IF EXISTS updated_at;
SELECT 'five columns deleted';
