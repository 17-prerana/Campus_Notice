"""Provider-independent helpers for notice metadata."""
from __future__ import annotations

import re
from datetime import date, datetime

DATE_PATTERN = re.compile(r"\b(?:\d{1,2}(?:st|nd|rd|th)?\s+(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)(?:\s*,?\s*\d{2,4})?|(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{1,2}(?:st|nd|rd|th)?(?:\s*,?\s*\d{2,4})?|\d{1,2}[/-]\d{1,2}[/-]\d{2,4})\b", re.IGNORECASE)

def split_pages(text: str) -> list[tuple[int, str]]:
    matches = list(re.finditer(r"\[Page\s+(\d+)\]\s*", text, re.IGNORECASE))
    if not matches:
        return [(1, text)] if text.strip() else []
    pages = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        content = text[match.end():end].strip()
        if content:
            pages.append((int(match.group(1)), content))
    return pages

def extract_deadlines(text: str) -> list[dict[str, object]]:
    results = []
    seen = set()
    action_words = ("deadline", "last date", "submit", "submission", "register", "registration", "apply", "due", "before", "pay", "event", "exam", "meeting", "seminar", "workshop", "held")
    for page, content in split_pages(text):
        for sentence in re.split(r"(?<=[.!?])\s+|\n+", content):
            sentence = re.sub(r"\s+", " ", sentence).strip(" -•")
            if not sentence or not any(word in sentence.lower() for word in action_words):
                continue
            for match in DATE_PATTERN.finditer(sentence):
                value = match.group(0)
                key = (value.lower(), sentence.lower(), page)
                if key in seen:
                    continue
                seen.add(key)
                title = "Deadline" if any(word in sentence.lower() for word in action_words[:10]) else "Event date"
                results.append({"title": title, "date": value, "description": sentence, "source_page": page, "status": deadline_status(value)})
    return results

def deadline_status(value: str, today: date | None = None) -> str:
    today = today or date.today()
    normalized = re.sub(r"(st|nd|rd|th)", "", value, flags=re.IGNORECASE).replace(',', '')
    for fmt in ("%d %B %Y", "%d %b %Y", "%B %d %Y", "%b %d %Y", "%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%d-%m-%y"):
        try:
            parsed = datetime.strptime(normalized, fmt).date()
            return 'passed' if parsed < today else 'upcoming'
        except ValueError:
            continue
    return 'unknown'
