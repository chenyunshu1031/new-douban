-- One entry per visible work. Different releases can have identical titles.
-- The homepage uses equality. A contains search still needs its ILIKE predicate.
CREATE INDEX ix_works_title ON pj2.works (title) WHERE state='active';
