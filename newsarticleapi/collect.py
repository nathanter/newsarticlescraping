import glob
import math
import os

from .hn import hacknews
from .substack import getTraining
from .variousNewsRss import main as newsMain


#main file that congregates all the streams

# each scraper appends into combined/<folder>/part-NNNN.jsonl at the project root.
# (folder, x) — x is how many days back (by article date) to read for that
# stream. per-stream because the streams fill at very different rates, so the
# number of days it takes to reach a useful amount of text differs by source.
PROJECT_ROOT = os.path.dirname(os.path.dirname(__file__))
STREAM_FOLDERS = {
    "hn": ("hnposts", 5),
    "news": ("newsposts", 3),
    "substack": ("substacks",3),
}

# each stream's own reader (StreamCollector in its scraper module). substack's
# returns articles best-rated creator first; the others keep newest-file-first order.
STREAM_COLLECTORS = {
    "hn": hacknews.StreamCollector(),
    "news": newsMain.StreamCollector(),
    "substack": getTraining.StreamCollector(),
}

# when balancing, each tag's quota is its even share of the limit plus this slack.
# sparse tags can't fill their share, so the slack lets popular tags take what's left.
TAGHEADROOM = 20


def recentFiles(folder: str, x: int) -> list[str]:
    # files are named "<YYYY-MM-DD>-<suffix>.json"; the date sorts auto
    # so sorting descending puts the newest first and the first x are the newest x.
    # glob returns paths in arbitrary order, so we sort explicitly.
    paths = glob.glob(os.path.join(folder, "*.json"))
    return sorted(paths, reverse=True)[:x]


def dedupBySource(articles: list[dict]) -> list[dict]:
    # the same post can land in several days' files (undated entries are kept on
    # every run, feeds overlap at day boundaries), so keep the first per source link.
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

# this is for multi tag sources. uneeded for sources like Hackernews
# looks through articles. Adds articles to new list based on if number of articles wiht dag is below TagQuota
def balanceByTag(articles: list[dict], excluded: list[str] | None = None, TagQuota: int = 3) -> list[dict]:
    excluded = set(excluded or [])
    kept = [a for a in articles if not excluded.intersection(a.get("tags", []))]

    # bucket by tag; a multi-tag article lands in each of its buckets
    keep = []
    bucketsCounts: dict[str,int ] = {}
    for article in kept:
        tags = article.get("tags", [])
        # >= so a tag stops at exactly TagQuota. untagged articles have no
        # bucket to overflow, so they're kept rather than always dropped
        overflowedtags = [tag for tag in tags if bucketsCounts.get(tag,0) >= TagQuota]
        if tags and len(overflowedtags) == len(tags):
            continue

        for tag in article.get("tags", []):
            bucketsCounts[tag] = bucketsCounts.get(tag, 0) + 1
        
        keep.append(article)
    


    return keep


# round-robin across each article's first tag, keeping order inside a tag (file
# order = best-rated creators first). cutting the result to a limit then trims
# evenly across tags instead of dropping whichever tags happen to come last.
def interleaveByTag(articles: list[dict]) -> list[dict]:
    buckets: dict[str, list[dict]] = {}
    for article in articles:
        tags = article.get("tags", [])
        buckets.setdefault(tags[0] if tags else "", []).append(article)

    interleaved = []
    queues = list(buckets.values())
    for i in range(max((len(q) for q in queues), default=0)):
        for q in queues:
            if i < len(q):
                interleaved.append(q[i])
    return interleaved


# balance and order articles so that cutting to limit afterwards trims every tag
# evenly. each tag gets its share of the limit plus headroom. doesn't cut itself.
def balanceForLimit(articles: list[dict], limit: int) -> list[dict]:
    numTags = len({t for a in articles for t in a.get("tags", [])})
    if not numTags:
        return articles
    quota = math.ceil(limit / numTags) + TAGHEADROOM
    return interleaveByTag(balanceByTag(articles, TagQuota=quota))


def loadArticles(x: int | None = None, ArticleLimitPerSource : int | None = None, balanceStreams: list[str] | None = None) -> dict[str, list[dict]]:
    # balanceStreams: stream names (e.g. ["substack"]) to balance by tag before
    # the limit is applied. streams not listed are just cut to the limit.
    # read the last x days (by article date) of each stream from combined/ and return the
    # articles keyed by stream, so the sources stay separable (never merged).
    streams = {}
    for stream, (folder, streamX) in STREAM_FOLDERS.items():
        articles = STREAM_COLLECTORS[stream].loadRecent(
            os.path.join(PROJECT_ROOT, "combined", folder), x if x is not None else streamX
        )
        streams[stream] = dedupBySource(articles)
        if ArticleLimitPerSource is None:
            continue

        if balanceStreams and stream in balanceStreams:
            streams[stream] = balanceForLimit(streams[stream], ArticleLimitPerSource)

        streams[stream] = streams[stream][:ArticleLimitPerSource]
    return streams


