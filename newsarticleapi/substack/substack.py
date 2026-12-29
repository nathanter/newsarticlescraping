
import feedparser
from bs4 import BeautifulSoup
import datetime
import socket
from time import sleep


# feedparser exposes no timeout option, so it inherits this process-wide default.
# Without it a feed that accepts the connection but never returns a response
# blocks the whole run forever, with no exception for the retry loop below to catch.
socket.setdefaulttimeout(15)


HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.77 Safari/537.36"
}   

class SubstackException(Exception):
    pass


# raised only when the feed URL itself is gone (HTTP 404/410), so callers can
# tell a permanently-dead publication apart from a transient block/timeout
class FeedNotFoundException(SubstackException):
    pass


def setupURL(contentCreatorName: str) -> str:
    return(f"https://{contentCreatorName}.substack.com/feed")


# urllib only wraps connect-phase errors in URLError (which feedparser turns into
# 
def parseFeed(feedUrl: str):
    try:
        return feedparser.parse(feedUrl, agent=HEADERS["User-Agent"])
    except OSError as e:
        return feedparser.util.FeedParserDict(bozo=True, bozo_exception=e, entries=[])


# Takes in a list of one stubstack url. Gets the feed response. 
def getFullResponseFromSubStack(feedUrl: str, date=None) -> list[dict]:
    jsonResponse = []
    rss = parseFeed(feedUrl)

    # Retry transient failures a few times before giving up.
    # retries on timeouts /overloading the rss or redirest that just itermittently fail.
    # small tradeoff on performance but should be is schedueled runs daily.
    attempts = 0
    while (rss.get("status") == 429 or rss.bozo) and rss.get("status") not in (404, 410) and attempts < 3:
        sleep(2)
        rss = parseFeed(feedUrl)
        attempts += 1

    # 404/410 means the publication no longer exists at this URL. check this
    # before bozo, since a 404 also trips bozo (the body isn't valid feed XML).
    statusCode = rss.get("status")
    if statusCode in (404, 410):
        raise FeedNotFoundException(f"Feed '{feedUrl}' does not exist (HTTP {rss.status})")

    # feedparser sets bozo when the feed couldn't be cleanly fetched/parsed
    # (misspelled URL, DNS failure, 403 block, non-XML response, ...).
    if rss.bozo:
        print("bozo failure: " + feedUrl + ":" + str(rss.get("status")))
        raise SubstackException(f"Could not parse feed '{feedUrl}': {rss.bozo_exception}")
        

    entries = rss.entries
    if len(entries) == 0:
        print("emp failure: " + feedUrl + ":" + str(rss.get("status")))
        raise SubstackException(f"Feed '{feedUrl}' returned no entries")

    author = entries[0].get("author","")

    # a naive cutoff is assumed to be UTC so it can be compared to feed dates
    if date is not None and date.tzinfo is None:
        date = date.replace(tzinfo=datetime.timezone.utc)

    for article in entries:
        # feedparser gives published_parsed as a UTC struct_time, or None when undated
        publishedStruct = article.get("published_parsed")

        
        # breaks apart the 9 element array returned by feedparser
        # converts it to UTC
        publishedDate = (
            datetime.datetime(*publishedStruct[:6], tzinfo=datetime.timezone.utc)
            if publishedStruct else None
        )

        # if date is defined just skip loop if publihed date is < date
        if date is not None and publishedDate is not None and publishedDate < date:
            continue

        jsonEntry = {}
        jsonEntry["title"] = article.get("title", "")
        # each post's own author (a publication can have several writers); fall back
        # to the newest post's author only when this post has none
        jsonEntry["author"] = article.get("author") or author
        jsonEntry["source"] = article.link
        # ISO-8601 when present, else "" (the original default for undated posts)
        jsonEntry["date"] = publishedDate.isoformat() if publishedDate else ""
        rawHTML = article.get("content",[{}])[0].get("value")
    
        if rawHTML == None: # is paywalled just leave
            continue

        finalText = BeautifulSoup(rawHTML, "html.parser").get_text(separator="\n").strip()
        jsonEntry["text"] = finalText
        jsonResponse.append(jsonEntry)  

    # return the collected articles; callers serialize at the API boundary
    return jsonResponse

        

        


        
    


    


