import datetime
import glob
import json
import os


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


def cli() -> None:
    for name, paths in combineAll().items():
        print(f"{name}: wrote {len(paths)} file(s)")


if __name__ == "__main__":
    cli()
