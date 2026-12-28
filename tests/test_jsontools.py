import json
import os

import pytest

from newsarticleapi.jsontools import appendToStream, combineFolder, partPaths

KEYS = {"title", "tags", "source", "author", "date", "text"}


def article(source: str, text: str = "body") -> dict:
    return {"title": "t", "tags": ["Tech"], "source": source, "author": "a", "date": "", "text": text}


def writeDay(folder, name: str, articles: list[dict]) -> None:
    with open(os.path.join(folder, name), "w") as f:
        json.dump(articles, f, ensure_ascii=False)


def readLines(paths: list[str]) -> list[dict]:
    rows = []
    for path in paths:
        with open(path) as f:
            rows.extend(json.loads(line) for line in f)
    return rows


def lineCounts(paths: list[str]) -> list[int]:
    return [sum(1 for _ in open(p)) for p in paths]


def test_splitsAtLimit(tmp_path):
    src, out = tmp_path / "in", tmp_path / "out"
    src.mkdir()
    writeDay(src, "2026-01-01-a.json", [article(f"u{i}") for i in range(4500)])
    paths = combineFolder(str(src), str(out))
    assert lineCounts(paths) == [2000, 2000, 500]
    assert [os.path.basename(p) for p in paths] == ["part-0001.jsonl", "part-0002.jsonl", "part-0003.jsonl"]


def test_exactlyLimitIsOneFile(tmp_path):
    src, out = tmp_path / "in", tmp_path / "out"
    src.mkdir()
    writeDay(src, "2026-01-01-a.json", [article(f"u{i}") for i in range(2000)])
    paths = combineFolder(str(src), str(out))
    assert lineCounts(paths) == [2000]


def test_dedupKeepsNewest(tmp_path):
    src, out = tmp_path / "in", tmp_path / "out"
    src.mkdir()
    writeDay(src, "2026-01-01-a.json", [article("same", "old"), article("only-old")])
    writeDay(src, "2026-01-02-a.json", [article("same", "new")])
    rows = readLines(combineFolder(str(src), str(out)))
    assert len(rows) == 2
    assert [r["text"] for r in rows if r["source"] == "same"] == ["new"]


def test_emptySourceKept(tmp_path):
    src, out = tmp_path / "in", tmp_path / "out"
    src.mkdir()
    writeDay(src, "2026-01-01-a.json", [article(""), article(""), article("")])
    assert len(readLines(combineFolder(str(src), str(out)))) == 3


def test_validJsonlAndUnicode(tmp_path):
    src, out = tmp_path / "in", tmp_path / "out"
    src.mkdir()
    writeDay(src, "2026-01-01-a.json", [article("u1", "café — 日本語"), article("u2")])
    paths = combineFolder(str(src), str(out))
    rows = readLines(paths)
    assert all(set(r) == KEYS for r in rows)
    assert rows[0]["text"] == "café — 日本語"
    assert "café" in open(paths[0]).read()   # stored as real characters, not \u escapes


def test_rebuildRefusesToShrink(tmp_path):
    # the daily files are frozen now, so a rebuild with fewer entries than the
    # parts already hold would wipe appended articles: it must raise and touch nothing
    src, out = tmp_path / "in", tmp_path / "out"
    src.mkdir()
    writeDay(src, "2026-01-01-a.json", [article(f"u{i}") for i in range(4500)])
    combineFolder(str(src), str(out))
    writeDay(src, "2026-01-01-a.json", [article(f"u{i}") for i in range(10)])
    with pytest.raises(RuntimeError):
        combineFolder(str(src), str(out))
    assert lineCounts(partPaths(str(out))) == [2000, 2000, 500]


def test_rebuildReplacesPartsWhenGrowing(tmp_path):
    src, out = tmp_path / "in", tmp_path / "out"
    src.mkdir()
    writeDay(src, "2026-01-01-a.json", [article(f"u{i}") for i in range(10)])
    combineFolder(str(src), str(out))
    writeDay(src, "2026-01-02-a.json", [article(f"v{i}") for i in range(5)])
    paths = combineFolder(str(src), str(out))
    assert sorted(os.listdir(out)) == ["part-0001.jsonl"]
    assert lineCounts(paths) == [15]


def test_appendEmptyFolderStartsFirstPart(tmp_path):
    out = tmp_path / "out"   # doesn't exist yet
    assert appendToStream([article("a"), article("b")], str(out)) == 2
    assert [os.path.basename(p) for p in partPaths(str(out))] == ["part-0001.jsonl"]


def test_appendFillsLastPartThenStartsNew(tmp_path):
    out = str(tmp_path / "out")
    appendToStream([article(f"old{i}") for i in range(1990)], out)
    assert appendToStream([article(f"new{i}") for i in range(25)], out) == 25
    paths = partPaths(out)
    assert lineCounts(paths) == [2000, 15]
    rows = readLines(paths)
    assert rows[1989]["source"] == "old1989" and rows[1990]["source"] == "new0"   # order kept


def test_appendSpansManyParts(tmp_path):
    out = str(tmp_path / "out")
    appendToStream([article(f"u{i}") for i in range(7)], out, entriesPerFile=3)
    assert lineCounts(partPaths(out)) == [3, 3, 1]


def test_appendSkipsSavedAndBatchDuplicates(tmp_path):
    out = str(tmp_path / "out")
    appendToStream([article("a", "first")], out)
    added = appendToStream([article("a", "second"), article("b"), article("b"), article("c")], out)
    assert added == 2
    rows = readLines(partPaths(out))
    assert [r["source"] for r in rows] == ["a", "b", "c"]
    assert rows[0]["text"] == "first"   # an already-saved article is never replaced


def test_appendKeepsEmptySourceAndUnicode(tmp_path):
    out = str(tmp_path / "out")
    appendToStream([article("")], out)
    assert appendToStream([article(""), article("u", "café — 日本語")], out) == 2
    rows = readLines(partPaths(out))
    assert len(rows) == 3 and rows[2]["text"] == "café — 日本語"
    assert "café" in open(partPaths(out)[0]).read()


def test_appendNothingNewWritesNothing(tmp_path):
    out = str(tmp_path / "out")
    appendToStream([article("a")], out)
    before = open(partPaths(out)[0]).read()
    assert appendToStream([article("a")], out) == 0
    assert open(partPaths(out)[0]).read() == before


def test_emptyFolderAndNonJsonIgnored(tmp_path):
    src, out = tmp_path / "in", tmp_path / "out"
    src.mkdir()
    (src / ".gitkeep").write_text("")
    (out).mkdir()
    (out / ".gitkeep").write_text("")
    assert combineFolder(str(src), str(out)) == []
    assert os.listdir(out) == [".gitkeep"]   # only part files are ever removed


def test_customEntriesPerFile(tmp_path):
    src, out = tmp_path / "in", tmp_path / "out"
    src.mkdir()
    writeDay(src, "2026-01-01-a.json", [article(f"u{i}") for i in range(7)])
    assert lineCounts(combineFolder(str(src), str(out), entriesPerFile=3)) == [3, 3, 1]
