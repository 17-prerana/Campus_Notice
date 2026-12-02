
"""Secure Google Calendar OAuth and token storage."""

from datetime import datetime, timedelta, timezone
import hashlib
import logging
import re

from cryptography.fernet import Fernet
from google_auth_oauthlib.flow import Flow
from google.auth.transport.requests import Request
from google.oauth2 import id_token
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from supabase import create_client


SCOPES = [
    "openid",
    "email",
    "https://www.googleapis.com/auth/calendar.events",
]
DEFAULT_CALENDAR_TIME_ZONE = "Asia/Kolkata"


class GoogleOAuthError(RuntimeError):
    pass


class GoogleCalendarSyncError(GoogleOAuthError):
    pass


def _client_config(config):
    client_id = config.get("GOOGLE_CLIENT_ID")
    client_secret = config.get("GOOGLE_CLIENT_SECRET")

    if not client_id or not client_secret:
        raise GoogleOAuthError("Google OAuth credentials are missing.")

    redirect_uri = config.get("GOOGLE_REDIRECT_URI")
    if not redirect_uri:
        raise GoogleOAuthError("Google redirect URI is missing.")

    return {
        "web": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": [redirect_uri],
        }
    }


def create_oauth_flow(config, state=None):
    flow = Flow.from_client_config(
        _client_config(config),
        scopes=SCOPES,
        state=state,
    )
    flow.redirect_uri = config["GOOGLE_REDIRECT_URI"]
    return flow


def get_authorization_url(config):
    flow = create_oauth_flow(config)

    url, state = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt="consent",
    )

    return url, state


def exchange_authorization_code(config, state, authorization_response):
    flow = create_oauth_flow(config, state=state)
    flow.fetch_token(authorization_response=authorization_response)

    credentials = flow.credentials

    if not credentials.id_token:
        raise GoogleOAuthError("Google identity verification failed.")

    identity = id_token.verify_oauth2_token(
        credentials.id_token,
        Request(),
        config["GOOGLE_CLIENT_ID"],
    )

    if not identity.get("sub"):
        raise GoogleOAuthError("Google account identity is missing.")

    return credentials, identity


def _encrypt_token(config, token):
    key = config.get("GOOGLE_TOKEN_ENCRYPTION_KEY")

    if not key:
        raise GoogleOAuthError("Token encryption is not configured.")

    return Fernet(key.encode()).encrypt(token.encode()).decode()


def _decrypt_token(config, encrypted_token):
    key = config.get("GOOGLE_TOKEN_ENCRYPTION_KEY")
    if not key:
        raise GoogleOAuthError("Token encryption is not configured.")
    try:
        return Fernet(key.encode()).decrypt(encrypted_token.encode()).decode()
    except Exception as error:
        raise GoogleOAuthError("Stored Google credentials could not be read.") from error


def _supabase_admin(config):
    url = config.get("SUPABASE_URL")
    # Supabase's current dashboard calls this the service-role key; retain the
    # legacy name for existing deployments. This key remains server-only.
    secret = config.get("SUPABASE_SERVICE_ROLE_KEY") or config.get("SUPABASE_SECRET_KEY")

    if not url or not secret:
        raise GoogleOAuthError(
            "Server-side Supabase credentials are missing."
        )

    return create_client(url, secret)


def save_google_connection(config, user_id, credentials, identity):
    client = _supabase_admin(config)

    refresh_token = credentials.refresh_token

    if refresh_token:
        encrypted_token = _encrypt_token(config, refresh_token)
    else:
        existing = (
            client.table("google_calendar_tokens")
            .select("encrypted_refresh_token")
            .eq("user_id", user_id)
            .limit(1)
            .execute()
        )

        rows = existing.data or []

        if not rows:
            raise GoogleOAuthError(
                "Google did not return a refresh token. "
                "Reconnect with consent."
            )

        encrypted_token = rows[0]["encrypted_refresh_token"]

    now = datetime.now(timezone.utc).isoformat()

    client.table("google_calendar_tokens").upsert({
        "user_id": user_id,
        "google_account_id": identity["sub"],
        "encrypted_refresh_token": encrypted_token,
        "scopes": credentials.scopes or SCOPES,
        "updated_at": now,
    }).execute()

    client.table("calendar_connections").upsert({
        "user_id": user_id,
        "google_account_id": identity["sub"],
        "connection_status": "connected",
        "updated_at": now,
    }).execute()

    return {
        "google_account_id": identity["sub"],
        "email": identity.get("email"),
    }


def disconnect_google_account(config, user_id):
    client = _supabase_admin(config)

    client.table("google_calendar_tokens").delete().eq(
        "user_id", user_id
    ).execute()

    client.table("calendar_connections").upsert({
        "user_id": user_id,
        "google_account_id": None,
        "connection_status": "disconnected",
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }).execute()


def get_google_connection_status(config, user_id):
    """Read and validate one user's Google connection server-side.

    Connection metadata and encrypted refresh tokens are deliberately read
    with the service-role client. The caller's JWT is used only to establish
    ``user_id`` in the route; it is never used to access token storage.
    Invalid/revoked Google credentials are represented as disconnected rather
    than leaking provider or decryption details to the browser.
    """
    client = _supabase_admin(config)
    connection_response = (client.table("calendar_connections")
                           .select("connection_status")
                           .eq("user_id", user_id).limit(1).execute())
    connection_rows = connection_response.data or []
    if not connection_rows or connection_rows[0].get("connection_status") != "connected":
        return {"connected": False, "sync_available": False}

    token_response = (client.table("google_calendar_tokens")
                      .select("encrypted_refresh_token")
                      .eq("user_id", user_id).limit(1).execute())
    token_rows = token_response.data or []
    if not token_rows:
        return {"connected": False, "sync_available": False}

    try:
        # Decrypting and refreshing catches malformed, rotated, or revoked
        # credentials without ever returning the credential to the client.
        refresh_token = _decrypt_token(config, token_rows[0]["encrypted_refresh_token"])
        _google_credentials(config, refresh_token)
    except Exception as error:
        logging.info("Google Calendar connection unavailable: exception_type=%s", type(error).__name__)
        return {"connected": False, "sync_available": False}

    return {"connected": True, "sync_available": True}


