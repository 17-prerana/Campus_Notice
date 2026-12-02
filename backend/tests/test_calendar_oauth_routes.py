from unittest.mock import MagicMock, patch

from itsdangerous import SignatureExpired, URLSafeTimedSerializer

from app import create_app


USER_ID = '11111111-1111-4111-8111-111111111111'


def _app():
    app = create_app()
    app.config.update(
        SECRET_KEY='test-flask-secret',
        FRONTEND_URL='https://frontend.example.com',
        GOOGLE_CLIENT_ID='test-client-id',
        GOOGLE_CLIENT_SECRET='test-client-secret',
        GOOGLE_REDIRECT_URI='https://api.example.com/api/v1/calendar/google/callback',
    )
    return app


def _state(app):
    return URLSafeTimedSerializer(
        app.config['SECRET_KEY'], salt='google-calendar-oauth'
    ).dumps({'user_id': USER_ID})


@patch('routes.calendar.save_google_connection')
@patch('routes.calendar.exchange_authorization_code')
def test_google_callback_saves_connection_and_redirects(
    exchange, save_connection
):
    app = _app()
    exchange.return_value = (
        MagicMock(),
        {'sub': 'google-user', 'email': 'student@example.com'},
    )

    response = app.test_client().get(
        '/api/v1/calendar/google/callback',
        query_string={'state': _state(app), 'code': 'authorization-code'},
    )

    assert response.status_code == 302
    assert response.location == 'https://frontend.example.com/?google_calendar=connected'
    exchange.assert_called_once()
    save_connection.assert_called_once_with(
        app.config, USER_ID, exchange.return_value[0], exchange.return_value[1]
    )


@patch('routes.calendar.exchange_authorization_code')
def test_google_callback_user_denial_does_not_exchange_code(exchange):
    app = _app()

    response = app.test_client().get(
        '/api/v1/calendar/google/callback',
        query_string={'state': _state(app), 'error': 'access_denied'},
    )

    assert response.status_code == 302
    assert response.location == 'https://frontend.example.com/?google_calendar=denied'
    exchange.assert_not_called()


def test_google_callback_rejects_invalid_state():
    response = _app().test_client().get(
        '/api/v1/calendar/google/callback',
        query_string={'state': 'invalid-state', 'code': 'authorization-code'},
    )

    assert response.status_code == 302
    assert response.location == 'https://frontend.example.com/?google_calendar=error'


@patch('routes.calendar._oauth_state_serializer')
def test_google_callback_rejects_expired_state(serializer):
    serializer.return_value.loads.side_effect = SignatureExpired('expired')

    response = _app().test_client().get(
        '/api/v1/calendar/google/callback',
        query_string={'state': 'expired-state', 'code': 'authorization-code'},
    )

    assert response.status_code == 302
    assert response.location == 'https://frontend.example.com/?google_calendar=error'


@patch('routes.calendar.save_google_connection')
@patch('routes.calendar.exchange_authorization_code')
def test_google_callback_reports_connection_persistence_failure(
    exchange, save_connection
):
    app = _app()
    exchange.return_value = (MagicMock(), {'sub': 'google-user'})
    save_connection.side_effect = RuntimeError('database unavailable')

    response = app.test_client().get(
        '/api/v1/calendar/google/callback',
        query_string={'state': _state(app), 'code': 'authorization-code'},
    )

    assert response.status_code == 302
    assert response.location == 'https://frontend.example.com/?google_calendar=error'
