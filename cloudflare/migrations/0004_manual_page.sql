-- 手で入れたページ（Muse などが netkeiba から写した出馬表。2026-12-13）。proxy が自分で取れない時に使う
CREATE TABLE IF NOT EXISTS manual_page (k TEXT PRIMARY KEY, url TEXT NOT NULL, ctype TEXT NOT NULL, body TEXT NOT NULL, src TEXT, at INTEGER NOT NULL);
