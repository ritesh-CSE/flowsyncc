"""Lightweight, offline feedback analysis: a sentiment score in [-1, 1] and topic tags.
Good enough to rank counters and time slots by complaints without any external service."""
import re

POS = {"good", "great", "fast", "quick", "helpful", "polite", "smooth", "easy", "excellent",
       "clean", "friendly", "organised", "organized", "efficient", "nice", "thanks", "thank",
       "best", "satisfied", "happy", "short", "convenient"}
NEG = {"slow", "long", "rude", "crowded", "dirty", "confusing", "late", "delay", "delayed",
       "waited", "waiting", "bad", "worst", "poor", "chaos", "chaotic", "unhelpful", "messy",
       "hours", "angry", "frustrating", "broken", "skipped", "unfair", "noisy", "hot"}
NEGATORS = {"not", "no", "never", "hardly", "didn't", "wasn't", "isn't"}
TOPICS = {
    "wait time": {"wait", "waited", "waiting", "slow", "long", "delay", "delayed", "hours", "queue"},
    "staff behaviour": {"rude", "polite", "staff", "helpful", "unhelpful", "friendly"},
    "facilities": {"dirty", "clean", "seats", "seating", "hot", "fan", "water", "toilet", "noisy"},
    "process clarity": {"confusing", "documents", "form", "clear", "information", "signboard"},
    "fairness": {"skipped", "unfair", "jump", "priority", "cut"},
}


def analyse(text: str, rating: int | None = None) -> dict:
    words = re.findall(r"[a-z']+", (text or "").lower())
    score, hits = 0, 0
    for i, w in enumerate(words):
        s = 1 if w in POS else -1 if w in NEG else 0
        if s and i > 0 and words[i - 1] in NEGATORS:
            s = -s
        if s:
            score += s
            hits += 1
    lex = score / hits if hits else 0.0
    if rating is not None:
        star = (rating - 3) / 2
        lex = 0.5 * lex + 0.5 * star if hits else star
    topics = [t for t, keys in TOPICS.items() if keys.intersection(words)]
    return {"sentiment": round(max(-1.0, min(1.0, lex)), 2), "topics": topics}
