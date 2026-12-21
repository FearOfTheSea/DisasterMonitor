-- Equality lookups for retained editions must also support long publisher URLs.
CREATE INDEX IF NOT EXISTS news_observation_url_idx
    ON news_observation USING hash (canonical_url);
