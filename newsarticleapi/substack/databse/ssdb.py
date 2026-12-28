import os
import json
import sqlite3
from ..substack import setupURL


DEFAULT_DB_PATH = os.path.join(os.path.dirname(__file__), "substack.db")
DEFAULT_PRIORITY_PATH = os.path.join(os.path.dirname(__file__), "priority.txt")

# rating for a creator who was on an earlier leaderboard but not the latest one.
# setup keeps them instead of deleting them, so their saved articles still rank on
# export: below every current creator (0-3), above articles with no known creator.
STALE_RATING = 5


class SubstackDB:
    SCHEMA = """
    CREATE TABLE IF NOT EXISTS urls (
        handle TEXT PRIMARY KEY,
        url    TEXT NOT NULL,
        rating INTEGER NOT NULL DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS tags (
        handle TEXT NOT NULL,
        tag    TEXT NOT NULL,
        PRIMARY KEY (handle, tag)
    );

    -- link host -> creator handle, recorded during each articles run, so a saved
    -- article on a custom domain (www.slowboring.com) can be traced to its creator.
    -- kept across refreshCreators; rows for deleted (404) creators just drop out of the join.
    CREATE TABLE IF NOT EXISTS domains (
        host   TEXT PRIMARY KEY,
        handle TEXT NOT NULL
    );
    """

    def __init__(self, dbPath: str = DEFAULT_DB_PATH):
        self.conn = sqlite3.connect(dbPath)
        self.initDb()

    def initDb(self) -> None:
        with self.conn:
            self.conn.executescript(self.SCHEMA)

    def insertCreator(
        self,
        handle: str,
        tags: list[str] | None = None,
        url: str | None = None,
        rating: int = 0
    ) -> str:
        if url is None:
            url = setupURL(handle)
        with self.conn:
            # a creator can appear in several categories with different ratings;
            # keep the best (lowest) one. rating is NOT NULL, so MIN needs no COALESCE.
            self.conn.execute(
                "INSERT INTO urls(handle, url, rating) VALUES (?, ?, ?) "
                "ON CONFLICT(handle) DO UPDATE SET rating = MIN(excluded.rating, urls.rating)",
                (handle, url, rating),
            )
            for tag in (tags or []):
                self.conn.execute("INSERT OR IGNORE INTO tags(handle, tag) VALUES (?, ?)", (handle, tag))
        return url

    def refreshCreators(self, creators: list[tuple[str, list[str], str, int]]) -> None:
        # refresh the creators from a new scrape of (handle, tags, url, rating) in ONE
        # transaction: if anything fails, sqlite rolls back and the old DB is untouched.
        # nobody is deleted. every creator first drops to STALE_RATING, then each one in
        # the scrape gets its fresh rating back; the upsert keeps the lowest, so a handle
        # seen in several categories keeps its best. creators missing from the scrape
        # stay at STALE_RATING with their last tags. a re-seen creator's tags are cleared
        # first, so a category it left (or one substack renamed) doesn't linger.
        seen = {handle for handle, _, _, _ in creators}
        with self.conn:
            self.conn.execute("UPDATE urls SET rating = ?", (STALE_RATING,))
            self.conn.executemany("DELETE FROM tags WHERE handle = ?", [(h,) for h in seen])
            for handle, tags, url, rating in creators:
                self.conn.execute(
                    "INSERT INTO urls(handle, url, rating) VALUES (?, ?, ?) "
                    "ON CONFLICT(handle) DO UPDATE SET url = excluded.url, "
                    "rating = MIN(excluded.rating, urls.rating)",
                    (handle, url, rating),
                )
                for tag in tags:
                    self.conn.execute("INSERT OR IGNORE INTO tags(handle, tag) VALUES (?, ?)", (handle, tag))

    def insertTag(self, handle: str, tag: str) -> None:
        with self.conn:
            self.conn.execute("INSERT OR IGNORE INTO tags(handle, tag) VALUES (?, ?)", (handle, tag))

    def getSubscribe(self, path: str = DEFAULT_PRIORITY_PATH) -> None:
        with open(path) as f:
            handles = [line.strip() for line in f if line.strip()]

        with self.conn:
            self.conn.execute("DROP TABLE IF EXISTS priority")
            self.conn.execute("CREATE TABLE priority (handle TEXT)")
            self.conn.executemany("INSERT INTO priority(handle) VALUES (?)", [(h,) for h in handles])

    def deleteCreator(self, handle: str) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM urls WHERE handle = ?", (handle,))
            self.conn.execute("DELETE FROM tags WHERE handle = ?", (handle,))

    def getAllHandles(self) -> list[str]:
        
        rows = self.conn.execute("SELECT handle FROM urls ORDER BY rating ASC").fetchall()
        return [r[0] for r in rows]

    def getUrl(self, handle: str) -> str | None:
        row = self.conn.execute("SELECT url FROM urls WHERE handle = ?", (handle,)).fetchone()
        return row[0] if row else None

    def getRating(self, handle: str) -> int | None:
        row = self.conn.execute("SELECT rating FROM urls WHERE handle = ?", (handle,)).fetchone()
        return row[0] if row else None

    def getTags(self, handle: str) -> list[str]:
        rows = self.conn.execute("SELECT tag FROM tags WHERE handle = ?", (handle,)).fetchall()
        return [r[0] for r in rows]

    def getHandlesByTag(self, tag: str) -> list[str]:
        # rating lives on urls, so join to sort; lower rating = better (best first)
        rows = self.conn.execute(
            "SELECT t.handle FROM tags t JOIN urls u ON u.handle = t.handle "
            "WHERE t.tag = ? ORDER BY u.rating ASC",
            (tag,),
        ).fetchall()
        return [r[0] for r in rows]

    def recordDomains(self, handle: str, hosts) -> None:
        with self.conn:
            self.conn.executemany(
                "INSERT OR REPLACE INTO domains(host, handle) VALUES (?, ?)",
                [(host, handle) for host in hosts if host],
            )

    def getHostRatings(self) -> dict[str, int]:
        # handle.substack.com covers files saved before the domains table existed;
        # the domains join adds custom hosts. only creators still in urls get a rating.
        ratings = {
            f"{handle}.substack.com": rating
            for handle, rating in self.conn.execute("SELECT handle, rating FROM urls")
        }
        rows = self.conn.execute(
            "SELECT d.host, u.rating FROM domains d JOIN urls u ON u.handle = d.handle"
        )
        ratings.update({host: rating for host, rating in rows})
        return ratings

    def countHandles(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM urls").fetchone()[0]

    def countCurrentHandles(self) -> int:
        # creators on the latest leaderboards or in creatorRecs (not STALE_RATING)
        return self.conn.execute("SELECT COUNT(*) FROM urls WHERE rating < ?", (STALE_RATING,)).fetchone()[0]

    def restoreCreator(self, handle: str, tags: list[str], url: str) -> bool:
        # used only by the one-time jsontools.restoreOldHandles: add a creator lost to an
        # old wipe at STALE_RATING. a creator already here is left untouched. True if added.
        with self.conn:
            added = self.conn.execute(
                "INSERT OR IGNORE INTO urls(handle, url, rating) VALUES (?, ?, ?)",
                (handle, url, STALE_RATING),
            ).rowcount == 1
            if added:
                self.conn.executemany(
                    "INSERT OR IGNORE INTO tags(handle, tag) VALUES (?, ?)", [(handle, t) for t in tags]
                )
        return added

    def mapDomain(self, host: str, handle: str) -> None:
        # like recordDomains, but never replaces a mapping an articles run already made
        with self.conn:
            self.conn.execute("INSERT OR IGNORE INTO domains(host, handle) VALUES (?, ?)", (host, handle))

    def close(self) -> None:
        self.conn.close()
