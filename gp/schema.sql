-- Global Pulse — phase 1 schema.
-- Red lines: articles keep title, link, source name and a snippet of at most
-- 300 characters. No full text, no images. Times are UTC ISO-8601 strings
-- ("YYYY-MM-DDTHH:MM:SSZ") so they compare correctly as text.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS stories (
    id              INTEGER PRIMARY KEY,
    lang            TEXT NOT NULL CHECK (lang IN ('ar', 'en')),  -- clustering is per language in phase 1
    rep_title       TEXT NOT NULL,
    iptc_code       TEXT,                 -- NULL = unclassified (goes to review)
    importance      REAL NOT NULL DEFAULT 0,
    rank_reason     TEXT,
    first_seen      TEXT NOT NULL,
    last_seen       TEXT NOT NULL,
    source_count    INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_stories_last_seen ON stories(last_seen);

CREATE TABLE IF NOT EXISTS articles (
    id              INTEGER PRIMARY KEY,
    title           TEXT NOT NULL,
    url             TEXT NOT NULL UNIQUE,  -- canonical original link
    source_name     TEXT NOT NULL,
    lang            TEXT NOT NULL CHECK (lang IN ('ar', 'en')),
    snippet         TEXT CHECK (snippet IS NULL OR length(snippet) <= 300),
    published_at    TEXT,
    fetched_at      TEXT NOT NULL,
    story_id        INTEGER REFERENCES stories(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_articles_fetched_at ON articles(fetched_at);
CREATE INDEX IF NOT EXISTS idx_articles_story ON articles(story_id);

-- Independent copy of each story's sources, so a story keeps its attribution
-- for 90 days after the articles themselves are deleted at 30.
CREATE TABLE IF NOT EXISTS story_sources (
    story_id        INTEGER NOT NULL REFERENCES stories(id) ON DELETE CASCADE,
    source_name     TEXT NOT NULL,
    url             TEXT NOT NULL,
    title           TEXT NOT NULL,
    published_at    TEXT,
    PRIMARY KEY (story_id, url)
);

CREATE TABLE IF NOT EXISTS fetch_log (
    id              INTEGER PRIMARY KEY,
    source_name     TEXT NOT NULL,
    fetched_at      TEXT NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('ok', 'not_modified', 'error', 'skipped_backoff')),
    item_count      INTEGER NOT NULL DEFAULT 0,
    error           TEXT
);
CREATE INDEX IF NOT EXISTS idx_fetch_log_fetched_at ON fetch_log(fetched_at);

-- Operational state for conditional requests and backoff (not news data).
CREATE TABLE IF NOT EXISTS source_state (
    source_id             TEXT PRIMARY KEY,
    etag                  TEXT,
    last_modified         TEXT,
    consecutive_failures  INTEGER NOT NULL DEFAULT 0,
    next_attempt_at       TEXT
);

-- Review list: stories the keyword rules could not place (no hit, or a tie).
CREATE VIEW IF NOT EXISTS review_unclassified AS
    SELECT s.id, s.lang, s.rep_title, s.source_count, s.first_seen, s.last_seen
    FROM stories s
    WHERE s.iptc_code IS NULL
    ORDER BY s.source_count DESC, s.last_seen DESC;
