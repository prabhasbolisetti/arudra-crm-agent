-- "Call done" tick on leads (dashboard Leads page → Calls done page).
-- Run once in the Supabase SQL editor. Safe to run again.

alter table public.leads
  add column if not exists call_done_at timestamptz,
  add column if not exists call_done_by uuid references auth.users (id) on delete set null;

-- Calls done page: newest calls first.
create index if not exists leads_call_done_at_idx
  on public.leads (call_done_at desc)
  where call_done_at is not null;

-- Leads page: leads not called yet, newest message first.
create index if not exists leads_not_called_last_message_idx
  on public.leads (last_message_at desc)
  where call_done_at is null;

-- Make the new columns visible to the API immediately.
notify pgrst, 'reload schema';
