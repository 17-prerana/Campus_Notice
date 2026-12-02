-- Private storage for encrypted Google OAuth refresh tokens.
create table if not exists public.google_calendar_tokens (
    user_id uuid primary key references auth.users(id) on delete cascade,
    google_account_id text,
    encrypted_refresh_token text not null,
    scopes text[] not null default '{}',
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

alter table public.google_calendar_tokens enable row level security;

-- Only backend service-role operations can access these tokens.
revoke all on public.google_calendar_tokens from public, anon, authenticated;
grant select, insert, update, delete
on public.google_calendar_tokens to service_role;