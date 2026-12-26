   # Arudra CRM Agent

   An AI sales assistant and CRM for **Arudra Mobiles**, a mobile phone store. Customers chat on WhatsApp in Roman Telugu, an AI agent (Google Gemini) answers them, every customer becomes a scored lead, and staff manage leads and follow-ups in a web dashboard.

   This README describes what is **implemented today**. Planned work is listed separately under [Known limitations and next steps](#known-limitations-and-next-steps).

   ---

   ## Contents

   1. [How a WhatsApp message is handled](#how-a-whatsapp-message-is-handled)
   2. [Implemented features](#implemented-features)
   3. [Tech stack](#tech-stack)
   4. [Project structure](#project-structure)
   5. [Database tables](#database-tables)
   6. [API endpoints](#api-endpoints)
   7. [Configuration](#configuration)
   8. [Running locally](#running-locally)
   9. [Tests](#tests)
   10. [Deployment](#deployment)
   11. [Product catalogue](#product-catalogue)
   12. [Creating a catalogue CSV from table images](#creating-a-catalogue-csv-from-table-images)
   13. [Known limitations and next steps](#known-limitations-and-next-steps)

   ---

   ## How a WhatsApp message is handled

   ```text
   Customer (WhatsApp)
      │
      ▼
   Meta WhatsApp Cloud API ──POST──► FastAPI webhook  /api/v1/whatsapp/webhook
                                       │ 1. verify X-Hub-Signature-256, send blue ticks (background)
                                       │ 2. save customer (+ WhatsApp profile name),
                                       │    conversation and inbound message in Supabase
                                       │ 3. queue a job in Redis (ARQ), then reply 200 to Meta
                                       ▼
                                    Redis queue  "arudra:queue"
                                       │
                                       ▼
                                    ARQ worker  (up to 10 conversations at once)
                                       │ 4. lock the conversation (one job per customer)
                                       │ 5. collect all unanswered messages (quick bursts → one reply)
                                       │ 6. "typing..." kept alive every 20 s for slow replies, never sent after the reply
                                       │ 7. Gemini analyses the message → reply, intent, profile, buying signals
                                       │ 8. send the reply on WhatsApp
                                       │ 9. save the reply, lead score and lead in Supabase
                                       ▼
                                    Customer receives the reply

   Staff ──► React dashboard ──► FastAPI admin API (/api/v1/admin/*) ──► Supabase
   ```

   Why a queue: the webhook answers Meta within milliseconds, so Meta never times out or resends, and a traffic spike (for example 50+ customers at once) waits in Redis instead of overloading the server. If Gemini or WhatsApp fails, the job is retried; no message is lost or answered twice.

   ---

   ## Implemented features

   ### WhatsApp integration
   - Webhook verification (`GET`) with `WHATSAPP_VERIFY_TOKEN`.
   - Signature check of every incoming event (`X-Hub-Signature-256` with `WHATSAPP_APP_SECRET`).
   - Text messages are processed. Images, voice notes and other types are skipped (logged).
   - The customer's WhatsApp profile name is saved (`customers.whatsapp_profile_name`).
   - A name the customer types in the chat ("na peru Ravi", "I am Ravi") is extracted by Gemini, checked to look like a name, and saved in `customers.name`. The dashboard shows this name first, then the WhatsApp profile name, then the phone number. Names of other people ("na friend Kiran ki…") are not saved.
   - Duplicate deliveries from Meta are ignored (unique WhatsApp message ID).
   - If saving or queueing fails, the webhook returns 500 so Meta resends the event.
   - A new `WHATSAPP_ACCESS_TOKEN` saved in `.env` is picked up automatically on the next message; the server and worker do not need a restart (a real environment variable, e.g. on Render, takes priority).
   - The moment a text message arrives, the webhook sends one request that shows blue ticks and then "typing..." (a plain greeting, answered instantly, gets only the blue ticks). The worker refreshes "typing..." every 20 s for slow replies and never sends it after the reply. Neither ever delays the reply.
   - Customer and conversation IDs are cached in Redis for an hour, so follow-up messages skip two database lookups.
   - One shared HTTP connection to Meta for faster sends.

   ### Queue and reliability (Redis + ARQ)
   - Per-conversation lock: one customer's messages are answered in order, never in parallel.
   - Burst handling: messages sent within ~1 second are answered with one combined reply.
   - A message arriving while a reply is being generated gets its own reply afterwards.
   - No duplicate replies, even after a crash or restart (reply watermark stored in Redis and Supabase).
   - Messages older than 24 hours are not answered (WhatsApp's reply window).
   - Retries: Gemini errors and WhatsApp 429/5xx/network errors are retried up to 4 times (first retry after 1 s; 20 s after a Gemini rate-limit, whose quota is per minute). After the last failure the customer gets a polite Telugu fallback message.

   ### AI sales agent (Gemini via LangChain)
   - Model: `gemini-3.5-flash-lite` (set by `GEMINI_MODEL`), structured output (`SalesAnalysis`).
   - Replies in Roman Telugu as a showroom salesperson, using only catalogue facts.
   - Each turn returns: reply, intent (greeting, product enquiry, price enquiry, …), business scope, customer profile update, buying signals and the next best action.
   - **Greetings without AI:** a plain greeting ("hi", "hello sir", "namaskaram andi", "good morning") from a customer with no known brand or model gets an instant fixed welcome: "Namaskaram andi! 🙏 Arudra Mobiles ki swagatham. Meeru ye brand mobile purchase cheyalanukuntunnaru?" (with "<name> garu" if the name is known). No Gemini call and no product search.
   - **Sales flow (a guide, not a script):** brand → model → variant (with prices from the catalogue) → "Nice choice" + when will you buy (eeroju / ee week lo / just enquiry) and budget, in one message → payment method (Cash, Credit card, PhonePe) → thank-you saying the team will contact them. A just-enquiry customer gets a polite close instead of the payment question. The code works out `next_step` from the saved profile plus clear answers in the latest message (timeline words, amounts, payment words), and Gemini writes the reply, answering any question first and skipping steps the customer already covered.
   - If Gemini misses an amount like "66k", the budget parser fills it in.
   - **After the thank-you:** later messages ("hi", questions, anything) are answered from the customer's history (`after_close` step): a short greeting back, their chosen product, and an offer to help. The thank-you is never repeated. Choosing a different product (or brand or variant) restarts the flow from that point, and it gets its own thank-you. Naming a phone or brand after the chat ended is a fresh enquiry (`new_enquiry` step): the AI lists all variants of that model. A plain acknowledgement ("ok", "thanks") after the end gets a short sign-off with no greeting; the AI is told `customer_greeted` so it greets back only when greeted. "Just enquiry" ends the chat even without a budget.
   - **End of the chat:** the chat counts as ended when the flow is complete (thank-you or enquiry close), or when Gemini marks its reply as the one that wraps the chat up (`ends_conversation`): a thank-you even if a step like the variant was skipped, or a goodbye when the customer signs off ("ok bye", "store ki vastha"). It needs a phone to have been discussed, and it happens once: later messages continue as `after_close`. A variant picked by price ("41k dhi kavali") is matched to the catalogue variant within 3% of that price, before the AI replies, so the reply and the lead show the right variant.
   - **Offers consent buttons:** the reply that ends the chat is sent as a WhatsApp button message ending with "Arudra Mobiles nunchi mee <phone> ki vache offers, price drop updates WhatsApp lo pampamantara?" and the buttons **Haa, cheppandi 👍** / **Vaddu**. The answer is saved on the customer (`customers.offers_opt_in`: null = not answered, true = yes, false = no), with `offers_asked_at` and `offers_opt_in_at`. Taps and a plain **STOP** message are answered instantly without the AI. Each customer is asked once; if they never answer, again at most once a week. Replies with a question in the same batch still get an AI answer. The lead page on the dashboard shows the answer. Needs migration `20261225_offers_opt_in.sql`; until it is run, the thank-you goes out as plain text.
   - **Personality:** the agent chats like a friendly shop anna. It answers the customer's question fully first and asks at most one question (often none); the flow above is a gentle guide, not a form. It sometimes adds a light playful joke (never two replies in a row, never at the customer, never about complaints, broken phones or money worries). Small talk gets a warm one-liner. Clearly unrelated requests (cricket scores, homework, politics) get a friendly decline written by the AI, with a fixed fallback line if the AI gives none. Since the catalogue has no specs, the agent never describes camera, battery or performance: it shares variants and prices, and offers a store demo or a check with the team.
   - The instant fixed greeting is only for a brand-new customer's first message; returning customers are always answered by the AI with their history.
   - Variants typed as "8/256", "8+256" or "256gb" are recognised, so the next step is right even before the AI answers.
   - Fast and reliable calls: each Gemini call times out after 20 s. If Gemini has not answered in 3.5 s, a second identical call is sent and the first answer wins. No second call on a rate-limit error (it would fail too and use more quota).
   - The product search is skipped when the message only answers the buying flow ("cash", "eeroju, 66k", "repu") and mentions no brand, product or question, saving about 0.7 s.

   ### Conversation memory
   - No chat history is sent by default (`CHAT_HISTORY_MESSAGES=0`). Instead Gemini receives a compact JSON **customer context**: customer name, preferences (brand, model, variant, colour, need, usage), budget (min/max INR), purchase timeline, payment method, objections, the last turn (intent and what the bot asked) and `next_step`.
   - The context is rebuilt from Supabase for every job, so any worker can answer any customer and nothing is lost on restart.
   - Changing brand clears the old model, storage and colour.

   ### Lead qualification
   - Score 0–100 from the buying flow (`app/qualification/scoring.py`), mostly from facts in the customer profile so it is predictable:

     | Part | Points |
     |---|---|
     | Brand | 10 |
     | Model | 15 |
     | Variant (RAM/storage) | 10 |
     | Budget | 10 |
     | Timeline: today 25, tomorrow 22, this week / a date 18, this month 10, later 5, just enquiry 0 | up to 25 |
     | Payment method | 15 |
     | Gemini's judgement: transaction readiness 10, engagement 5 | up to 15 |

     Example: Samsung S25 FE 8GB/256GB, budget 66k, buying today, cash → 85–100 (High). The same phone as a just-enquiry → about 45 (Warm).
   - Levels: **High 80+**, **Hot 60+**, **Warm 30+**, **Cold** below 30 (same in backend and dashboard).
   - A lead keeps its **highest** score, so a closing "ok" or "bye" does not erase earlier interest.
   - New leads move to `interested` automatically at score 30+. Statuses set by staff are never overwritten.
   - Converted and lost leads are not modified; a new enquiry then opens a new lead.

   ### Admin dashboard (React + Vite, `dashboard/`)
   - Login with Supabase Auth; only active users in `admin_users` get access.
   - **Dashboard:** totals (all, new, high intent 80+, pending follow-ups, converted); cards open the matching filtered lead list; recent activity ordered by latest WhatsApp message.
   - **Leads:** customers not called yet, grouped under **Today / Yesterday / Older** by latest message. A small search box and **All / Today / Yesterday / Older** day filter (Calls done filters by call time). Tapping anywhere on a row opens the conversation; controls in the row (status, checkbox, buttons) still work on their own. Dashboard links can add a status or intent filter, shown as a removable chip. Change status inline; schedule follow-ups; call button; "Show more" paging. Until the call-done migration is run, the page shows all leads with a notice and the checkbox is disabled.
   - **Call done checkbox:** ticking it moves the lead to **Calls done** at once (with Undo). It saves the call time and the staff member in `leads.call_done_at` / `call_done_by`.
   - **Calls done:** called customers grouped under **Today / Yesterday / Older** by call time. A "New message" badge shows when the customer wrote again after the call. Unticking moves the lead back to Leads.
   - **Lead details:** customer profile, score, budget, last message time, follow-ups and the WhatsApp conversation (newest 200 messages).
   - **Follow-ups:** pending / completed / cancelled / all; reschedule inline; mark done; overdue highlighted.
   - Fast: pages show cached data instantly and refresh in the background; verified logins are cached on the server for 60 s; dashboard counts run in parallel; lead lists are sorted and paged in the database.
   - Responsive layout for desktop, tablet and phone.

   ### Email notifications (Resend) and the new-lead bell
   - **Login and logout emails:** every dashboard sign-in sends one email (time, device, IP), and every sign-out sends one too. They are keyed by the Supabase session, so page refreshes never resend them. Sign-outs are stored as `kind = login` with `payload.event = logout`, so no extra migration is needed.
   - **First lead of the day:** one email to the lead recipients.
   - **Unviewed leads:** when 5 new leads are waiting since the dashboard was last opened, one email; then one more for every additional lead (6, 7, 8...). Opening the dashboard resets only this counter (lead statuses are untouched); new leads then start a fresh count. An email still waiting to be sent when the dashboard is opened is skipped.
   - "Each day" is a calendar day in `NOTIFY_TIMEZONE` (Asia/Kolkata). All notification emails go to `NOTIFY_EMAIL_TO` when it is set (read live from `.env`, so changing it needs no restart); otherwise lead emails go to every active admin and login/logout emails to that admin. Phone numbers are masked in emails.
   - **No duplicates:** each email has a unique key in `email_notifications` (`login:<admin>:<day>`, `first_lead:<day>`, `unviewed:<round>:<count>`); the ARQ job ID is the notification ID; Resend gets the same key as its `Idempotency-Key`; a lead is counted once (`notification_counted_leads`); counting and resetting run under a row lock in Postgres (`count_new_lead`, `mark_leads_viewed`).
   - **Retries:** the ARQ job `send_email_notification` retries 429/5xx/network errors with backoff (5 s, 10 s, 20 s... up to `EMAIL_MAX_TRIES`). Other errors (e.g. unverified sender) are marked `failed` with the reason. Each email is rendered once and stored, so retries send identical content. History and status (`pending`, `sent`, `failed`, `skipped`) are in `email_notifications`.
   - **Dashboard bell:** a red count badge with a pulse, and an Instagram-style bubble (message icon + number) that pops in under the bell when new leads are waiting. Opening the dashboard (or returning to its tab) shows how many came in meanwhile; clicking the bell clears it. Refreshes every 30 s.
   - Needs `supabase/migrations/20261224_email_notifications.sql` (run once). Emails are skipped when `RESEND_API_KEY` or `EMAIL_FROM` is missing.

   ### Excel download
   - **Download Excel** on the Leads and Calls done pages offers **Today's leads** (leads with a customer message today, India time, the same as the dashboard's Today group) or **All leads**.
   - The file (`arudra-leads-<today|all>-<date>.xlsx`) has a title line with the export time and count, then one row per lead: S.No, first contact, last message, customer name, WhatsApp name, phone, product, budget, intent score, Hot/Warm/Cold, status, call done and time, offers answer, source. Dates are real Excel dates in India time; the header row is frozen and filterable.
   - Built on the server with `openpyxl` (admin login required). Customer text is always written as text, never as an Excel formula.

   ### Product search (RAG)
   - The WhatsApp agent searches the Supabase `products` table with pgvector (`match_products`) for product messages (see [Product catalogue](#product-catalogue)).
   - Embeddings: `gemini-embedding-2`, 768 dimensions.
   - There is no public product or chat API: the old test endpoints `/api/v1/chat` and `/api/v1/products/*` had no login and could spend Gemini credits, so they were removed on 25 Dec 2026.

   ---

   ## Tech stack

   | Layer | Technology |
   |---|---|
   | Backend | Python 3.12, FastAPI, Uvicorn |
   | AI | Google Gemini (`gemini-3.5-flash-lite`) through LangChain (`langchain-google-genai`) |
   | Embeddings | `google-genai`, `gemini-embedding-2` (768 dimensions) |
   | Queue | Redis + ARQ 0.28 |
   | Database | Supabase (PostgreSQL) with pgvector |
   | Messaging | WhatsApp Cloud API (Graph API v25.0) |
   | Dashboard | React 19, Vite, React Router, lucide-react, Supabase JS |
   | Auth | Supabase Auth + `admin_users` table |
   | Tests | pytest, pytest-asyncio, fakeredis |

   ---

   ## Project structure

   ```text
   app/
   main.py                    FastAPI app, CORS, Redis pool, /health
   config.py                  All settings (read from .env)
   api/
      whatsapp_webhook.py      Meta webhook: verify, save, queue
      admin.py                 Dashboard API (leads, follow-ups, counts)
   queue/
      redis.py                 Redis connection and queue name
      jobs.py                  process_conversation job (lock, batch, AI, send, save)
      worker.py                ARQ worker settings
   agent/
      sales_agent.py           One sales turn: context → Gemini → score
   chains/intent_chain.py     SalesAnalysis schema, prompt assembly, Gemini call with backup call
   llm/                       Gemini model factory and sales system prompt
   memory/
      conversation_manager.py  In-job conversation state and compact customer context
      history_repository.py    Supabase: customers, conversations, messages
   qualification/scoring.py   Lead score from the buying flow
   services/                  WhatsApp sending, leads, embeddings, emails, offers consent, product text
   repositories/              Supabase product vector search
   services/catalogue_context.py  Product facts for the WhatsApp agent (vector search + budget/category filters)
   scripts/embed_products.py    Create embeddings for products already in Supabase
   dashboard/                   React admin dashboard
   tests/                       Automated tests
   ```

   ---

   ## Database tables

   The tables live in Supabase. **Most of the SQL schema is not in this repository yet.** Changes made from now on are in `supabase/migrations/`; run each file once in the Supabase SQL editor.

   | Table | Main columns |
   |---|---|
   | `customers` | id, phone_e164 (unique), name, whatsapp_profile_name, city, address |
   | `conversations` | id, customer_id, lead_id, channel, status, started_at, last_message_at |
   | `messages` | id, conversation_id, customer_id, direction, sender_type, body, provider_message_id (unique), message_type, delivery_status, metadata (JSON), created_at |
   | `leads` | id, customer_id, status, intent_score, interested_product, product_model, budget, source, assigned_to, last_message_at, call_done_at, call_done_by, created_at, updated_at |
   | `followups` | id, lead_id, customer_id, assigned_to, due_at, note, status, completed_at |
   | `admin_users` | id (Supabase Auth user), email, role, is_active |
   | `notification_state` | one row: unviewed_count, epoch (reset round), last_viewed_at, last_viewed_by |
   | `notification_counted_leads` | lead_id (unique), epoch, counted_at |
   | `email_notifications` | id, kind (login / first_lead / unviewed_leads), dedupe_key (unique), recipients, payload, status, attempts, last_error, provider_message_id, sent_at |
   | `products` | product_id (unique), brand, model, variant, ram, storage, price_inr, mrp_inr, condition, stock_status, colors, battery, display, processor, camera, warranty_months, description, is_active, source_data, embedding, embedding_model, embedding_updated_at |

   Function `match_products(query_embedding, match_count, min_similarity, filter_brand, max_price, required_storage, only_in_stock)` does the vector search.

   Lead statuses: `new`, `interested`, `negotiating`, `converted`, `lost`. Follow-up statuses: `pending`, `completed`, `cancelled`.

   ---

   ## API endpoints

   | Method | Path | Auth | Purpose |
   |---|---|---|---|
   | GET | `/health` | none | Health check, including Redis |
   | GET | `/api/v1/whatsapp/webhook` | verify token | Meta webhook verification |
   | POST | `/api/v1/whatsapp/webhook` | Meta signature | Incoming WhatsApp events |
   | GET | `/api/v1/admin/me` | admin | Current admin |
   | GET | `/api/v1/admin/dashboard` | admin | Totals |
   | GET | `/api/v1/admin/leads` | admin | Leads: `search`, `status`, `min_intent`, `call_done` (true/false), `sort` (newest/intent/oldest/called), `limit`, `offset` |
   | GET | `/api/v1/admin/leads/{id}` | admin | Lead, customer, conversation, follow-ups |
   | PATCH | `/api/v1/admin/leads/{id}` | admin | Change status |
   | PATCH | `/api/v1/admin/leads/{id}/call` | admin | Tick or untick call done: `{"done": true}` |
   | POST | `/api/v1/admin/leads/{id}/followups` | admin | Create follow-up |
   | GET | `/api/v1/admin/followups` | admin | Follow-ups by status |
   | PATCH | `/api/v1/admin/followups/{id}` | admin | Complete, cancel, reschedule |
   | GET | `/api/v1/admin/notifications` | admin | Latest lead activity and `unviewed_count` |
   | POST | `/api/v1/admin/notifications/seen` | admin | Dashboard opened: reset the unviewed-lead counter, returns `new_leads` |
   | POST | `/api/v1/admin/session/login` | admin | After sign-in: one login email per session |
   | POST | `/api/v1/admin/session/logout` | admin | Before sign-out: one logout email per session |
   | GET | `/api/v1/admin/leads/export?scope=today\|all` | admin | Leads as an Excel (.xlsx) file |

   Admin endpoints need `Authorization: Bearer <Supabase access token>`.

   ---

   ## Configuration

   Backend settings go in `.env` in the project root. Never commit this file.

   | Variable | Required | Default | Purpose |
   |---|---|---|---|
   | `GEMINI_API_KEY` | yes | | Gemini API key |
   | `GEMINI_MODEL` | | `gemini-3.5-flash-lite` | Chat model |
   | `GEMINI_TIMEOUT_SECONDS` | | `20` | Give up on one Gemini call after this |
   | `GEMINI_HEDGE_AFTER_SECONDS` | | `3.5` | Send a backup Gemini call after this |
   | `GEMINI_EMBEDDING_MODEL` | | `gemini-embedding-2` | Embedding model |
   | `GEMINI_EMBEDDING_DIMENSIONS` | | `768` | Embedding size |
   | `CHAT_HISTORY_MESSAGES` | | `0` | Past messages sent to Gemini (0–24) |
   | `WHATSAPP_ACCESS_TOKEN` | yes | | Meta access token |
   | `WHATSAPP_PHONE_NUMBER_ID` | yes | | Sending phone number ID |
   | `WHATSAPP_BUSINESS_ACCOUNT_ID` | yes | | WhatsApp Business account ID |
   | `WHATSAPP_VERIFY_TOKEN` | yes | | Your chosen webhook verify token |
   | `WHATSAPP_APP_SECRET` | yes | | Meta app secret (signature check) |
   | `WHATSAPP_API_VERSION` | | `v25.0` | Graph API version |
   | `SUPABASE_URL` | yes | | Supabase project URL |
   | `SUPABASE_SECRET_KEY` | yes | | Supabase secret key (server only) |
   | `REDIS_URL` | | `redis://localhost:6379/0` | Redis connection |
   | `QUEUE_DEBOUNCE_SECONDS` | | `0.5` | Wait to batch quick messages |
   | `TYPING_DELAY_SECONDS` | | `1.0` | For a greeting only: show "typing..." if the reply is not ready after this |
   | `QUEUE_MAX_TRIES` | | `4` | Attempts per job |
   | `WORKER_MAX_JOBS` | | `10` | Conversations processed at once per worker |
   | `WORKER_JOB_TIMEOUT` | | `300` | Seconds before a job is stopped |
   | `RESEND_API_KEY` | for email | | Resend API key (sending access is enough) |
   | `EMAIL_FROM` | for email | | Sender, e.g. `Arudra CRM <alerts@your-domain>`; the domain must be verified in Resend |
   | `NOTIFY_EMAIL_TO` | | active admins | Comma-separated recipients of all notification emails; read live from `.env` |
   | `NOTIFY_TIMEZONE` | | `Asia/Kolkata` | Time zone for "each day" |
   | `UNVIEWED_LEADS_THRESHOLD` | | `5` | Unviewed leads before the first email |
   | `EMAIL_MAX_TRIES` | | `5` | Attempts per email |
   | `DASHBOARD_URL` | | `http://localhost:5173` | Link used in emails |

   Dashboard settings go in `dashboard/.env.local`: `VITE_API_BASE_URL`, `VITE_SUPABASE_URL`, `VITE_SUPABASE_PUBLISHABLE_KEY`.

   ---

   ## Running locally

   Install once:

   ```bash
   python3.12 -m venv .venv && source .venv/bin/activate
   pip install -r requirements.txt
   cd dashboard && npm install && cd ..
   brew install redis
   ```

   Start Redis once with `brew services start redis` (check it with `redis-cli ping`, which should print `PONG`). Then use one terminal for each service:

   | Terminal | Command |
   |---|---|
   | 1. API | `source .venv/bin/activate && uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload` |
   | 2. Worker | `source .venv/bin/activate && arq app.queue.worker.WorkerSettings` |
   | 3. Dashboard | `cd dashboard && npm run dev` → http://127.0.0.1:5173 |
   | 4. Tunnel | `ngrok http 8000` |

   Restart the worker after changing backend code; it does not reload by itself. In Meta → WhatsApp → Configuration, set the callback URL to `https://<ngrok-address>/api/v1/whatsapp/webhook`, enter your verify token and subscribe to **messages**. The free ngrok address changes on every restart.

   To stop: press Ctrl+C in each terminal, then run `brew services stop redis`.

   ---

   ## Tests

   ```bash
   .venv/bin/python -m pytest tests -q
   ```

   There are 206 tests. They cover the webhook, queue ordering and batching, duplicate prevention, retries and fallback, the 24-hour window, typing order, the backup Gemini call, customer context, lead scoring and status rules, budget/category detection for product search, the sales flow and greeting, end-of-chat detection and variant-by-price, the call-done endpoint and filters, and email notifications (login/logout per session, the 5/6/7 counter, retries, no duplicates), the offers buttons (asked once, yes/no/STOP saved, plain-text fallback), the Excel export and live `.env` token reloading. They use in-memory Redis and fake Supabase/Gemini/Resend, so they need no network.

   ---

   ## Deployment

   Recommended: **Render** with four services:
   1. **Web Service:** `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
   2. **Background Worker:** `arq app.queue.worker.WorkerSettings`
   3. **Key Value (Redis)** instance; set `REDIS_URL` to its internal URL
   4. **Static Site:** the dashboard (`npm run build`, publish `dist`)

   Add more worker instances, or raise `WORKER_MAX_JOBS`, when traffic grows. A VPS also works with the same four processes under systemd or Docker, but you then manage updates, TLS and restarts yourself.

   ---

   ## Product catalogue

   ### Where products come from today

   | Used by | Source | Matching |
   |---|---|---|
   | WhatsApp sales agent | Supabase `products` table, searched on every message | Vector similarity, plus a price limit and product type taken from the message |

   Supabase is the only product source. The demo file `data/mobiles.json` and its loader were removed on 22 Dec 2026.

   How the WhatsApp agent picks products for each message (`app/services/catalogue_context.py`):

   1. Search text = the message plus the customer's known brand, model, storage, need and usage.
   2. Budget: the largest amount in the message (`20k`, `15,000`, `1.5 lakh`, `₹18,999`; not `5000 mAh` or `50MP`), otherwise the saved budget. Products up to budget + 5% are allowed.
   3. Product type: `phone`/`mobile` → phone, `tab`/`tablet` → tablet, `watch`/`buds` → wearable. Mixed or no type → all categories.
   4. The 6 closest products go to Gemini as the only allowed price and product facts. Empty fields are left out. Unknown stock is shown as "Not confirmed", so the bot never claims availability.
   5. If the search fails, Gemini is told not to quote any price.
   6. Brands the store does not list (e.g. iPhone, OnePlus, Pixel): if the customer names one, Gemini gets a NOT IN PRICE LIST note and must say so plainly, without asking about variants. Catalogue brands are read from Supabase and cached for 10 minutes.

   ### Embeddings after an import

   RAG search only finds products that have an embedding. Importing rows directly into Supabase (CSV upload, table editor) leaves `embedding` empty. After every import or product change, run:

   ```bash
   .venv/bin/python -m scripts.embed_products          # products without an embedding
   .venv/bin/python -m scripts.embed_products --all    # re-embed everything (after editing product details)
   ```

   - Model `gemini-embedding-2`, 768 dimensions (`GEMINI_EMBEDDING_MODEL`, `GEMINI_EMBEDDING_DIMENSIONS`). The database `embedding` column must be `vector(768)`.
   - One API call per product: this model merges a list of inputs into one vector, so batching is not possible.
   - On Gemini's per-minute limit (429) the script waits and retries. Running it again processes only what is still missing.
   - Embedded text: brand, model, variant, category, the price-list label (`source_data.source_label`), RAM, storage, condition, specs, colours and description. Price and stock are filtered as columns, not embedded.
   - The database has two `match_products` versions. The app calls the newer one, which has `filter_category`. To remove the old one, run in the Supabase SQL editor: `drop function public.match_products(extensions.vector, integer, double precision, text, numeric, text, boolean);`

   ### Product fields

   Columns of the Supabase `products` table, shown as one product:

   ```json
   {
   "product_id": "ARM001",
   "brand": "Apple",
   "model": "iPhone 15",
   "variant": "128GB",
   "ram": "6GB",
   "storage": "128GB",
   "price_inr": 42999,
   "mrp_inr": 69900,
   "condition": "brand_new",
   "stock_status": "in_stock",
   "colors": ["Black"],
   "battery": "3349 mAh",
   "display": "6.1-inch OLED",
   "processor": "A16 Bionic",
   "camera": "48MP + 12MP",
   "warranty_months": 12,
   "description": "Apple iPhone 15 128GB smartphone with A16 Bionic processor."
   }
   ```

   ---

   ## Creating a catalogue CSV from table images

   The client sends **photos or screenshots of price and stock tables**. Turn them into one clean CSV that follows the specification below, so it can be converted into the catalogue without manual fixing.

   > **Status:** there is no CSV import script in this repository; the catalogue was uploaded into Supabase directly. Run `scripts/embed_products.py` after every upload. The CSV columns below match the `products` table columns, so the CSV can be uploaded to that table directly.

   ### CSV format

   - UTF-8, comma-separated, one header row, exactly these 17 columns in this order:

   ```csv
   product_id,brand,model,variant,ram,storage,price_inr,mrp_inr,condition,stock_status,colors,battery,display,processor,camera,warranty_months,description
   ```

   - **One row = one sellable variant**: brand + model + RAM + storage (and condition). If colours of the same variant have **different prices or stock**, use one row per colour.
   - Put a field in double quotes if it contains a comma. Write a double quote inside a field as `""`.
   - No blank rows, subtotal rows, section-title rows, notes below the table, or merged cells. When the image uses a merged cell (for example a brand name spanning several rows), repeat the value in every row it covers.

   ### Column rules

   | Column | Required | Format | Example |
   |---|---|---|---|
   | `product_id` | yes | Unique, stable ID: `ARM` + 3 digits, numbered in table order. Keep the same ID for the same product in later updates. | `ARM001` |
   | `brand` | yes | Official spelling and capitalisation | `Samsung`, `Apple`, `OnePlus`, `iQOO`, `Xiaomi`, `Redmi` |
   | `model` | yes | Full model name without brand, RAM or storage | `Galaxy S24`, `iPhone 15 Plus`, `Nord CE 4` |
   | `variant` | | The seller's variant label; if none, the storage | `128GB`, `8GB/256GB` |
   | `ram` | | Number + `GB`, no space | `8GB` |
   | `storage` | | Number + `GB` or `TB`, no space | `256GB`, `1TB` |
   | `price_inr` | yes | Selling price, whole number, no ₹, commas, `/-` or text | `42999` |
   | `mrp_inr` | | MRP, whole number | `69900` |
   | `condition` | | `brand_new`, `refurbished` or `used` | `brand_new` |
   | `stock_status` | | `in_stock`, `out_of_stock` or `unknown` | `in_stock` |
   | `colors` | | Colour names separated by ` \| ` | `Black \| Blue` |
   | `battery` | | As shown, with unit | `5000 mAh` |
   | `display` | | As shown | `6.1-inch OLED` |
   | `processor` | | As shown | `Snapdragon 8 Gen 3` |
   | `camera` | | Main cameras joined with ` + ` | `50MP + 12MP + 10MP` |
   | `warranty_months` | | Whole number of months (1 year → `12`) | `12` |
   | `description` | | Any other information from the image (offers, exchange, EMI, bundled items, remarks, quantity), copied faithfully | `Bank offer ₹2,000 off; charger in box` |

   ### Rules that prevent lost or wrong information

   1. **Copy every value; never guess.** If a cell is empty or unreadable, leave the CSV field empty. Never fill it from general phone knowledge.
   2. **Nothing may be dropped.** If information has no matching column, put it in `description` for that row.
   3. **Convert formats, not meanings:**
      - `₹42,999/-` becomes `42999`, and `1 yr` becomes `12`.
      - `Avl`, `Yes`, `✓` or a quantity above 0 becomes `in_stock`.
      - `NA`, `No`, `✗` or `0` becomes `out_of_stock`.
      - If availability is not shown, use `unknown`.
   4. **Values that apply to the whole table go in every row.** If a heading or footnote applies to every row ("All prices include GST", "Warranty 1 year"), put it in each affected row: in the matching column, or else in `description`.
   5. **Rows from several images:** combine them into one CSV. When the same variant appears twice, keep one row and report the conflicting values. Do not pick one silently.
   6. **Check after converting:**
      - The number of CSV rows equals the number of product rows in all images.
      - Every price in the images appears in the CSV.
      - Every row has `product_id`, `brand`, `model` and `price_inr`.
      - No `product_id` is used twice.

   ### Prompt to give Claude with the images

   ```text
   Convert the attached product table images into ONE CSV for the Arudra Mobiles catalogue.
   Follow the "Creating a catalogue CSV from table images" section of the README exactly:
   - the 17 columns in the given order,
   - one row per variant (brand + model + RAM + storage),
   - the column formats,
   - no guessing: empty when unknown,
   - everything else goes in description.

   Output:
   1. The CSV in one code block.
   2. A "Review" list naming every cell that was unclear, unreadable, conflicting or converted
      (for example "Avl" → in_stock), with image name and row, so I can confirm it.
   3. The check: product rows per image, total rows in the CSV, and confirmation that
      every price in the images appears in the CSV.
   ```

   ---

   ## Known limitations and next steps

   - **Stock:** every imported product has `stock_status = unknown`, so the bot can never say a phone is in stock. Update stock in Supabase to enable that.
   - **Brand-only filter:** brand is matched by similarity, not as a strict filter, so a brand question can occasionally include a similar product from another brand.
   - **Media messages:** images, voice notes and documents from customers are ignored.
   - **Delivery status:** delivered and read statuses from Meta are not saved.
   - **No SQL schema in the repo:** the table and `match_products` definitions are not in the repository.
   - **Demo leads:** the Supabase database still contains 8 demo leads (phone numbers ending 0001–0008).
   - **CORS:** allows every `*.vercel.app` site. Restrict it to the dashboard's own domain.
   - **Logs:** they contain customer phone numbers.
   - **Version control:** the project is not a git repository yet.
