BEGIN;

-- Updates zone metadata only; this does not change radar notification state.
UPDATE zones
SET is_ftt_candidate = COALESCE(total_takeovers = 0, FALSE)
WHERE is_ftt_candidate IS DISTINCT FROM COALESCE(total_takeovers = 0, FALSE);

COMMIT;
