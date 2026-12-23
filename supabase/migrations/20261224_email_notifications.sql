-- Email notifications: state, history and atomic counting.
-- Run once in the Supabase SQL editor.

-- Unviewed-lead counter. One row (id = 1).
-- epoch goes up each time the dashboard is opened with leads waiting,
-- so every round of "5, 6, 7..." emails has its own duplicate keys.
create table if not exists public.notification_state (
  id smallint primary key default 1 check (id = 1),
  unviewed_count integer not null default 0 check (unviewed_count >= 0),
  epoch integer not null default 0,
  last_viewed_at timestamptz,
  last_viewed_by uuid references auth.users (id) on delete set null,
  updated_at timestamptz not null default now()
);

insert into public.notification_state (id) values (1)
on conflict (id) do nothing;

-- Each lead is counted at most once, even if a job is retried.
create table if not exists public.notification_counted_leads (
  lead_id uuid primary key references public.leads (id) on delete cascade,
  epoch integer not null,
  counted_at timestamptz not null default now()
);

-- History of every notification email. dedupe_key is unique, so the
-- same email can never be queued twice.
create table if not exists public.email_notifications (
  id uuid primary key default gen_random_uuid(),
  kind text not null check (kind in ('login', 'first_lead', 'unviewed_leads')),
  dedupe_key text not null unique,
  recipients text[] not null,
  payload jsonb not null default '{}'::jsonb,
  status text not null default 'pending'
    check (status in ('pending', 'sent', 'failed', 'skipped')),
  attempts integer not null default 0,
  last_error text,
  provider_message_id text,
  created_at timestamptz not null default now(),
  sent_at timestamptz,
  updated_at timestamptz not null default now()
);

create index if not exists email_notifications_created_idx
  on public.email_notifications (created_at desc);

-- Only the backend (service key) uses these tables.
alter table public.notification_state enable row level security;
alter table public.notification_counted_leads enable row level security;
alter table public.email_notifications enable row level security;

-- Count a new lead. Atomic: the state row is locked, and a lead that
-- was already counted is not counted again.
create or replace function public.count_new_lead(p_lead_id uuid)
returns table (counted boolean, unviewed_count integer, epoch integer)
language plpgsql
security definer
set search_path = public
as $$
#variable_conflict use_column
declare
  current_epoch integer;
begin
  select s.epoch into current_epoch
  from notification_state s
  where s.id = 1
  for update;

  insert into notification_counted_leads (lead_id, epoch)
  values (p_lead_id, current_epoch)
  on conflict (lead_id) do nothing;

  if not found then
    return query
      select false, s.unviewed_count, s.epoch
      from notification_state s where s.id = 1;
    return;
  end if;

  return query
    update notification_state s
    set unviewed_count = s.unviewed_count + 1,
        updated_at = now()
    where s.id = 1
    returning true, s.unviewed_count, s.epoch;
end;
$$;

-- The dashboard was opened: reset the counter (lead statuses are not
-- touched) and return how many leads were waiting.
create or replace function public.mark_leads_viewed(p_admin uuid)
returns table (previous_count integer, epoch integer)
language plpgsql
security definer
set search_path = public
as $$
#variable_conflict use_column
declare
  waiting integer;
begin
  select s.unviewed_count into waiting
  from notification_state s
  where s.id = 1
  for update;

  return query
    update notification_state s
    set unviewed_count = 0,
        epoch = case when waiting > 0 then s.epoch + 1 else s.epoch end,
        last_viewed_at = now(),
        last_viewed_by = p_admin,
        updated_at = now()
    where s.id = 1
    returning waiting, s.epoch;
end;
$$;

revoke all on function public.count_new_lead(uuid) from public, anon, authenticated;
revoke all on function public.mark_leads_viewed(uuid) from public, anon, authenticated;
grant execute on function public.count_new_lead(uuid) to service_role;
grant execute on function public.mark_leads_viewed(uuid) to service_role;

notify pgrst, 'reload schema';
