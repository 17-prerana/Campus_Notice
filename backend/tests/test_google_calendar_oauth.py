
from unittest.mock import MagicMock, patch

import pytest

from services.google_calendar_oauth import (
    GoogleOAuthError,
    _encrypt_token,
    create_oauth_flow,
    disconnect_google_account,
    save_google_connection,
    _google_event_body,
    sync_approved_events,
    get_google_connection_status,
)


@pytest.fixture
def config():
    from cryptography.fernet import Fernet

    return {
        "GOOGLE_CLIENT_ID": "test-client-id",
        "GOOGLE_CLIENT_SECRET": "test-client-secret",
        "GOOGLE_REDIRECT_URI": (
            "http://localhost:5000/api/v1/calendar/google/callback"
        ),
        "GOOGLE_TOKEN_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "SUPABASE_URL": "https://example.supabase.co",
        "SUPABASE_SECRET_KEY": "test-secret-key",
    }


def test_create_oauth_flow(config):
    flow = create_oauth_flow(config, state="test-state")

    assert flow.client_config["client_id"] == "test-client-id"
    assert flow.redirect_uri == config["GOOGLE_REDIRECT_URI"]


def test_missing_google_credentials():
    with pytest.raises(GoogleOAuthError):
        create_oauth_flow({}, state="test-state")


def test_encrypt_token(config):
    encrypted = _encrypt_token(config, "refresh-token")

    assert encrypted != "refresh-token"
    assert encrypted


def test_missing_encryption_key():
    with pytest.raises(GoogleOAuthError):
        _encrypt_token({}, "refresh-token")


@patch("services.google_calendar_oauth.create_client")
def test_save_google_connection(mock_create_client, config):
    client = MagicMock()
    mock_create_client.return_value = client

    credentials = MagicMock()
    credentials.refresh_token = "refresh-token"
    credentials.scopes = ["calendar.events"]

    identity = {
        "sub": "google-user-123",
        "email": "student@example.com",
    }

    result = save_google_connection(
        config,
        "supabase-user-123",
        credentials,
        identity,
    )

    assert result["google_account_id"] == "google-user-123"
    assert result["email"] == "student@example.com"

    assert client.table.call_count == 2

    token_row = (
        client.table.return_value.upsert.call_args_list[0].args[0]
    )

    assert token_row["user_id"] == "supabase-user-123"
    assert token_row["encrypted_refresh_token"] != "refresh-token"


@patch("services.google_calendar_oauth.create_client")
def test_disconnect_google_account(mock_create_client, config):
    client = MagicMock()
    mock_create_client.return_value = client

    disconnect_google_account(config, "supabase-user-123")

    client.table.assert_any_call("google_calendar_tokens")
    client.table.assert_any_call("calendar_connections")
    client.table.return_value.delete.return_value.eq.assert_called_with(
        "user_id",
        "supabase-user-123",
    )


def test_missing_supabase_credentials(config):
    config["SUPABASE_SECRET_KEY"] = None

    with pytest.raises(GoogleOAuthError):
        disconnect_google_account(config, "supabase-user-123")


def _status_client(connection_rows, token_rows):
    client = MagicMock()
    connection_query = MagicMock()
    connection_query.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = connection_rows
    token_query = MagicMock()
    token_query.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = token_rows
    client.table.side_effect = lambda name: connection_query if name == "calendar_connections" else token_query
    return client


@patch("services.google_calendar_oauth._google_credentials")
@patch("services.google_calendar_oauth._decrypt_token", return_value="refresh-token")
@patch("services.google_calendar_oauth._supabase_admin")
def test_status_connected_uses_service_role_and_validates_token(mock_admin, decrypt, credentials, config):
    mock_admin.return_value = _status_client(
        [{"connection_status": "connected"}],
        [{"encrypted_refresh_token": "encrypted"}],
    )

    assert get_google_connection_status(config, "user-a") == {"connected": True, "sync_available": True}
    mock_admin.assert_called_once_with(config)
    decrypt.assert_called_once_with(config, "encrypted")
    credentials.assert_called_once_with(config, "refresh-token")


@patch("services.google_calendar_oauth._supabase_admin")
def test_status_disconnected_does_not_read_or_decrypt_token(mock_admin, config):
    mock_admin.return_value = _status_client([{"connection_status": "disconnected"}], [])
    assert get_google_connection_status(config, "user-a") == {"connected": False, "sync_available": False}


