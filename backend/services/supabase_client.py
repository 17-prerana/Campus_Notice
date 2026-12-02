"""Minimal server-side Supabase client configuration for calendar auth."""
from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlparse

from supabase import create_client


class SupabaseConfigurationError(RuntimeError):
    """Raised when the server cannot safely configure Supabase Auth."""


@dataclass(frozen=True)
class SupabaseSettings:
    url: str
    anon_key: str


def get_supabase_settings(config) -> SupabaseSettings:
    url = (config.get('SUPABASE_URL') or '').strip()
    anon_key = (config.get('SUPABASE_ANON_KEY') or config.get('SUPABASE_PUBLISHABLE_KEY') or '').strip()
    parsed = urlparse(url)
    valid_scheme = parsed.scheme == 'https' or (parsed.scheme == 'http' and parsed.hostname in {'localhost', '127.0.0.1'})
    if not url or not parsed.netloc or not valid_scheme or not anon_key:
        raise SupabaseConfigurationError('Supabase Auth is not configured on the server.')
    return SupabaseSettings(url=url, anon_key=anon_key)


def create_supabase_auth_client(config):
    settings = get_supabase_settings(config)
    return create_client(settings.url, settings.anon_key)


def create_supabase_database_client(config, access_token: str):
    """Create a PostgREST client carrying the caller's JWT for RLS."""
    if not access_token:
        raise SupabaseConfigurationError('A Supabase access token is required.')
    client = create_supabase_auth_client(config)
    client.postgrest.auth(access_token)
    return client
