-- Calendar foundation for Phase 2A.
-- Apply in Supabase SQL Editor or through the project's migration workflow.
-- Google OAuth access and refresh tokens are intentionally not stored here.

create table if not exists public.calendar_event_drafts (
    id uuid primary key default gen_random_uuid(),
    user_id uuid not null references auth.users(id) on delete cascade,
    source_notice_id text not null,
    source_event_key text not null,
    title text not null,
    event_date date,
    start_time time,
    end_time time,
    time_zone text,
    all_day boolean not null default true,
    description text,
    venue text,
    source_page integer,
    confidence text,
    warnings jsonb not null default '[]'::jsonb,
    approval_status text not null default 'pending'
        check (approval_status in ('pending', 'approved', 'rejected')),
    sync_status text not null default 'not_synced'
        check (sync_status in ('not_synced', 'synced', 'sync_failed')),
    google_event_id text,
    created_at timestamptz not null default timezone('utc', now()),
    updated_at timestamptz not null default timezone('utc', now()),
    unique (user_id, source_notice_id, source_event_key)
);

create index if not exists calendar_event_drafts_user_id_idx
    on public.calendar_event_drafts (user_id);

create index if not exists calendar_event_drafts_user_status_idx
    on public.calendar_event_drafts (user_id, approval_status, sync_status);

create unique index if not exists calendar_event_drafts_user_google_event_idx
    on public.calendar_event_drafts (user_id, google_event_id)
    where google_event_id is not null;

create table if not exists public.calendar_connections (
    id uuid primary key default gen_random_uuid(),
    user_id uuid not null unique references auth.users(id) on delete cascade,
    google_account_id text,
    connection_status text not null default 'disconnected'
        check (connection_status in ('disconnected', 'connected', 'revoked')),
    created_at timestamptz not null default timezone('utc', now()),
    updated_at timestamptz not null default timezone('utc', now())
);

create index if not exists calendar_connections_user_id_idx
    on public.calendar_connections (user_id);

create table if not exists public.calendar_preferences (
    user_id uuid primary key references auth.users(id) on delete cascade,
    selected_calendar_id text,
    time_zone text,
    created_at timestamptz not null default timezone('utc', now()),
    updated_at timestamptz not null default timezone('utc', now())
);

alter table public.calendar_event_drafts enable row level security;
alter table public.calendar_connections enable row level security;
alter table public.calendar_preferences enable row level security;

drop policy if exists calendar_event_drafts_owner_select on public.calendar_event_drafts;
create policy calendar_event_drafts_owner_select
    on public.calendar_event_drafts for select
    using (auth.uid() = user_id);

drop policy if exists calendar_event_drafts_owner_insert on public.calendar_event_drafts;
create policy calendar_event_drafts_owner_insert
    on public.calendar_event_drafts for insert
    with check (auth.uid() = user_id);

drop policy if exists calendar_event_drafts_owner_update on public.calendar_event_drafts;
create policy calendar_event_drafts_owner_update
    on public.calendar_event_drafts for update
    using (auth.uid() = user_id)
    with check (auth.uid() = user_id);

drop policy if exists calendar_event_drafts_owner_delete on public.calendar_event_drafts;
create policy calendar_event_drafts_owner_delete
    on public.calendar_event_drafts for delete
    using (auth.uid() = user_id);

drop policy if exists calendar_connections_owner_select on public.calendar_connections;
create policy calendar_connections_owner_select
    on public.calendar_connections for select
    using (auth.uid() = user_id);

drop policy if exists calendar_connections_owner_insert on public.calendar_connections;
create policy calendar_connections_owner_insert
    on public.calendar_connections for insert
    with check (auth.uid() = user_id);

drop policy if exists calendar_connections_owner_update on public.calendar_connections;
create policy calendar_connections_owner_update
    on public.calendar_connections for update
    using (auth.uid() = user_id)
    with check (auth.uid() = user_id);

drop policy if exists calendar_connections_owner_delete on public.calendar_connections;
create policy calendar_connections_owner_delete
    on public.calendar_connections for delete
    using (auth.uid() = user_id);

drop policy if exists calendar_preferences_owner_select on public.calendar_preferences;
create policy calendar_preferences_owner_select
    on public.calendar_preferences for select
    using (auth.uid() = user_id);

drop policy if exists calendar_preferences_owner_insert on public.calendar_preferences;
create policy calendar_preferences_owner_insert
    on public.calendar_preferences for insert
    with check (auth.uid() = user_id);

drop policy if exists calendar_preferences_owner_update on public.calendar_preferences;
create policy calendar_preferences_owner_update
    on public.calendar_preferences for update
    using (auth.uid() = user_id)
    with check (auth.uid() = user_id);

drop policy if exists calendar_preferences_owner_delete on public.calendar_preferences;
create policy calendar_preferences_owner_delete
    on public.calendar_preferences for delete
    using (auth.uid() = user_id);
