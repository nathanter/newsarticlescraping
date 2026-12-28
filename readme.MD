# newsArticleAPI

Setup of tools made to get good a bunch of substack articles and hackernews posts for model training using substack and hackernews respective RSS. Json is formatted for this project.

## Contents
1. [Control flow](#1-control-flow)
2. [collect API usage](#2-collect-api-usage)
3. [Article JSON format](#3-article-json-format)
4. [Running the tools](#4-running-the-tools)
5. [Importing as a package](#5-importing-as-a-package)

---

## 1. Control flow
Every scraper writes a dated JSON file to its own folder, and `collect.loadArticles()` reads them back.

```mermaid
flowchart TD
    subgraph setup["Substack setup"]
        direction LR
        s1["<b>dbsetup()</b><br/>gather creators from creatorRecs<br/>and every Substack category"]
        s2["<b>scraper.getUsersinCategory()</b><br/>top creators in one category"]
        s3["<b>SubstackDB.refreshCreators()</b><br/>re-rate creators from the new list,<br/>keep dropped ones at rating 5"]
        s1 --> s2 --> s3
    end

    subgraph articles["Substack articles"]
        direction LR
        a1["<b>getArticles()</b><br/>pick creators from the DB,<br/>best rated first"]
        a2["<b>substack.getFullResponseFromSubStack()</b><br/>fetch one creator's RSS<br/>into article dicts"]
        a3["<b>writeArticles()</b><br/>append to combined/substacks/part-NNNN.jsonl"]
        a1 --> a2 --> a3
    end

    subgraph hn["Hacker News"]
        direction LR
        h1["<b>hacknews.main()</b><br/>parse the HN RSS feed,<br/>append to combined/hnposts/part-NNNN.jsonl"]
    end

    subgraph news["News RSS"]
        direction LR
        n1["<b>getListofRssLinks()</b><br/>read feeds + tags from rsss.csv"]
        n2["<b>getFullResponseFromFeed()</b><br/>fetch one feed into article dicts,<br/>append to combined/newsposts/part-NNNN.jsonl"]
        n1 --> n2
    end

    subgraph collect["collect.py"]
        direction LR
        c1["<b>loadArticles()</b><br/>read each stream's newest files"]
        c2["<b>dedupBySource()</b><br/>drop repeated links"]
        c3["<b>balanceByTag()</b><br/>cap articles per tag"]
        c1 --> c2 --> c3
    end

    setup -->|substack.db| articles
    articles --> collect
    hn --> collect
    news --> collect
```

---

## 2. collect API usage

`newsarticleapi/collect.py` reads the scrapers' output folders back into Python.

### Example:
```python
import newsarticleapi.collect as nac

data = nac.loadArticles(x=2, ArticleLimitPerSource=300, balanceStreams=["substack"])
data["substack"]   # list of article dicts (see section 3)
data["news"]
data["hn"]
```

### `loadArticles(x=None, ArticleLimitPerSource=None, balanceStreams=None) -> dict[str, list[dict]]`

The main entry point. For each stream it reads the last `x` days of articles (by their `date`; undated articles always included) from `combined/<stream>/`, removes duplicate articles, optionally balances by tag, and cuts to the limit.

Each stream is read by its own `StreamCollector` (in its scraper module, listed in `STREAM_COLLECTORS`). Substack articles come back **best-rated creator first** (rating 0 first, articles from unknown creators last); hn and news keep newest-file-first order.

| Parameter | Type | Default | Meaning |
|---|---|---|---|
| `x` | `int \| None` | `None` | How many days back (by article date) to read **per stream**. `None` uses each stream's own default in `STREAM_FOLDERS` (hn: 5, news: 1, substack: 1). |
| `ArticleLimitPerSource` | `int \| None` | `None` | Maximum articles kept **per stream**. `None` means no limit, and no balancing either. |
| `balanceStreams` | `list[str] \| None` | `None` | Streams to balance by tag before the limit is applied, e.g. `["substack"]` or `["substack", "news"]`. Streams not listed are cut to the limit in file order. Has no effect unless `ArticleLimitPerSource` is set. |

**Returns** a dict keyed by stream name, `"hn"`, `"news"` and `"substack"`, each holding a list of article dicts.

### Constants
Edit to change behavior.

| Name | Value | Meaning |
|---|---|---|
| `STREAM_FOLDERS` | `{"hn": ("hnposts", 5), "news": ("newsposts", 1), "substack": ("substacks", 1)}` | Stream name → (folder under `combined/`, default `x` in days). |
| `TAGHEADROOM` | `20` | Extra quota per tag added during balancing. |

### Examples

```python
# everything from each stream's default number of days, no limit
data = nac.loadArticles()

# last 3 days of every stream, at most 500 per stream, substack and news balanced by tag
data = nac.loadArticles(x=3, ArticleLimitPerSource=500, balanceStreams=["substack", "news"])

# manual balancing with your own quota, after loading
data = nac.loadArticles(x=2)
techFree = nac.balanceByTag(data["substack"], excluded=["Technology"], TagQuota=25)
```

---

## 3. Article JSON format

Each tool writes a JSON file into a folder in the base directory. Every article in it has this shape:
```json
[
{
    title: "title",
    tags: ["tag1","tag2"]
    source: "link"
    author: "Author Name"
    date: "date"
    text: "LONG TEXT"
}
]
```

---

## 4. Running the tools

### 4.1 Environment setup
Set up a venv first:
```
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

### 4.2 All tools at once
```
./run                # rebuild the substack creator DB, then hn + news + substack articles
./run --skip-setup   # skip the creator DB rebuild
```

### 4.3 Substack
``` 
python -m newsarticleapi.substack.getTraining setup  
python -m newsarticleapi.substack.getTraining articles

```

### 4.4 Hacker News
```
python -m newsarticleapi.hn.hacknews --run
```

### 4.5 Other news RSS feeds
Note: add the news RSS feeds you want to `newsarticleapi/variousNewsRss/rsss.csv`, in the format `link,Tag`.
```
python -m newsarticleapi.variousNewsRss.main --run
# only keep posts from the last N days (default: 1)
python -m newsarticleapi.variousNewsRss.main --run --days 7
```

### 4.6 Where the output goes
Every scraper appends into `combined/<stream>/part-NNNN.jsonl` (`substacks`, `hnposts`, `newsposts`): one article per line, at most 2000 per file (`ENTRIESPERFILE` in `newsarticleapi/jsontools.py`). Articles whose link is already saved are skipped. The old dated `*.json` files in `substacks/`, `hnposts/`, `newsposts/` are no longer written.

---

## 5. Importing as a package
Best practice is probably to git clone and use an editable install:
```
pip install -e {path}
```
