"""Calendar-only authentication helpers backed by Supabase Auth."""
from __future__ import annotations

import logging
from functools import wraps
from uuid import UUID

from flask import current_app, g, jsonify, request

from services.supabase_client import SupabaseConfigurationError, create_supabase_auth_client

logger = logging.getLogger(__name__)


class CalendarAuthenticationError(RuntimeError):
    """Raised when a Supabase access token cannot authenticate a user."""


def bearer_token() -> str | None:
    header = request.headers.get('Authorization', '')
    scheme, separator, token = header.partition(' ')
    if scheme.lower() != 'bearer' or not separator or not token.strip():
        return None
    return token.strip()


def verify_calendar_user(token: str, config=None) -> dict[str, str]:
    """Verify a Supabase JWT through Supabase's supported Auth API.

    Supabase Auth validates the JWT signature, expiry, and claims before
    returning the user. The backend derives ownership only from that result.
    """
    if not token:
        raise CalendarAuthenticationError('A bearer token is required.')
    client = create_supabase_auth_client(config or current_app.config)
    try:
        response = client.auth.get_user(token)
    except Exception as error:
        logger.info('Calendar authentication rejected: exception_type=%s', type(error).__name__)
        raise CalendarAuthenticationError('The Supabase access token is invalid or expired.') from error
    user = getattr(response, 'user', None)
    user_id = getattr(user, 'id', None)
    try:
        UUID(str(user_id))
    except (TypeError, ValueError):
        raise CalendarAuthenticationError('The Supabase token did not contain a valid user identity.')
    return {'user_id': str(user_id)}


def require_calendar_auth(view):
    """Protect only calendar foundation routes; existing routes are untouched."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        token = bearer_token()
        if not token:
            return _auth_error('A bearer token is required.')
        try:
            g.calendar_user = verify_calendar_user(token)
        except SupabaseConfigurationError:
            return jsonify({'success': False, 'status': 'error', 'message': 'Calendar authentication is not configured on the server.'}), 503
        except CalendarAuthenticationError as error:
            return _auth_error(str(error))
        return view(*args, **kwargs)
    return wrapped


def require_calendar_owner(user_id: str) -> None:
    """Foundation ownership guard for future resource routes."""
    authenticated = getattr(g, 'calendar_user', {}).get('user_id')
    if not authenticated or str(authenticated) != str(user_id):
        raise CalendarAuthenticationError('The authenticated user does not own this calendar resource.')


def _auth_error(message: str):
    response = jsonify({'success': False, 'status': 'error', 'message': message})
    response.status_code = 401
    response.headers['WWW-Authenticate'] = 'Bearer'
    return response
