-- WOS Gift Code Catcher — Supabase Postgres Schema & RLS Reference
-- Bu şema 'wos-gift-codes' Supabase projesine migration olarak uygulanmıştır.

-- Yeni bir admin kullanıcısı oluşturduktan sonra yetki vermek için:
-- insert into public.app_admins (user_id)
-- select id from auth.users where email = 'sizin-epostaniz@ornek.com'
-- on conflict do nothing;

create table if not exists public.app_admins (
  user_id uuid primary key references auth.users(id) on delete cascade,
  created_at timestamptz not null default now()
);

create table if not exists public.players (
  player_id text primary key check (player_id ~ '^[0-9]+$'),
  nickname text not null,
  state text not null check (state ~ '^[0-9]+$'),
  active boolean not null default true,
  note text not null default '',
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create table if not exists public.codes (
  code text primary key,
  source text not null default 'scraped' check (source in ('scraped', 'manual', 'retry', 'legacy')),
  on_site boolean not null default false,
  first_seen_at timestamptz,
  last_seen_at timestamptz,
  created_at timestamptz not null default now()
);

create table if not exists public.redemptions (
  code text not null references public.codes(code) on delete cascade,
  player_id text not null references public.players(player_id) on delete cascade,
  nickname text not null default '',
  state text not null default '',
  status text not null check (status in (
    'success', 'used', 'same_type', 'player_error', 'code_error',
    'account_ineligible', 'rate_limit', 'captcha_required', 'unknown', 'error'
  )),
  reason text not null default '',
  raw_message text not null default '',
  api_response jsonb,
  attempts integer not null default 1 check (attempts >= 1),
  retry_pending boolean not null default false,
  updated_at timestamptz not null default now(),
  primary key (code, player_id)
);

create table if not exists public.runs (
  id bigint generated always as identity primary key,
  trigger text not null default 'scheduled',
  started_at timestamptz not null default now(),
  finished_at timestamptz,
  scraped_codes text[] not null default '{}',
  processed_codes text[] not null default '{}',
  retried_count integer not null default 0,
  summary jsonb not null default '{}'::jsonb
);
