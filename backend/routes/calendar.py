
"""Calendar routes for event extraction, authenticated drafts, and Google OAuth."""

import logging
from urllib.parse import urlencode

from flask import (
    Blueprint,
    current_app,
    g,
    jsonify,
    request,
    redirect,
)
from itsdangerous import URLSafeTimedSerializer, BadSignature

from services.calendar_auth import bearer_token, require_calendar_auth
from services.calendar_events import extract_calendar_events
from services.supabase_client import create_supabase_database_client
from services.google_calendar_oauth import (
    create_oauth_flow,
    exchange_authorization_code,
    save_google_connection,
    disconnect_google_account,
    sync_approved_events,
    GoogleCalendarSyncError,
)


calendar_bp = Blueprint('calendar', __name__)


# ---------------------------------------------------------
# Calendar event extraction
# ---------------------------------------------------------

@calendar_bp.post('/api/v1/calendar/extract')
def extract_events():
    """Extract review drafts from existing summary and extracted text."""

    payload = request.get_json(silent=True) or {}
    extracted_text = payload.get('extracted_text')

    if not isinstance(extracted_text, str) or not extracted_text.strip():
        return jsonify({
            'success': False,
            'message': 'Existing extracted notice text is required.',
            'status': 'error'
        }), 400

    if len(extracted_text) > 2_000_000:
        return jsonify({
            'success': False,
            'message': 'Notice text is too large for calendar extraction.',
            'status': 'error'
        }), 413

    summary = payload.get('summary') if isinstance(
        payload.get('summary'), dict
    ) else {}

    return jsonify({
        'success': True,
        'events': extract_calendar_events(summary, extracted_text),
        'sync_available': False
    }), 200


# ---------------------------------------------------------
# Calendar status
# ---------------------------------------------------------

@calendar_bp.get('/api/v1/calendar/status')
def calendar_status():
    return jsonify({
        'success': True,
        'connected': False,
        'sync_available': False,
        'message': 'Use the authenticated Google Calendar status endpoint.'
    }), 200


@calendar_bp.get('/api/v1/calendar/auth/status')
@require_calendar_auth
def calendar_auth_status():
    """Protected authentication smoke-test endpoint."""

    return jsonify({
        'success': True,
        'authenticated': True,
        'user_id': g.calendar_user['user_id'],
        'calendar_sync_available': False,
    }), 200


# ---------------------------------------------------------
# Calendar draft persistence
# ---------------------------------------------------------

@calendar_bp.get('/api/v1/calendar/drafts')
@require_calendar_auth
def list_calendar_drafts():
    client = create_supabase_database_client(
        current_app.config,
        bearer_token()
    )

    response = (
        client.table('calendar_event_drafts')
        .select('*')
        .order('updated_at', desc=True)
        .execute()
    )

    return jsonify({
        'success': True,
        'events': response.data or []
    }), 200


@calendar_bp.put('/api/v1/calendar/drafts')
@require_calendar_auth
def upsert_calendar_drafts():
    payload = request.get_json(silent=True) or {}
    events = payload.get('events')

    if not isinstance(events, list) or len(events) > 500:
        return jsonify({
            'success': False,
            'message': 'A valid calendar event list is required.',
            'status': 'error'
        }), 400

    rows = [
        _draft_row(event)
        for event in events
        if isinstance(event, dict)
    ]

    client = create_supabase_database_client(
        current_app.config,
        bearer_token()
    )

    response = (
        client.table('calendar_event_drafts')
        .upsert(
            rows,
            on_conflict='user_id,source_notice_id,source_event_key'
        )
        .execute()
        if rows else None
    )

    return jsonify({
        'success': True,
        'events': response.data if response else []
    }), 200


def _draft_row(event):
    """Map UI data to the migration schema; ownership comes from verified JWT."""

    return {
        'user_id': g.calendar_user['user_id'],
        'source_notice_id': str(
            event.get('source_notice_id')
            or event.get('notice_filename')
            or event.get('source_notice_title')
            or 'unknown-notice'
        )[:500],
        'source_event_key': str(event.get('id') or '')[:200],
        'title': str(event.get('title') or 'College notice event')[:500],
        'event_date': event.get('event_date') or None,
        'start_time': event.get('start_time') or None,
        'end_time': event.get('end_time') or None,
        'time_zone': event.get('time_zone') or None,
        'all_day': bool(event.get('all_day', True)),
        'description': str(event.get('description') or '')[:5000],
        'venue': str(event.get('venue') or '')[:500],
        'source_page': event.get('source_page'),
        'confidence': str(event.get('confidence') or '')[:50],
        'warnings': (
            event.get('warnings')
            if isinstance(event.get('warnings'), list)
            else []
        ),
        'approval_status': (
            event.get('status')
            if event.get('status') in {'pending', 'approved', 'rejected'}
            else 'pending'
        ),
        'sync_status': (
            event.get('sync_status')
            if event.get('sync_status') in {
                'not_synced', 'synced', 'sync_failed'
            }
            else 'not_synced'
        ),
    }


