-- Run in the Supabase SQL editor. Also create a private Storage bucket named "bills".
-- Money is numeric(14,2): never float.

create extension if not exists pgcrypto;

create table if not exists bills (
  id               uuid primary key default gen_random_uuid(),
  created_at       timestamptz not null default now(),
  wa_from          text,
  wa_message_id    text unique,           -- WhatsApp retries the webhook; this stops double processing
  image_path       text,
  image_phash      text,
  supplier_name    text,
  supplier_gstin   text,
  invoice_number   text,
  invoice_date     date,
  taxable_value    numeric(14,2),
  cgst             numeric(14,2),
  sgst             numeric(14,2),
  igst             numeric(14,2),
  cess             numeric(14,2),
  total_amount     numeric(14,2),
  extraction       jsonb,                 -- raw model output incl. per-field confidence
  issues           jsonb not null default '[]',
  dedupe_key       text,                  -- supplier GSTIN | invoice no | total
  duplicate_of     uuid references bills(id),
  reviewed_by      text,
  reviewed_at      timestamptz,
  status           text not null default 'processing'
                   check (status in ('processing','posted','review','duplicate','rejected'))
);

-- A posted or under-review bill can't share a dedupe key with another one.
create unique index if not exists bills_dedupe_active
  on bills (dedupe_key) where status in ('posted','review') and dedupe_key is not null;

create table if not exists ledger_entries (
  id               uuid primary key default gen_random_uuid(),
  created_at       timestamptz not null default now(),
  bill_id          uuid not null references bills(id),
  entry_date       date not null,
  party_name       text,
  party_gstin      text,
  invoice_number   text,
  voucher_type     text not null default 'purchase',
  taxable_value    numeric(14,2) not null,
  cgst             numeric(14,2) not null default 0,
  sgst             numeric(14,2) not null default 0,
  igst             numeric(14,2) not null default 0,
  cess             numeric(14,2) not null default 0,
  total_amount     numeric(14,2) not null,
  itc_eligible     boolean not null default true
);

create table if not exists review_queue (
  id               uuid primary key default gen_random_uuid(),
  created_at       timestamptz not null default now(),
  bill_id          uuid not null references bills(id),
  reasons          jsonb not null,
  resolved         boolean not null default false,
  resolved_by      text,
  resolved_at      timestamptz,
  resolution       jsonb
);

create table if not exists audit_log (
  id               bigint generated always as identity primary key,
  at               timestamptz not null default now(),
  actor            text not null,          -- 'agent', 'owner', 'accountant'
  action           text not null,
  bill_id          uuid references bills(id),
  detail           jsonb
);

-- Server uses the service key; keep anon locked out.
alter table bills          enable row level security;
alter table ledger_entries enable row level security;
alter table review_queue   enable row level security;
alter table audit_log      enable row level security;
