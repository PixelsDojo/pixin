"""Sharing a published article: an X THREAD (4 to 6 tweets, the link only in the last tweet, @pixels_online ending tweet 1) and a FACEBOOK post (longer and friendly, 3 to 5
hashtags, the link at the end). Both are written only from the article's own content, with the same code rules and the strict fact-checker (another provider) as every post,
and go into the next list and, once approved, into "Ready to post". Facebook is posted by hand for now."""
import re

from . import writer

FACTS_MAX = 3300


def facts_for(art, url):
    """What the posts may use: the edited article (title, summary, TL;DR, sections and their text); for an article made before that was kept, the owner's own text."""
    ed = art.get("edited") or {}
    base = ed.get("base")
    if base:
        lines = [base.get("title", ""), base.get("summary", "")]
        for b in base.get("blocks") or []:
            if b["type"] == "tldr":
                lines.append("In short: " + b["text"])
            elif b["type"] in ("h2", "h3"):
                lines.append("Section: " + b["text"])
            elif b["type"] in ("p",):
                lines.append(b["text"])
            elif b["type"] in ("ul", "ol"):
                lines += ["- " + i for i in b.get("items") or []]
        body = "\n".join(l for l in lines if l)
    else:
        body = art["source"]
    return ("New Pixels Dojo wiki article: %s\n%s\nThe article address (the one link): %s" % ((art.get("result") or {}).get("title", ""), body[:FACTS_MAX], url))[:FACTS_MAX + 300]


def thread_instruction(url):
    return ("Write an X THREAD of 4 to 6 tweets announcing this new wiki article for mid to advanced players. Tweet 1 is the hook: what the article helps them do, and that it is new on the "
            "Dojo wiki. The middle tweets give the most useful points from FACTS (one clear point per tweet). The LAST tweet invites them to read it and holds the one link: %s . Do NOT write "
            "@handles (code adds @pixels_online). Only things in FACTS; every number exactly as in FACTS. Do not write any YouTube or other video link: the owner uploads her videos to X herself, the only link is the article. Separate tweets with a line containing ---." % url)


def facebook_instruction(url):
    return ("Write a FACEBOOK post announcing this new wiki article: friendly and warm, 400 to 1,200 characters in short paragraphs. Say what players will learn, with the most useful concrete "
            "points from FACTS. 3 to 5 hashtags near the end. The article address is %s ; it goes LAST (code puts it on the final line). Only things in FACTS; every number exactly as in FACTS. Do not write any YouTube or other video link: the only link is the article." % url)


def audience_for(art):
    """Her own article is always shared: a beginner article gets beginner wording, any other level has no audience rule at all."""
    return "beginner" if (art.get("level") or "").lower() == "beginner" else "any"


def make_thread(art, url, log, basic_terms=None):
    return writer.make("article_thread", thread_instruction(url), facts_for(art, url), needs_tag=True, log=log, audience=audience_for(art), tweets=(4, 6))


def make_facebook(art, url, log, basic_terms=None):
    return writer.make("article_fb", facebook_instruction(url), facts_for(art, url), needs_tag=False, platform="Facebook", log=log, audience=audience_for(art), link=url)
