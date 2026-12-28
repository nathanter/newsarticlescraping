import argparse
import datetime
import glob
import json
import math
import os
from urllib.parse import urlparse

from .. import jsontools
from . import scraper
from . import substack
from .databse import datasetup
from .databse import ssdb


# articles are merged into combined/substacks/part-NNNN.jsonl (anchored to the
# project root inside jsontools, so it works from any cwd)
BASE_DIR = os.path.dirname(__file__)
COMBINED_FOLDER = os.path.join(jsontools.COMBINED_ROOT, "substacks")
DEFAULTARTICLECAP = 5000

# hand-curated creators live alongside the db, one per line: "handle: Tag1, Tag2"
CREATOR_RECS_PATH = os.path.join(BASE_DIR, "databse", "creatorRecs")
oneDayAgo = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=1)



def collectArticles(db: ssdb.SubstackDB, handles: list[str],timeCutoff, amountOfArticles : int = DEFAULTARTICLECAP) -> list[dict]:

    # only keep posts from the last 7 days; getFullResponseFromSubStack skips
    # anything published before this cutoff
  

    massResponse = []
    for handle in handles:
        url = db.getUrl(handle)
        tags = db.getTags(handle)

        try:
            articles = substack.getFullResponseFromSubStack(url, timeCutoff)
        except substack.FeedNotFoundException:
            # url is permanently gone (404/410) — drop it so we stop retrying
            db.deleteCreator(handle)
            continue
        except substack.SubstackException:
            # transient (block/timeout/empty) — keep the creator, skip this run
            continue

        # remember which host this creator's links use, so StreamCollector can
        # trace saved articles (incl. custom domains) back to the creator's rating
        db.recordDomains(handle, {urlparse(a.get("source", "")).netloc for a in articles})

        for article in articles:
            article["tags"] = tags
            massResponse.append(article)
            if amountOfArticles != None and len(massResponse) >= amountOfArticles:
                return massResponse

    return massResponse


def getArticles(tag: str | None = None, timeCutoff=oneDayAgo, amount: int = DEFAULTARTICLECAP) -> list[dict]:
    # tag=None pulls every creator; a tag pulls only creators carrying it.
    # each article is stamped with its creator's tags inside collectArticles.
    db = ssdb.SubstackDB()
    try:
        if tag is None:
            handles = db.getAllHandles()
        else:
            handles = db.getHandlesByTag(tag)
            if not handles:
                raise ValueError(f"no creators found for tag '{tag}'")
        return collectArticles(db, handles, timeCutoff, amount)
    finally:
        db.close()


class StreamCollector:
    # reads combined/substacks parts back for collect.loadArticles, best-rated creator first

    def __init__(self, dbPath: str = ssdb.DEFAULT_DB_PATH):
        self.dbPath = dbPath

    def recentFiles(self, folder: str, x: int | None = None) -> list[str]:
        # the stream's part-NNNN.jsonl files, newest part first. x is unused now that
        # parts aren't dated; kept so the signature matches the other collectors
        paths = glob.glob(os.path.join(folder, "part-*.jsonl"))
        return sorted(paths, reverse=True)

    def loadRecent(self, folder: str, days: int | None = None) -> list[dict]:
        # newest-appended first; only the last `days` days by article date (undated kept)
        articles = jsontools.readStream(self.recentFiles(folder), days)

        db = ssdb.SubstackDB(self.dbPath)
        try:
            hostRatings = db.getHostRatings()
        finally:
            db.close()

        # lower rating = better; unmatched hosts go last. sorted() is stable, so equal
        # ratings keep newest-appended-first order and dedupBySource keeps the newest copy
        return sorted(articles, key=lambda a: hostRatings.get(urlparse(a.get("source", "")).netloc, math.inf))


def countHandles() -> int:
    db = ssdb.SubstackDB()
    try:
        return db.countHandles()
    finally:
        db.close()


