import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app import create_app
from services.calendar_auth import CalendarAuthenticationError, require_calendar_owner, verify_calendar_user
from services.supabase_client import SupabaseConfigurationError, get_supabase_settings


USER_ID = '11111111-1111-4111-8111-111111111111'


class FakeAuthClient:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.auth = self

    def get_user(self, _token):
        if self.error:
            raise self.error
        return self.response


class FakeQuery:
    def __init__(self, data=None):
        self.data = data or []
        self.rows = None
    def table(self, _name): return self
    def select(self, _columns): return self
    def eq(self, *_args): return self
    def limit(self, *_args): return self
    def order(self, *_args, **_kwargs): return self
    def upsert(self, rows, **_kwargs): self.rows = rows; return self
    def execute(self): return SimpleNamespace(data=self.data or self.rows or [])


class CalendarAuthTests(unittest.TestCase):
    def setUp(self):
        self.config = {'SUPABASE_URL': 'https://project.supabase.co', 'SUPABASE_ANON_KEY': 'publishable-key'}

    def test_supabase_configuration_requires_url_and_anon_key(self):
        settings = get_supabase_settings(self.config)
        self.assertEqual(settings.url, 'https://project.supabase.co')
        with self.assertRaises(SupabaseConfigurationError):
            get_supabase_settings({'SUPABASE_URL': '', 'SUPABASE_ANON_KEY': 'key'})
        with self.assertRaises(SupabaseConfigurationError):
            get_supabase_settings({'SUPABASE_URL': 'https://project.supabase.co', 'SUPABASE_ANON_KEY': ''})

    def test_supabase_publishable_key_is_accepted_for_auth(self):
        settings = get_supabase_settings({
            'SUPABASE_URL': 'https://project.supabase.co',
            'SUPABASE_PUBLISHABLE_KEY': 'publishable-key',
        })
        self.assertEqual(settings.anon_key, 'publishable-key')

    @patch('services.calendar_auth.create_supabase_auth_client')
    def test_valid_token_returns_user_context(self, create_client):
        create_client.return_value = FakeAuthClient(SimpleNamespace(user=SimpleNamespace(id=USER_ID)))
        self.assertEqual(verify_calendar_user('valid-token', self.config), {'user_id': USER_ID})

    @patch('services.calendar_auth.create_supabase_auth_client')
    def test_invalid_or_expired_token_is_rejected(self, create_client):
        for error in (RuntimeError('invalid'), RuntimeError('expired')):
            create_client.return_value = FakeAuthClient(error=error)
            with self.assertRaises(CalendarAuthenticationError):
                verify_calendar_user('bad-token', self.config)

    def test_missing_token_is_rejected(self):
        with self.assertRaises(CalendarAuthenticationError):
            verify_calendar_user('', self.config)

    @patch('services.calendar_auth.create_supabase_auth_client')
    def test_missing_server_configuration_fails_closed(self, create_client):
        create_client.side_effect = SupabaseConfigurationError('missing')
        with self.assertRaises(SupabaseConfigurationError):
            verify_calendar_user('token', {'SUPABASE_URL': '', 'SUPABASE_ANON_KEY': ''})

    def test_owner_guard_rejects_different_user(self):
        app = create_app()
        with app.test_request_context('/'):
            from flask import g
            g.calendar_user = {'user_id': USER_ID}
            require_calendar_owner(USER_ID)
            with self.assertRaises(CalendarAuthenticationError):
                require_calendar_owner('22222222-2222-4222-8222-222222222222')

    def test_protected_endpoint_requires_token(self):
        client = create_app().test_client()
        response = client.get('/api/v1/calendar/auth/status')
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.headers.get('WWW-Authenticate'), 'Bearer')

    @patch('services.calendar_auth.create_supabase_auth_client')
    def test_protected_endpoint_returns_authenticated_context(self, create_client):
        create_client.return_value = FakeAuthClient(SimpleNamespace(user=SimpleNamespace(id=USER_ID)))
        response = create_app().test_client().get('/api/v1/calendar/auth/status', headers={'Authorization': 'Bearer valid-token'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['user_id'], USER_ID)
        self.assertFalse(response.get_json()['calendar_sync_available'])

    @patch('services.calendar_auth.create_supabase_auth_client')
    def test_protected_endpoint_rejects_invalid_token(self, create_client):
        create_client.return_value = FakeAuthClient(error=RuntimeError('expired'))
        response = create_app().test_client().get('/api/v1/calendar/auth/status', headers={'Authorization': 'Bearer expired-token'})
        self.assertEqual(response.status_code, 401)

    @patch('routes.calendar.create_supabase_database_client')
    @patch('services.calendar_auth.create_supabase_auth_client')
    def test_calendar_drafts_derive_user_id_and_do_not_accept_frontend_owner(self, create_auth, create_database):
        create_auth.return_value = FakeAuthClient(SimpleNamespace(user=SimpleNamespace(id=USER_ID)))
        database = FakeQuery()
        create_database.return_value = database
        response = create_app().test_client().put('/api/v1/calendar/drafts', headers={'Authorization': 'Bearer valid-token'}, json={
            'events': [{'id': 'event-1', 'notice_filename': 'notice.pdf', 'title': 'Exam', 'user_id': '22222222-2222-4222-8222-222222222222', 'status': 'approved'}],
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(database.rows[0]['user_id'], USER_ID)
        self.assertNotEqual(database.rows[0]['user_id'], '22222222-2222-4222-8222-222222222222')

    @patch('routes.calendar.create_supabase_database_client')
    @patch('services.calendar_auth.create_supabase_auth_client')
    def test_calendar_draft_reads_use_the_verified_session(self, create_auth, create_database):
        create_auth.return_value = FakeAuthClient(SimpleNamespace(user=SimpleNamespace(id=USER_ID)))
        database = FakeQuery([{'source_event_key': 'only-user-a'}])
        create_database.return_value = database
        response = create_app().test_client().get('/api/v1/calendar/drafts', headers={'Authorization': 'Bearer valid-token'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['events'], [{'source_event_key': 'only-user-a'}])
        self.assertEqual(database.data, [{'source_event_key': 'only-user-a'}])

    def test_calendar_drafts_require_authentication(self):
        response = create_app().test_client().get('/api/v1/calendar/drafts')
        self.assertEqual(response.status_code, 401)

    @patch('routes.calendar.get_google_connection_status', return_value={'connected': True, 'sync_available': True})
    @patch('services.calendar_auth.create_supabase_auth_client')
    def test_google_status_is_scoped_to_verified_user(self, create_auth, get_status):
        create_auth.return_value = FakeAuthClient(SimpleNamespace(user=SimpleNamespace(id=USER_ID)))
        response = create_app().test_client().get(
            '/api/v1/calendar/google/status',
            headers={'Authorization': 'Bearer valid-token'},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()['connected'])
        get_status.assert_called_once()
        assert get_status.call_args.args[1] == USER_ID


if __name__ == '__main__':
    unittest.main()
