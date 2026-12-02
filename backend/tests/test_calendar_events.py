import unittest

from app import create_app
from services.calendar_events import extract_calendar_events


class CalendarEventExtractionTests(unittest.TestCase):
    def test_extracts_timed_event_with_page_and_venue(self):
        events = extract_calendar_events(
            {'notice_title': 'Science Seminar'},
            '[Page 2]\nThe science seminar will be held on 20 December 2026 at 10:30 AM at Main Auditorium.',
        )
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event['event_date'], '2026-12-20')
        self.assertEqual(event['start_time'], '10:30')
        self.assertFalse(event['all_day'])
        self.assertEqual(event['source_page'], 2)
        self.assertEqual(event['venue'], 'Main Auditorium')

    def test_missing_year_is_not_invented(self):
        events = extract_calendar_events({'notice_title': 'Deadline'}, 'Assignment submission deadline is 15 December.')
        self.assertEqual(events[0]['event_date'], None)
        self.assertIn('year is missing', events[0]['warnings'][0])

    def test_ambiguous_numeric_date_is_flagged(self):
        events = extract_calendar_events({'notice_title': 'Exam'}, 'The exam is on 04/05/26.')
        self.assertIsNone(events[0]['event_date'])
        self.assertIn('ambiguous', ' '.join(events[0]['warnings']).lower())

    def test_numeric_date_without_year_is_not_invented(self):
        events = extract_calendar_events({'notice_title': 'Exam'}, 'The exam is on 04/05.')
        self.assertIsNone(events[0]['event_date'])
        self.assertIn('ambiguous', ' '.join(events[0]['warnings']).lower())

    def test_irrelevant_historical_date_is_ignored(self):
        events = extract_calendar_events({'notice_title': 'Notice'}, 'The college was established on 15 August 1947. Students must attend the exam.')
        self.assertEqual(events, [])

    def test_duplicate_sentence_is_deduplicated(self):
        text = '[Page 1]\nRegister by 20 December 2026.\n[Page 1]\nRegister by 20 December 2026.'
        events = extract_calendar_events({'notice_title': 'Registration'}, text)
        self.assertEqual(len(events), 1)

    def test_extract_route_uses_existing_text_and_never_claims_sync(self):
        client = create_app().test_client()
        response = client.post('/api/v1/calendar/extract', json={
            'summary': {'notice_title': 'Exam'},
            'extracted_text': 'The exam is scheduled for 20 December 2026.',
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.get_json()['sync_available'])

    def test_calendar_status_fails_closed(self):
        client = create_app().test_client()
        payload = client.get('/api/v1/calendar/status').get_json()
        self.assertFalse(payload['connected'])
        self.assertFalse(payload['sync_available'])


if __name__ == '__main__':
    unittest.main()