def sync_approved_events(config, user_id, event_ids=None):
    """Create approved drafts in the user's Google primary calendar.

    The event id is deterministic, so a retry after a lost database response
    receives Google's existing event rather than creating a duplicate.
    """
    client = _supabase_admin(config)
    token_response = (client.table("google_calendar_tokens")
                      .select("encrypted_refresh_token")
                      .eq("user_id", user_id).limit(1).execute())
    token_rows = token_response.data or []
    if not token_rows:
        raise GoogleCalendarSyncError("Google Calendar is not connected.")

    query = (client.table("calendar_event_drafts").select("*")
             .eq("user_id", user_id).eq("approval_status", "approved"))
    drafts = query.execute().data or []
    if event_ids:
        selected = {str(item) for item in event_ids}
        drafts = [draft for draft in drafts if str(draft.get("id")) in selected or str(draft.get("source_event_key")) in selected]
    if not drafts:
        return {"events": [], "failed": []}

    credentials = _google_credentials(config, _decrypt_token(
        config, token_rows[0]["encrypted_refresh_token"]
    ))
    service = build("calendar", "v3", credentials=credentials, cache_discovery=False)
    synced, failed = [], []
    for draft in drafts:
        try:
            google_id = draft.get("google_event_id") or _stable_google_event_id(user_id, draft)
            body = _google_event_body(
                draft,
                google_id,
                config.get("CALENDAR_DEFAULT_TIME_ZONE", DEFAULT_CALENDAR_TIME_ZONE),
            )
            try:
                remote = service.events().insert(
                    calendarId="primary", body=body, sendUpdates="none"
                ).execute()
            except Exception as error:
                # A deterministic event id makes a retry safe after an insert
                # succeeded but the local update was interrupted.
                if _is_conflict(error):
                    remote = service.events().get(
                        calendarId="primary", eventId=google_id
                    ).execute()
                else:
                    raise
            client.table("calendar_event_drafts").update({
                "google_event_id": remote.get("id", google_id),
                "sync_status": "synced",
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }).eq("id", draft["id"]).eq("user_id", user_id).eq(
                "approval_status", "approved"
            ).execute()
            synced.append({"id": draft["id"], "google_event_id": remote.get("id", google_id)})
        except Exception as error:
            logging.warning("Google Calendar event sync failed: exception_type=%s", type(error).__name__)
            client.table("calendar_event_drafts").update({
                "sync_status": "sync_failed",
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }).eq("id", draft["id"]).eq("user_id", user_id).execute()
            failed.append({"id": draft["id"], "message": "Google Calendar could not save this event."})
    return {"events": synced, "failed": failed}


def _google_credentials(config, refresh_token):
    credentials = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=config.get("GOOGLE_CLIENT_ID"),
        client_secret=config.get("GOOGLE_CLIENT_SECRET"),
        scopes=["https://www.googleapis.com/auth/calendar.events"],
    )
    credentials.refresh(Request())
    return credentials


def _stable_google_event_id(user_id, draft):
    source = f"{user_id}:{draft.get('source_notice_id')}:{draft.get('source_event_key')}"
    return "cna" + hashlib.sha256(source.encode("utf-8")).hexdigest()[:52]


def _google_event_body(draft, google_id, default_time_zone=DEFAULT_CALENDAR_TIME_ZONE):
    title = str(draft.get("title") or "College notice event").strip()
    event_date = draft.get("event_date")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(event_date or "")):
        raise GoogleCalendarSyncError("Event date is invalid.")
    body = {
        "id": google_id,
        "summary": title[:500],
        "description": str(draft.get("description") or "")[:8000],
    }
    if draft.get("venue"):
        body["location"] = str(draft["venue"])[:500]
    if draft.get("all_day", True):
        body["start"] = {"date": event_date}
        body["end"] = {"date": _next_date(event_date)}
        return body
    start, end = _timed_values(draft, event_date, default_time_zone)
    body["start"], body["end"] = start, end
    return body


def _timed_values(draft, event_date, default_time_zone=DEFAULT_CALENDAR_TIME_ZONE):
    time_zone = str(draft.get("time_zone") or default_time_zone)
    start_time = draft.get("start_time")
    end_time = draft.get("end_time") or start_time
    if not re.fullmatch(r"\d{2}:\d{2}(:\d{2})?", str(start_time or "")) or not re.fullmatch(r"\d{2}:\d{2}(:\d{2})?", str(end_time or "")):
        raise GoogleCalendarSyncError("Event time is invalid.")
    return ({"dateTime": f"{event_date}T{str(start_time)[:8]}:00" if len(str(start_time)) == 5 else f"{event_date}T{start_time}", "timeZone": time_zone},
            {"dateTime": f"{event_date}T{str(end_time)[:8]}:00" if len(str(end_time)) == 5 else f"{event_date}T{end_time}", "timeZone": time_zone})


def _next_date(value):
    return (datetime.strptime(value, "%Y-%m-%d").date() + timedelta(days=1)).isoformat()


def _is_conflict(error):
    return getattr(error, "resp", None) is not None and getattr(error.resp, "status", None) == 409