def dbsetup() -> None:
    # refresh the creator list so ratings stay current and new creators come in.
    # creators who left the leaderboards are kept at ssdb.STALE_RATING (see
    # refreshCreators), never deleted. everything is scraped into memory first:
    # a request error (no wifi, API down) raises before the DB is touched.
    creators = []

    # hand-curated creators from creatorRecs, rating 0 = always read first
    if os.path.exists(CREATOR_RECS_PATH):
        with open(CREATOR_RECS_PATH) as f:
            for line in f:
                parsed = datasetup.parseLine(line)
                if parsed is not None:
                    name, tags = parsed
                    creators.append((name, tags, substack.setupURL(name), 0))
        print(f"loaded {len(creators)} creator(s) from creatorRecs")
    else:
        print(f"no creatorRecs file at {CREATOR_RECS_PATH}, skipping manual load")

    cats = scraper.list_all_categories()
    for categoryName, categoryId in cats.items():
        for handle, page in scraper.getUsersinCategory(categoryId):
            creators.append((handle, [categoryName], substack.setupURL(handle), page))
        print(f"progress: {len(creators)} entries after {categoryName}")

    db = ssdb.SubstackDB()
    try:
        before = db.countHandles()
        # a scrape that came back far smaller than the current list is more likely a
        # partial/blocked API response than a real change, so keep the old DB. compare
        # against current creators only: stale ones pile up over time, and counting
        # them would eventually make a normal scrape look too small. unique handles,
        # since one creator can appear in several categories.
        current = db.countCurrentHandles()
        scraped = len({handle for handle, _, _, _ in creators})
        if scraped < current * 0.5:
            raise RuntimeError(
                f"setup scraped only {scraped} creators vs {current} current creators in the DB; keeping the old DB"
            )
        db.refreshCreators(creators)
        print(
            f"refreshed creator DB: {before} -> {db.countHandles()} creators "
            f"({db.countCurrentHandles()} current, rest kept at rating {ssdb.STALE_RATING})"
        )
    finally:
        db.close()


def writeArticles(articles: list[dict]) -> int:
    # merge into combined/substacks/part-NNNN.jsonl (dedup by link, 2000 per part);
    # returns how many were new
    return jsontools.appendToStream(articles, COMBINED_FOLDER)


def cli() -> None:
    parser = argparse.ArgumentParser(
        prog="getTraining",
        description="Populate the Substack creator database and pull articles from it.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # adding creators/tags to the db is its own command, separate from fetching
    sub.add_parser(
        "setup",
        help="Scrape categories and add creators + tags to the database.",
    )

    articlesParser = sub.add_parser(
        "articles",
        help="Fetch articles from the db's creators and append them to combined/substacks.",
    )
    articlesParser.add_argument(
        "-t", "--tag",
        help="Only fetch creators with this tag (default: all creators).",
    )
    articlesParser.add_argument(
        "-d", "--days",
        type=int,
        default=1,
        help="Only keep posts from the last N days (default: 1).",
    )

    articlesParser.add_argument(
        "-n", "--amount",
        type=int,
        default=DEFAULTARTICLECAP,
        help="Maximum number of articles to fetch (default: 1000).",
    )
    sub.add_parser(
        "count",
        help="Print the number of creators (handles) in the database.",
    )

    sub.add_parser(
        "categories",
        help="List all Substack categories (the possible tags) with their ids.",
    )

    args = parser.parse_args()

    if args.command == "setup":
        dbsetup()
        print("Database populated.")
    elif args.command == "articles":
        cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=args.days)
        articles = getArticles(args.tag, cutoff, args.amount)
        added = writeArticles(articles)
        print(f"appended {added} of {len(articles)} article(s) to {COMBINED_FOLDER}")
        return articles
    elif args.command == "count":
        print(countHandles())
    elif args.command == "categories":
        for name, cid in sorted(scraper.list_all_categories().items()):
            print(f"{cid:5}  {name}")


if __name__ == "__main__":
    cli()












