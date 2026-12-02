# Database

Supabase migrations live in `database/migrations/` and must be applied to the
configured Supabase project. Do not store credentials or exported production
data in this directory.

The calendar foundation migration creates user-owned draft, connection
metadata, and preference tables with foreign keys, indexes, unique keys, and
Row Level Security policies. It intentionally stores no Google OAuth access or
refresh tokens.