# ---------------------------------------------------------
# Google Calendar OAuth
# ---------------------------------------------------------

def _oauth_state_serializer():
    secret_key = current_app.config.get('SECRET_KEY')

    if not secret_key:
        raise RuntimeError('Flask SECRET_KEY is not configured.')

    return URLSafeTimedSerializer(
        secret_key,
        salt='google-calendar-oauth'
    )


@calendar_bp.get('/api/v1/calendar/google/connect')
@require_calendar_auth
def google_connect():
    """Create signed OAuth state tied to the authenticated user."""

    try:
        serializer = _oauth_state_serializer()

        state = serializer.dumps({
            'user_id': g.calendar_user['user_id']
        })

        flow = create_oauth_flow(
            current_app.config,
            state=state
        )

        authorization_url, _ = flow.authorization_url(
            access_type='offline',
            include_granted_scopes='true',
            prompt='consent'
        )

        return jsonify({
            'success': True,
            'authorization_url': authorization_url
        }), 200

    except Exception:
        logging.exception('Google Calendar OAuth initialization failed')

        return jsonify({
            'success': False,
            'message': 'Could not start Google Calendar authorization.'
        }), 500


@calendar_bp.get('/api/v1/calendar/google/status')
@require_calendar_auth
def google_connection_status():
    """Return Google Calendar connection status for the signed-in user."""

    try:
        client = create_supabase_database_client(
            current_app.config,
            bearer_token()
        )

        response = (
            client.table('calendar_connections')
            .select('connection_status')
            .eq('user_id', g.calendar_user['user_id'])
            .limit(1)
            .execute()
        )

        rows = response.data or []
        connected = (
            bool(rows)
            and rows[0].get('connection_status') == 'connected'
        )

        return jsonify({
            'success': True,
            'connected': connected,
            'sync_available': connected
        }), 200

    except Exception:
        logging.exception('Google Calendar status lookup failed')

        return jsonify({
            'success': False,
            'message': 'Could not retrieve Google Calendar status.'
        }), 500


@calendar_bp.get('/api/v1/calendar/google/callback')
def google_callback():
    """Validate OAuth state, save connection, and redirect to frontend."""

    frontend_url = (
        current_app.config.get('FRONTEND_URL')
        or 'http://localhost:5173'
    ).rstrip('/')

    def finish(status):
        query = urlencode({'google_calendar': status})
        return redirect(f'{frontend_url}/?{query}')

    state = request.args.get('state', '')

    try:
        serializer = _oauth_state_serializer()

        state_data = serializer.loads(
            state,
            max_age=600
        )

        user_id = state_data.get('user_id')

        if not user_id:
            return finish('error')

        if request.args.get('error'):
            return finish('denied')

        if not request.args.get('code'):
            return finish('error')

        credentials, identity = exchange_authorization_code(
            current_app.config,
            state,
            request.url
        )

        save_google_connection(
            current_app.config,
            user_id,
            credentials,
            identity
        )

        return finish('connected')

    except BadSignature:
        return finish('error')

    except Exception:
        logging.exception('Google Calendar OAuth callback failed')
        return finish('error')


@calendar_bp.post('/api/v1/calendar/google/disconnect')
@require_calendar_auth
def google_disconnect():
    """Remove the authenticated user's Google Calendar connection."""

    try:
        disconnect_google_account(
            current_app.config,
            g.calendar_user['user_id']
        )

        return jsonify({
            'success': True,
            'connected': False
        }), 200

    except Exception:
        logging.exception('Google Calendar disconnect failed')

        return jsonify({
            'success': False,
            'message': 'Could not disconnect Google Calendar.'
        }), 500


@calendar_bp.post('/api/v1/calendar/google/sync')
@require_calendar_auth
def google_sync():
    """Sync only approved drafts belonging to the authenticated user."""
    payload = request.get_json(silent=True) or {}
    event_ids = payload.get('event_ids')
    if event_ids is not None and (
        not isinstance(event_ids, list) or len(event_ids) > 500
        or not all(isinstance(item, str) for item in event_ids)
    ):
        return jsonify({'success': False, 'message': 'Invalid event selection.'}), 400
    try:
        result = sync_approved_events(
            current_app.config,
            g.calendar_user['user_id'],
            event_ids=event_ids,
        )
        return jsonify({'success': True, **result}), 200
    except GoogleCalendarSyncError as error:
        return jsonify({'success': False, 'message': str(error)}), 400
    except Exception:
        logging.exception('Google Calendar event sync failed')
        return jsonify({
            'success': False,
            'message': 'Google Calendar synchronization is temporarily unavailable.'
        }), 502
