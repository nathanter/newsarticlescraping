import datetime
import glob
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse


# the streams' saved data: combined/<stream>/part-NNNN.jsonl, one article per line,
# at most ENTRIESPERFILE per part. scrapers append here through appendToStream.
# this module imports nothing from the package, so the scrapers can import it
# without a cycle (collect imports the scrapers).
ENTRIESPERFILE = 2000
PROJECT_ROOT = os.path.dirname(os.path.dirname(__file__))
COMBINED_ROOT = os.path.join(PROJECT_ROOT, "combined")
STREAM_NAMES = ["hnposts", "newsposts", "substacks"]


def dedupBySource(articles: list[dict]) -> list[dict]:
    # copy of collect.dedupBySource: keep the first article per source link;
    # articles with no link can't be compared, so they're all kept
    seen = set()
    unique = []
    for article in articles:
        key = article.get("source", "")
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        unique.append(article)
    return unique


def partPaths(folder: str) -> list[str]:
    # part-0001.jsonl, part-0002.jsonl, ... zero-padded, so name order = write order
    return sorted(glob.glob(os.path.join(folder, "part-*.jsonl")))


def countLines(paths: list[str]) -> int:
    total = 0
    for path in paths:
        with open(path) as f:
            total += sum(1 for _ in f)
    return total


def appendToStream(entries: list[dict], outFolder: str, entriesPerFile: int = ENTRIESPERFILE) -> int:
    # merge new articles into the stream's existing parts: skip links already saved
    # (the first saved copy is kept), fill the last part up to entriesPerFile, then
    # start the next part. returns how many articles were appended.
    os.makedirs(outFolder, exist_ok=True)
    parts = partPaths(outFolder)

    seen = set()
    for path in parts:
        with open(path) as f:
            for line in f:
                source = json.loads(line).get("source", "")
                if source:
                    seen.add(source)

    new = []
    for entry in entries:
        source = entry.get("source", "")
        if source:
            if source in seen:
                continue
            seen.add(source)
        new.append(entry)

    if parts:
        partNumber = int(os.path.basename(parts[-1])[len("part-"):-len(".jsonl")])
        count = countLines([parts[-1]])
    else:
        partNumber, count = 1, 0

    written = 0
    while written < len(new):
        if count >= entriesPerFile:
            partNumber, count = partNumber + 1, 0
        batch = new[written:written + entriesPerFile - count]
        with open(os.path.join(outFolder, f"part-{partNumber:04d}.jsonl"), "a") as f:
            for entry in batch:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        count += len(batch)
        written += len(batch)
    return written


def readStream(paths: list[str], days: int | None = None) -> list[dict]:
    # read parts given newest first; inside a part the last line is the newest,
    # so each part is reversed -> the whole result is newest-appended first.
    # days keeps only the last N days by article date; undated (or unparseable)
    # articles are always kept, and naive dates are taken as UTC, like the scrapers.
    cutoff = None
    if days is not None:
        cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)

    articles = []
    for path in paths:
        with open(path) as f:
            lines = [json.loads(line) for line in f]
        for article in reversed(lines):
            if cutoff is not None and article.get("date"):
                try:
                    published = datetime.datetime.fromisoformat(article["date"])
                except ValueError:
                    published = None
                if published is not None:
                    if published.tzinfo is None:
                        published = published.replace(tzinfo=datetime.timezone.utc)
                    if published <= cutoff:
                        continue
            articles.append(article)
    return articles


def combineFolder(folder: str, outFolder: str, entriesPerFile: int = ENTRIESPERFILE) -> list[str]:
    # one-off rebuild of a stream's parts from the old dated *.json files.
    # newest file first, so dedupBySource keeps the newest copy of a repeated link
    entries = []
    for path in sorted(glob.glob(os.path.join(folder, "*.json")), reverse=True):
        with open(path) as f:
            entries.extend(json.load(f))
    entries = dedupBySource(entries)

    # the scrapers now append to the parts directly and the dated files are frozen,
    # so a rebuild that would shrink the parts would wipe newer articles: refuse
    existing = countLines(partPaths(outFolder))
    if len(entries) < existing:
        raise RuntimeError(
            f"rebuild of {outFolder} would write {len(entries)} entries but it holds {existing}; refusing"
        )

    # clear only our own old part files, so the rebuild leaves no stale parts
    os.makedirs(outFolder, exist_ok=True)
    for old in partPaths(outFolder):
        os.remove(old)

    written = []
    for start in range(0, len(entries), entriesPerFile):
        path = os.path.join(outFolder, f"part-{len(written) + 1:04d}.jsonl")
        with open(path, "w") as f:
            for entry in entries[start:start + entriesPerFile]:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        written.append(path)
    return written


