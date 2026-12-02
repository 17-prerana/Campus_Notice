"""Safe, provider-independent calendar candidate extraction.

This module deliberately consumes the text and structured summary already
produced by the notice pipeline. It never invokes OCR or Gemini and never
turns an incomplete date into a calendar-ready date.
"""
from __future__ import annotations

import hashlib
import re
from datetime import date, datetime
from typing import Any

DATE_PATTERN = re.compile(
    r"\b(?:\d{1,2}(?:st|nd|rd|th)?\s+(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)(?:\s*,?\s*\d{2,4})?|"
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{1,2}(?:st|nd|rd|th)?(?:\s*,?\s*\d{2,4})?|"
    r"\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?)\b", re.IGNORECASE)
TIME_PATTERN = re.compile(r"\b(?:0?[1-9]|1[0-2])(?::[0-5]\d)?\s*(?:a\.m\.?|p\.m\.?)\b|\b(?:[01]?\d|2[0-3]):[0-5]\d\b", re.IGNORECASE)
EVENT_WORDS = {
    'exam', 'examination', 'assessment', 'assignment', 'submit', 'submission',
    'deadline', 'register', 'registration', 'festival', 'workshop', 'seminar',
    'meeting', 'orientation', 'activity', 'event', 'fee', 'payment', 'held',
}
RELEVANT_PHRASES = ('last date', 'due date', 'date of', 'will be held', 'scheduled')
DATE_ONLY_WARNING = 'The year is missing; confirm the year before syncing.'


def extract_calendar_events(summary: dict[str, Any] | None, extracted_text: str) -> list[dict[str, Any]]:
    """Return conservative event drafts from existing notice outputs."""
    if not isinstance(extracted_text, str) or not extracted_text.strip():
        return []
    notice_title = str((summary or {}).get('notice_title') or 'College notice')
    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()
    for page, content in _split_pages(extracted_text):
        for sentence in _sentences(content):
            lower = sentence.lower()
            matches = list(DATE_PATTERN.finditer(sentence))
            if not matches or (not any(word in lower for word in EVENT_WORDS) and not any(phrase in lower for phrase in RELEVANT_PHRASES)):
                continue
            for match in matches:
                raw_date = match.group(0)
                parsed, date_warning = _parse_date(raw_date)
                time_matches = list(TIME_PATTERN.finditer(sentence))
                start_time = _normalize_time(time_matches[0].group(0)) if time_matches else None
                end_time = _normalize_time(time_matches[1].group(0)) if len(time_matches) > 1 else None
                venue = _extract_venue(sentence)
                title = _title_from_sentence(sentence, raw_date)
                warnings = []
                if date_warning:
                    warnings.append(date_warning)
                if parsed is None:
                    warnings.append('The date is ambiguous or incomplete; review it before syncing.')
                if time_matches and start_time is None:
                    warnings.append('The stated time could not be normalized; review it before syncing.')
                all_day = not bool(time_matches)
                confidence = 'high' if parsed and any(word in lower for word in ('deadline', 'exam', 'submit', 'submission')) else 'medium'
                stable = hashlib.sha256(f'{notice_title}|{page}|{sentence}|{raw_date}'.encode('utf-8')).hexdigest()[:24]
                if stable in seen:
                    continue
                seen.add(stable)
                candidates.append({
                    'id': stable,
                    'title': title,
                    'event_date': parsed,
                    'raw_date': raw_date,
                    'start_time': start_time,
                    'end_time': end_time,
                    'all_day': all_day,
                    'description': sentence,
                    'venue': venue,
                    'source_notice_title': notice_title,
                    'source_page': page,
                    'confidence': confidence,
                    'warnings': warnings,
                    'status': 'pending',
                    'sync_status': 'not_synced',
                })
    return candidates


def _split_pages(text: str) -> list[tuple[int, str]]:
    matches = list(re.finditer(r"\[Page\s+(\d+)\]\s*", text, re.IGNORECASE))
    if not matches:
        return [(1, text)]
    return [(int(match.group(1)), text[match.end():(matches[i + 1].start() if i + 1 < len(matches) else len(text))]) for i, match in enumerate(matches)]


def _sentences(text: str) -> list[str]:
    return [re.sub(r'\s+', ' ', item).strip(' -•') for item in re.split(r'(?<=[.!?])\s+|\n+', text) if item.strip()]


def _parse_date(raw: str) -> tuple[str | None, str | None]:
    normalized = re.sub(r'(st|nd|rd|th)', '', raw, flags=re.IGNORECASE).replace(',', '').strip()
    if re.fullmatch(r'\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?', normalized):
        return None, 'The numeric date format is ambiguous; confirm whether it is day/month or month/day.'
    formats = ('%d %B %Y', '%d %b %Y', '%B %d %Y', '%b %d %Y', '%d/%m/%Y', '%d-%m-%Y', '%d/%m/%y', '%d-%m-%y')
    for fmt in formats:
        try:
            parsed = datetime.strptime(normalized, fmt).date()
            return parsed.isoformat(), None
        except ValueError:
            pass
    if re.search(r'\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)', normalized, re.IGNORECASE):
        return None, DATE_ONLY_WARNING
    return None, None


def _normalize_time(raw: str) -> str | None:
    value = raw.lower().replace('.', '').replace(' ', '')
    for fmt in ('%I:%M%p', '%I%p', '%H:%M'):
        try:
            return datetime.strptime(value, fmt).strftime('%H:%M')
        except ValueError:
            pass
    return None


def _title_from_sentence(sentence: str, raw_date: str) -> str:
    without_date = re.sub(re.escape(raw_date), '', sentence, flags=re.IGNORECASE)
    cleaned = re.sub(r'\s+', ' ', without_date).strip(' :-,')
    return cleaned[:120] or 'College notice event'


def _extract_venue(sentence: str) -> str | None:
    labelled = re.search(r'\b(?:venue|location)\s*[:\-]?\s*([^,.]+)', sentence, re.IGNORECASE)
    if labelled:
        return labelled.group(1).strip()
    matches = re.findall(r'\bat\s+(?!\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)?)([^,.]+)', sentence, re.IGNORECASE)
    return matches[-1].strip() if matches else None
