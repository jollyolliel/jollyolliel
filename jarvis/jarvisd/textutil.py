"""Turn a model reply into something fit for a speaker, and pull out links."""
from __future__ import annotations

import re

URL_RE = re.compile(r"https?://[^\s)>\]\"']+")


def extract_links(text: str) -> list[str]:
    seen: list[str] = []
    for u in URL_RE.findall(text):
        u = u.rstrip(".,;:")
        if u not in seen:
            seen.append(u)
    return seen


def clean_for_speech(text: str, limit: int = 700) -> str:
    t = re.sub(r"```.*?```", " (code omitted) ", text, flags=re.S)
    t = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r"\1", t)      # [label](url) -> label
    t = URL_RE.sub("a link", t)
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"^\s{0,3}#{1,6}\s*", "", t, flags=re.M)
    t = re.sub(r"^\s*[-*•]\s+", "", t, flags=re.M)
    t = re.sub(r"\*{1,3}([^*\n]+)\*{1,3}", r"\1", t)
    t = re.sub(r"(?<!\w)_{1,3}([^_\n]+)_{1,3}(?!\w)", r"\1", t)
    t = re.sub(r"\s*\n+\s*", ". ", t)
    t = re.sub(r"\.\s*\.", ".", t)
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > limit:
        cut = t[:limit]
        end = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
        t = (cut[: end + 1] if end > limit * 0.5 else cut.rstrip()) + " That's the short version."
    return t
