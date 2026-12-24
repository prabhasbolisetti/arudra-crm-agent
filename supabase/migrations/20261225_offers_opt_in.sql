-- Offers / follow-up consent, asked with WhatsApp buttons at the end of
-- the sales chat (thank-you or enquiry close).
--
-- offers_opt_in:     null  = not answered yet
--                    true  = customer tapped "Haa, cheppandi" (wants offers)
--                    false = customer tapped "Vaddu" or sent STOP
-- offers_asked_at:   when the buttons were last sent
-- offers_opt_in_at:  when the customer last answered (yes, no or STOP)
--
-- Only customers with offers_opt_in = true may get marketing templates.

alter table public.customers
  add column if not exists offers_opt_in boolean,
  add column if not exists offers_asked_at timestamptz,
  add column if not exists offers_opt_in_at timestamptz;

comment on column public.customers.offers_opt_in is
  'Offers consent: null = not answered, true = yes, false = no / STOP';
comment on column public.customers.offers_asked_at is
  'When the offers buttons were last sent';
comment on column public.customers.offers_opt_in_at is
  'When the customer last answered the offers question';

-- Fast lookup of customers who agreed, for future follow-up campaigns.
create index if not exists customers_offers_opt_in_idx
  on public.customers (offers_opt_in_at)
  where offers_opt_in is true;