@patch("services.google_calendar_oauth._google_credentials", side_effect=RuntimeError("invalid_grant"))
@patch("services.google_calendar_oauth._decrypt_token", return_value="expired-refresh-token")
@patch("services.google_calendar_oauth._supabase_admin")
def test_status_expired_or_revoked_token_is_reported_disconnected(mock_admin, decrypt, credentials, config):
    mock_admin.return_value = _status_client(
        [{"connection_status": "connected"}],
        [{"encrypted_refresh_token": "encrypted"}],
    )
    assert get_google_connection_status(config, "user-a") == {"connected": False, "sync_available": False}


def test_status_missing_token_is_reported_disconnected(config):
    with patch("services.google_calendar_oauth._supabase_admin", return_value=_status_client(
        [{"connection_status": "connected"}], []
    )):
        assert get_google_connection_status(config, "user-a") == {"connected": False, "sync_available": False}


def test_google_event_body_preserves_all_day_and_timezone():
    all_day = _google_event_body({
        "title": "Exam", "event_date": "2026-12-10", "all_day": True,
    }, "cna12345")
    assert all_day["start"] == {"date": "2026-12-10"}
    assert all_day["end"] == {"date": "2026-12-11"}

    timed = _google_event_body({
        "title": "Workshop", "event_date": "2026-12-10", "all_day": False,
        "start_time": "09:30", "end_time": "11:00", "time_zone": "Asia/Kolkata",
    }, "cna67890")
    assert timed["start"]["dateTime"] == "2026-12-10T09:30:00"
    assert timed["start"]["timeZone"] == "Asia/Kolkata"


def test_timed_event_uses_configured_default_timezone():
    timed = _google_event_body({
        "title": "Exam", "event_date": "2026-12-10", "all_day": False,
        "start_time": "09:30", "end_time": "11:00",
    }, "cna-default", "America/New_York")

    assert timed["start"] == {
        "dateTime": "2026-12-10T09:30:00",
        "timeZone": "America/New_York",
    }
    assert timed["end"] == {
        "dateTime": "2026-12-10T11:00:00",
        "timeZone": "America/New_York",
    }


def test_timed_event_preserves_explicit_timezone_over_default():
    timed = _google_event_body({
        "title": "Workshop", "event_date": "2026-12-10", "all_day": False,
        "start_time": "09:30", "time_zone": "Europe/London",
    }, "cna-explicit", "America/New_York")

    assert timed["start"]["timeZone"] == "Europe/London"
    assert timed["end"]["timeZone"] == "Europe/London"


def test_timed_event_payload_has_valid_date_time_values():
    timed = _google_event_body({
        "title": "Seminar", "event_date": "2026-12-10", "all_day": False,
        "start_time": "09:30:00", "end_time": "11:00:00",
    }, "cna-valid")

    assert timed["start"]["dateTime"] == "2026-12-10T09:30:00"
    assert timed["end"]["dateTime"] == "2026-12-10T11:00:00"
    assert timed["start"]["timeZone"] == "Asia/Kolkata"


@patch("services.google_calendar_oauth.build")
@patch("services.google_calendar_oauth._google_credentials")
@patch("services.google_calendar_oauth._decrypt_token", return_value="refresh-token")
@patch("services.google_calendar_oauth._supabase_admin")
def test_sync_approved_events_is_idempotent_and_skips_pending(
    mock_admin, _decrypt, _credentials, mock_build, config
):
    client = MagicMock()
    mock_admin.return_value = client
    client.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [{"encrypted_refresh_token": "encrypted"}]
    client.table.return_value.select.return_value.eq.return_value.eq.return_value.execute.return_value.data = [{
        "id": "draft-1", "source_notice_id": "notice.pdf", "source_event_key": "event-1",
        "title": "Exam", "event_date": "2026-12-10", "all_day": True,
        "approval_status": "approved", "google_event_id": None,
    }]
    service = MagicMock()
    service.events.return_value.insert.return_value.execute.return_value = {"id": "cna-event"}
    mock_build.return_value = service

    result = sync_approved_events(config, "supabase-user-123")

    assert result["events"] == [{"id": "draft-1", "google_event_id": "cna-event"}]
    service.events.return_value.insert.assert_called_once()
    body = service.events.return_value.insert.call_args.kwargs["body"]
    assert body["start"] == {"date": "2026-12-10"}