def combineAll(entriesPerFile: int = ENTRIESPERFILE) -> dict[str, list[str]]:
    # one combined/<folder> per stream, e.g. substacks -> combined/substacks
    return {
        name: combineFolder(os.path.join(PROJECT_ROOT, name), os.path.join(COMBINED_ROOT, name), entriesPerFile)
        for name in STREAM_NAMES
    }


# ---------------------------------------------------------------------------------
# ONE-TIME MIGRATION (2026-12-28). Not part of any scrape and not called by ./run.
# Before this date every substack setup wiped the creator DB, so creators who fell off
# the leaderboards lost their rating and their saved articles sorted last on export.
# setup now keeps such creators at ssdb.STALE_RATING; this puts back the ones that were
# already lost, using the links saved in combined/substacks/. Safe to re-run: it only
# adds creators and host mappings that are missing and never changes existing ones.
# Back up newsarticleapi/substack/databse/substack.db before running it.
#   python -c "from newsarticleapi.jsontools import restoreOldHandles; restoreOldHandles()"
# ---------------------------------------------------------------------------------

SUBSTACK_SUFFIX = ".substack.com"


def bareHost(host: str) -> str:
    return host[4:] if host.startswith("www.") else host


def findSubstackHandle(host: str, userAgent: str) -> str | None:
    # one-time helper for restoreOldHandles. a custom-domain substack embeds its own
    # "subdomain" in its homepage; a candidate only counts if <handle>.substack.com
    # redirects back to this host, so a recommended publication's handle can't match.
    import requests
    headers = {"User-Agent": userAgent}
    try:
        page = requests.get(f"https://{host}/", headers=headers, timeout=20).text
    except requests.RequestException:
        return None
    candidates = dict.fromkeys(re.findall(r'\\?"subdomain\\?":\\?"([a-z0-9-]+)', page))
    for handle in list(candidates)[:5]:
        try:
            r = requests.get(f"https://{handle}{SUBSTACK_SUFFIX}/", headers=headers, timeout=20, allow_redirects=False)
        except requests.RequestException:
            continue
        if bareHost(urlparse(r.headers.get("Location", "")).netloc) == bareHost(host):
            return handle
    return None


def restoreOldHandles(folder: str = os.path.join(COMBINED_ROOT, "substacks"), dbPath: str | None = None) -> dict[str, int]:
    # one-time migration, see the block comment above. imported here rather than at the
    # top: the scrapers import this module, so a top-level package import would be a cycle
    from .substack import scraper
    from .substack.databse import ssdb
    from .substack.substack import setupURL

    # every host in the saved articles, with the tags its articles were saved with
    # (each article carries its creator's full tag list from when it was scraped)
    tagsByHost: dict[str, set[str]] = {}
    for article in readStream(partPaths(folder)):
        host = urlparse(article.get("source", "")).netloc
        if host:
            tagsByHost.setdefault(host, set()).update(article.get("tags", []))

    db = ssdb.SubstackDB(dbPath or ssdb.DEFAULT_DB_PATH)
    try:
        rated = db.getHostRatings()
        unrated = [h for h in tagsByHost if h not in rated]
        counts = dict.fromkeys(["restored", "customRestored", "customMapped", "customUnresolved"], 0)

        # <handle>.substack.com links name the handle directly
        for host in unrated:
            if host.endswith(SUBSTACK_SUFFIX):
                handle = host[:-len(SUBSTACK_SUFFIX)]
                counts["restored"] += db.restoreCreator(handle, sorted(tagsByHost[host]), setupURL(handle))

        # custom domains need a lookup to find the handle (a few parallel requests)
        custom = [h for h in unrated if not h.endswith(SUBSTACK_SUFFIX)]
        with ThreadPoolExecutor(6) as pool:
            handles = list(pool.map(lambda h: findSubstackHandle(h, scraper.HEADERS["User-Agent"]), custom))
        for host, handle in zip(custom, handles):
            if handle is None:
                counts["customUnresolved"] += 1   # stays unrated, sorts last on export
                continue
            if db.restoreCreator(handle, sorted(tagsByHost[host]), setupURL(handle)):
                counts["customRestored"] += 1     # creator was lost: back at STALE_RATING
            else:
                counts["customMapped"] += 1       # creator still here: gets its current rating
            db.mapDomain(host, handle)
    finally:
        db.close()

    print(f"restoreOldHandles: {counts}")
    return counts


def cli() -> None:
    for name, paths in combineAll().items():
        print(f"{name}: wrote {len(paths)} file(s)")


if __name__ == "__main__":
    cli()
