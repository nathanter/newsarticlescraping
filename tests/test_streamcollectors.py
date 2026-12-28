import datetime
import json
import os

import newsarticleapi.collect as collect
from newsarticleapi.hn import hacknews
from newsarticleapi.jsontools import appendToStream, partPaths
from newsarticleapi.substack import getTraining, substack
from newsarticleapi.substack.databse import ssdb
from newsarticleapi.variousNewsRss import main as newsMain


def daysAgo(n: float) -> str:
    return (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=n)).isoformat()


def article(source: str, text: str = "body", date: str = "") -> dict:
    return {"title": "t", "tags": ["Tech"], "source": source, "author": "a", "date": date, "text": text}


def makeDb(path) -> str:
    # good (0) and okay (2) on substack.com, custom (1) on its own domain
    db = ssdb.SubstackDB(str(path))
    db.refreshCreators([
        ("good", ["Tech"], "https://good.substack.com/feed", 0),
        ("custom", ["Tech"], "https://custom.substack.com/feed", 1),
        ("okay", ["Tech"], "https://okay.substack.com/feed", 2),
    ])
    db.recordDomains("custom", {"www.custom.com"})
    db.close()
    return str(path)


def collectors(tmp_path):
    return (hacknews.StreamCollector(), newsMain.StreamCollector(),
            getTraining.StreamCollector(makeDb(tmp_path / "s.db")))


def test_recentFilesListsPartsNewestFirst(tmp_path):
    out = str(tmp_path / "out")
    appendToStream([article(f"u{i}") for i in range(5)], out, entriesPerFile=2)
    (tmp_path / "out" / "2026-01-01-old.json").write_text("[]")   # old daily files are ignored
    for collector in collectors(tmp_path):
        assert [os.path.basename(p) for p in collector.recentFiles(out)] == [
            "part-0003.jsonl", "part-0002.jsonl", "part-0001.jsonl"]


def test_loadRecentNewestAppendedFirst(tmp_path):
    out = str(tmp_path / "out")
    appendToStream([article(f"u{i}") for i in range(5)], out, entriesPerFile=2)
    for collector in (hacknews.StreamCollector(), newsMain.StreamCollector()):
        assert [a["source"] for a in collector.loadRecent(out)] == ["u4", "u3", "u2", "u1", "u0"]


def test_loadRecentFiltersByDays(tmp_path):
    out = str(tmp_path / "out")
    appendToStream([
        article("old", date=daysAgo(10)),
        article("recent", date=daysAgo(0.5)),
        article("undated"),                                   # no date -> always kept
        article("naive", date="2999-01-01T00:00:00"),         # naive -> treated as UTC
    ], out)
    for collector in (hacknews.StreamCollector(), newsMain.StreamCollector()):
        assert [a["source"] for a in collector.loadRecent(out, 1)] == ["naive", "undated", "recent"]
        assert len(collector.loadRecent(out)) == 4            # days=None -> everything


def test_substackSortsByRating(tmp_path):
    out = str(tmp_path / "out")
    appendToStream([
        article("https://okay.substack.com/p/1"),
        article("https://unknown.example.com/p/1"),
        article("https://www.custom.com/p/1"),
        article("https://good.substack.com/p/old"),
        article("https://good.substack.com/p/new"),
    ], out)
    got = getTraining.StreamCollector(makeDb(tmp_path / "s.db")).loadRecent(out)
    assert [a["source"] for a in got] == [
        "https://good.substack.com/p/new",   # rating 0, appended later -> first (stable tie)
        "https://good.substack.com/p/old",   # rating 0
        "https://www.custom.com/p/1",        # rating 1 via the domains table
        "https://okay.substack.com/p/1",     # rating 2
        "https://unknown.example.com/p/1",   # no creator -> last
    ]


def test_collectArticlesRecordsDomains(tmp_path, monkeypatch):
    dbPath = makeDb(tmp_path / "s.db")
    fetched = {"https://okay.substack.com/feed": [article("https://news.okay.org/p/1")]}
    monkeypatch.setattr(substack, "getFullResponseFromSubStack", lambda url, cutoff: fetched[url])
    db = ssdb.SubstackDB(dbPath)
    try:
        got = getTraining.collectArticles(db, ["okay"], None)
        assert db.getHostRatings()["news.okay.org"] == 2
    finally:
        db.close()
    assert got[0]["tags"] == ["Tech"]


def test_scraperSavesAppendOnly(tmp_path, monkeypatch):
    # each scraper's save step merges into its combined folder and writes no dated file
    for module, save in ((hacknews, hacknews.saveArticles),
                         (newsMain, newsMain.saveArticles),
                         (getTraining, getTraining.writeArticles)):
        out = tmp_path / module.__name__
        monkeypatch.setattr(module, "COMBINED_FOLDER", str(out))
        assert save([article("a"), article("b")]) == 2
        assert save([article("b"), article("c")]) == 1
        assert os.listdir(out) == ["part-0001.jsonl"]
        assert [json.loads(l)["source"] for l in open(out / "part-0001.jsonl")] == ["a", "b", "c"]


def test_loadArticlesReadsCombined(tmp_path, monkeypatch):
    monkeypatch.setattr(collect, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setitem(collect.STREAM_COLLECTORS, "substack",
                        getTraining.StreamCollector(makeDb(tmp_path / "s.db")))
    appendToStream([
        article("https://okay.substack.com/p/1", date=daysAgo(0.5)),
        article("https://good.substack.com/p/1", date=daysAgo(0.5)),
        article("https://good.substack.com/p/stale", date=daysAgo(30)),
    ], str(tmp_path / "combined" / "substacks"))
    appendToStream([article("hn1", date=daysAgo(2))], str(tmp_path / "combined" / "hnposts"))
    data = collect.loadArticles()   # defaults: hn 5 days, news 1, substack 1
    assert [a["source"] for a in data["substack"]] == [
        "https://good.substack.com/p/1",   # best rating first; 30-day-old post dropped
        "https://okay.substack.com/p/1",
    ]
    assert [a["source"] for a in data["hn"]] == ["hn1"]
    assert data["news"] == []
    assert partPaths(str(tmp_path / "combined" / "newsposts")) == []
