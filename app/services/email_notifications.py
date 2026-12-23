"""
Email notifications through Resend.

- Login: the first successful dashboard login of each day, per admin.
- First lead: the first new lead of each day.
- Unviewed leads: when 5 new leads are waiting unviewed, then one more
  email for every additional lead (6, 7, 8...) until the dashboard is
  opened. Opening it resets only the counter, never lead statuses. An
  email still waiting to be sent when the dashboard is opened is skipped.

Duplicate prevention, in layers:
1. email_notifications.dedupe_key is unique, so an email is recorded
   (and queued) once. Keys: login:<admin>:<day>, first_lead:<day>,
   unviewed:<epoch>:<count>.
2. The ARQ job ID is the notification ID, so it is queued once.
3. Resend receives the same key as its Idempotency-Key, so a retry
   after an unrecorded success does not send again.
4. A lead is counted once (notification_counted_leads), atomically in
   Postgres (count_new_lead).
"""

import asyncio
import html
import logging
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import httpx
from arq import Retry
from arq.connections import ArqRedis

from app.config import live_env, settings
from app.db.supabase_client import get_supabase


logger = logging.getLogger(__name__)

EMAIL_JOB_NAME = "send_email_notification"
RESEND_URL = "https://api.resend.com/emails"
BRAND = "Arudra Mobiles CRM"
LIST_LIMIT = 5


async def _run(operation):
    return await asyncio.to_thread(operation)


def _zone() -> ZoneInfo:
    return ZoneInfo(settings.NOTIFY_TIMEZONE)


def local_day(now: datetime | None = None) -> str:
    """Today's date in the store's time zone, e.g. 2026-12-24."""
    return (now or datetime.now(timezone.utc)).astimezone(_zone()).date().isoformat()


def _local_time(value) -> str:
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return value.astimezone(_zone()).strftime("%d %b %Y, %I:%M %p")


def emails_enabled() -> bool:
    key = settings.RESEND_API_KEY.get_secret_value() if settings.RESEND_API_KEY else ""
    return bool(key and settings.EMAIL_FROM)


def _clean_recipients(values) -> list[str]:
    return sorted({
        value.strip().lower()
        for value in values or []
        if value and "@" in value
    })


def configured_recipients() -> list[str]:
    """
    NOTIFY_EMAIL_TO (comma-separated). Read live from .env, so changing
    it (e.g. to the client's email) needs no restart.
    """
    value = live_env("NOTIFY_EMAIL_TO") or settings.NOTIFY_EMAIL_TO or ""
    return _clean_recipients(value.split(","))


async def lead_recipients() -> list[str]:
    """NOTIFY_EMAIL_TO, or every active admin."""

    if configured_recipients():
        return configured_recipients()

    def operation():
        rows = (
            get_supabase()
            .table("admin_users")
            .select("email")
            .eq("is_active", True)
            .execute()
            .data
            or []
        )
        return [row.get("email") for row in rows]

    return _clean_recipients(await _run(operation))


# --------------------------------------------------
# QUEUEING
# --------------------------------------------------

async def queue_email(
    redis: ArqRedis,
    kind: str,
    dedupe_key: str,
    recipients: list[str],
    payload: dict | None = None,
) -> str | None:
    """
    Record an email once and queue its sending job.

    Returns the notification ID when it was newly recorded, None when it
    already existed or email is not configured.
    """

    if not emails_enabled():
        logger.info("Email skipped (Resend not configured) | kind=%s", kind)
        return None

    recipients = _clean_recipients(recipients)

    if not recipients:
        logger.warning("Email skipped (no recipients) | kind=%s", kind)
        return None

    def operation():
        client = get_supabase()

        inserted = (
            client.table("email_notifications")
            .upsert(
                {
                    "kind": kind,
                    "dedupe_key": dedupe_key,
                    "recipients": recipients,
                    "payload": payload or {},
                },
                on_conflict="dedupe_key",
                ignore_duplicates=True,
            )
            .execute()
            .data
        )

        if inserted:
            return inserted[0], True

        existing = (
            client.table("email_notifications")
            .select("id, status")
            .eq("dedupe_key", dedupe_key)
            .limit(1)
            .execute()
            .data
        )
        return (existing[0] if existing else None), False

    row, created = await _run(operation)

    if not row:
        return None

    # Pending: newly recorded, or recorded earlier but its job was lost
    # (e.g. Redis was down). The job ID stops a second copy in the queue.
    if row.get("status") == "pending":
        await redis.enqueue_job(
            EMAIL_JOB_NAME,
            row["id"],
            _job_id=f"email:{row['id']}",
        )

    if created:
        logger.info("Email queued | kind=%s | key=%s", kind, dedupe_key)

    return row["id"] if created else None


async def notify_admin_login(
    redis: ArqRedis,
    admin: dict,
    session_id: str | None = None,
    ip: str | None = None,
    user_agent: str | None = None,
    event: str = "login",
) -> str | None:
    """
    One email per sign-in (event="login") and per sign-out
    (event="logout"). Keyed by the Supabase session, so page refreshes
    and token refreshes of the same session never send it twice.
    Sign-outs are stored with kind "login" and payload.event "logout".
    """

    if not admin.get("email") or event not in ("login", "logout"):
        return None

    now = datetime.now(timezone.utc)
    session = session_id or local_day(now)

    return await queue_email(
        redis,
        kind="login",
        dedupe_key=f"{event}:{admin['id']}:{session}",
        # NOTIFY_EMAIL_TO when set, otherwise the admin who logged in.
        recipients=configured_recipients() or [admin["email"]],
        payload={
            "event": event,
            "email": admin["email"],
            "at": now.isoformat(),
            "ip": (ip or "")[:64],
            "user_agent": (user_agent or "")[:200],
        },
    )


async def notify_new_lead(redis: ArqRedis, lead: dict) -> None:
    """First lead of the day, and the unviewed-leads counter."""

    recipients = await lead_recipients()

    await queue_email(
        redis,
        kind="first_lead",
        dedupe_key=f"first_lead:{local_day()}",
        recipients=recipients,
        payload={"lead_id": lead["id"]},
    )

    def count():
        rows = (
            get_supabase()
            .rpc("count_new_lead", {"p_lead_id": lead["id"]})
            .execute()
            .data
            or []
        )
        return rows[0] if rows else None

    result = await _run(count)

    if not result or not result.get("counted"):
        return

    waiting = int(result["unviewed_count"])

    if waiting >= settings.UNVIEWED_LEADS_THRESHOLD:
        await queue_email(
            redis,
            kind="unviewed_leads",
            dedupe_key=f"unviewed:{result['epoch']}:{waiting}",
            recipients=recipients,
            payload={"count": waiting, "epoch": result["epoch"]},
        )


async def mark_leads_viewed(admin_id: str) -> int:
    """Dashboard opened: reset the counter. Returns how many were waiting."""

    def operation():
        rows = (
            get_supabase()
            .rpc("mark_leads_viewed", {"p_admin": admin_id})
            .execute()
            .data
            or []
        )
        return int(rows[0]["previous_count"] or 0) if rows else 0

    return await _run(operation)


async def unviewed_lead_count() -> int | None:
    """New leads since the dashboard was last opened, or None if unknown."""

    def operation():
        rows = (
            get_supabase()
            .table("notification_state")
            .select("unviewed_count")
            .eq("id", 1)
            .limit(1)
            .execute()
            .data
            or []
        )
        return int(rows[0]["unviewed_count"]) if rows else 0

    try:
        return await _run(operation)
    except Exception:
        logger.warning("Unviewed lead count unavailable", exc_info=True)
        return None


# --------------------------------------------------
# EMAIL CONTENT
# --------------------------------------------------

def _customer_name(customer: dict | None) -> str:
    customer = customer or {}
    return (
        customer.get("name")
        or customer.get("whatsapp_profile_name")
        or "WhatsApp customer"
    )


def _masked_phone(phone: str | None) -> str:
    digits = "".join(ch for ch in (phone or "") if ch.isdigit())
    return f"•••• {digits[-4:]}" if len(digits) >= 4 else ""


def _product(lead: dict) -> str:
    parts = [lead.get("interested_product"), lead.get("product_model")]
    text = " ".join(str(part) for part in parts if part)
    return text or "Product enquiry"


def _layout(title: str, intro: str, rows_html: str, button_text: str, link: str) -> str:
    return f"""<!doctype html>
<html><body style="margin:0;background:#f6f6f7;font-family:Arial,Helvetica,sans-serif;color:#1f2937">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="padding:24px 12px">
<tr><td align="center">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:520px;background:#ffffff;border-radius:12px;overflow:hidden;border:1px solid #ececec">
<tr><td style="background:#f97316;color:#ffffff;padding:16px 24px;font-size:16px;font-weight:bold">{html.escape(BRAND)}</td></tr>
<tr><td style="padding:24px">
<h1 style="margin:0 0 8px;font-size:20px">{html.escape(title)}</h1>
<p style="margin:0 0 16px;font-size:14px;line-height:1.5;color:#4b5563">{intro}</p>
{rows_html}
<p style="margin:24px 0 0"><a href="{html.escape(link)}" style="display:inline-block;background:#f97316;color:#ffffff;text-decoration:none;padding:10px 18px;border-radius:8px;font-weight:bold;font-size:14px">{html.escape(button_text)}</a></p>
</td></tr>
</table>
<p style="font-size:12px;color:#9ca3af;margin:16px 0 0">Automatic notification from {html.escape(BRAND)}.</p>
</td></tr></table>
</body></html>"""


def _lead_rows(leads: list[dict]) -> str:
    items = []

    for lead in leads:
        name = html.escape(_customer_name(lead.get("customers")))
        product = html.escape(_product(lead))
        phone = html.escape(_masked_phone((lead.get("customers") or {}).get("phone_e164")))
        score = int(lead.get("intent_score") or 0)
        items.append(
            '<tr><td style="padding:10px 0;border-top:1px solid #f0f0f0;font-size:14px">'
            f"<strong>{name}</strong> <span style=\"color:#9ca3af\">{phone}</span><br>"
            f'<span style="color:#6b7280">{product} · score {score}</span></td></tr>'
        )

    return (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0">'
        + "".join(items)
        + "</table>"
    )


def _lead_text(leads: list[dict]) -> str:
    return "\n".join(
        f"- {_customer_name(lead.get('customers'))} "
        f"{_masked_phone((lead.get('customers') or {}).get('phone_e164'))}: "
        f"{_product(lead)} (score {int(lead.get('intent_score') or 0)})"
        for lead in leads
    )


_LEAD_FIELDS = (
    "id, interested_product, product_model, intent_score, created_at, "
    "customers(name, whatsapp_profile_name, phone_e164)"
)


def render_email(kind: str, payload: dict) -> dict:
    """Subject, HTML and text for one notification (runs in a thread)."""

    dashboard = settings.DASHBOARD_URL.rstrip("/")
    client = get_supabase()

    if kind == "login":
        when = _local_time(payload["at"])
        email = payload.get("email") or "An admin"
        device = payload.get("user_agent") or "Unknown device"
        logout = payload.get("event") == "logout"
        action = "signed out of" if logout else "signed in to"
        intro = (
            f"<strong>{html.escape(email)}</strong> {action} the CRM "
            f"dashboard on {html.escape(when)}."
        )
        rows = (
            '<p style="margin:0;font-size:13px;color:#6b7280">'
            f"Device: {html.escape(device)}"
            + (f"<br>IP: {html.escape(payload['ip'])}" if payload.get("ip") else "")
            + "</p><p style=\"margin:12px 0 0;font-size:13px;color:#6b7280\">"
            "If this was not you, change your password right away.</p>"
        )
        title = "Signed out" if logout else "New login"
        return {
            "subject": (
                f"Signed out of {BRAND}" if logout else f"New login to {BRAND}"
            ),
            "html": _layout(title, intro, rows, "Open dashboard", dashboard),
            "text": (
                f"{email} {action} the {BRAND} dashboard on {when}.\n"
                f"Device: {device}\n"
                "If this was not you, change your password right away.\n"
                f"{dashboard}"
            ),
        }

    if kind == "first_lead":
        leads = (
            client.table("leads")
            .select(_LEAD_FIELDS)
            .eq("id", payload["lead_id"])
            .limit(1)
            .execute()
            .data
            or []
        )
        name = _customer_name(leads[0].get("customers")) if leads else "A customer"
        link = f"{dashboard}/leads/{payload['lead_id']}"
        return {
            "subject": f"First lead today: {name}",
            "html": _layout(
                "Today's first lead",
                "A new customer enquiry came in on WhatsApp.",
                _lead_rows(leads),
                "Open lead",
                link,
            ),
            "text": f"Today's first lead on WhatsApp:\n{_lead_text(leads)}\n{link}",
        }

    if kind == "unviewed_leads":
        count = int(payload["count"])
        state = (
            client.table("notification_state")
            .select("last_viewed_at")
            .eq("id", 1)
            .limit(1)
            .execute()
            .data
            or [{}]
        )[0]
        query = client.table("leads").select(_LEAD_FIELDS)
        if state.get("last_viewed_at"):
            query = query.gt("created_at", state["last_viewed_at"])
        leads = (
            query.order("created_at", desc=True).limit(LIST_LIMIT).execute().data or []
        )
        more = max(count - len(leads), 0)
        intro = (
            f"<strong>{count} new leads</strong> are waiting since the "
            "dashboard was last opened."
        )
        footer = (
            f'<p style="margin:12px 0 0;font-size:13px;color:#6b7280">and {more} more</p>'
            if more else ""
        )
        return {
            "subject": f"{count} new leads are waiting",
            "html": _layout(
                f"{count} new leads waiting",
                intro,
                _lead_rows(leads) + footer,
                "Open dashboard",
                f"{dashboard}/leads",
            ),
            "text": (
                f"{count} new leads are waiting since the dashboard was last opened.\n"
                f"{_lead_text(leads)}\n"
                + (f"and {more} more\n" if more else "")
                + f"{dashboard}/leads"
            ),
        }

    raise ValueError(f"Unknown email kind: {kind}")


# --------------------------------------------------
# ARQ JOB
# --------------------------------------------------

def _retry_delay(job_try: int) -> int:
    """5 s, 10 s, 20 s, 40 s... at most 5 minutes."""
    return min(5 * 2 ** (job_try - 1), 300)


def _update(notification_id: str, values: dict) -> None:
    values["updated_at"] = datetime.now(timezone.utc).isoformat()
    (
        get_supabase()
        .table("email_notifications")
        .update(values)
        .eq("id", notification_id)
        .execute()
    )


async def post_to_resend(idempotency_key: str, body: dict) -> httpx.Response:
    async with httpx.AsyncClient(timeout=20) as client:
        return await client.post(
            RESEND_URL,
            headers={
                "Authorization": f"Bearer {settings.RESEND_API_KEY.get_secret_value()}",
                "Idempotency-Key": idempotency_key,
            },
            json=body,
        )


async def send_email_notification(ctx: dict, notification_id: str) -> dict:
    """ARQ job: send one recorded notification email."""

    job_try = ctx.get("job_try") or 1

    def load():
        rows = (
            get_supabase()
            .table("email_notifications")
            .select("*")
            .eq("id", notification_id)
            .limit(1)
            .execute()
            .data
            or []
        )
        return rows[0] if rows else None

    row = await _run(load)

    if not row or row["status"] != "pending":
        return {"status": row["status"] if row else "missing"}

    payload = dict(row.get("payload") or {})

    # The dashboard was opened after this was queued: nothing to report.
    if row["kind"] == "unviewed_leads" and "rendered" not in payload:
        if await _current_epoch() != payload.get("epoch"):
            await _run(lambda: _update(notification_id, {"status": "skipped"}))
            logger.info("Email skipped, dashboard already opened | key=%s", row["dedupe_key"])
            return {"status": "skipped"}

    # Rendered once and saved, so every retry sends identical content
    # (Resend rejects a reused idempotency key with a different body).
    if "rendered" not in payload:
        payload["rendered"] = await _run(lambda: render_email(row["kind"], payload))
        await _run(lambda: _update(notification_id, {"payload": payload}))

    email = payload["rendered"]
    attempts = int(row.get("attempts") or 0) + 1

    try:
        response = await post_to_resend(
            idempotency_key=row["dedupe_key"],
            body={
                "from": settings.EMAIL_FROM,
                "to": row["recipients"],
                "subject": email["subject"],
                "html": email["html"],
                "text": email["text"],
            },
        )
    except httpx.TransportError as exc:
        return await _failed_try(notification_id, attempts, job_try, f"network: {exc.__class__.__name__}")

    if response.is_success:
        await _run(lambda: _update(notification_id, {
            "status": "sent",
            "attempts": attempts,
            "last_error": None,
            "provider_message_id": (response.json() or {}).get("id"),
            "sent_at": datetime.now(timezone.utc).isoformat(),
        }))
        logger.info("Email sent | kind=%s | key=%s", row["kind"], row["dedupe_key"])
        return {"status": "sent"}

    error = _resend_error(response)

    # Rate limits, server errors and a concurrent request with the same
    # key are temporary. Anything else (bad sender, invalid address) is not.
    if response.status_code in (409, 429) or response.status_code >= 500:
        return await _failed_try(notification_id, attempts, job_try, error)

    await _run(lambda: _update(notification_id, {
        "status": "failed",
        "attempts": attempts,
        "last_error": error,
    }))
    logger.error("Email failed permanently | key=%s | %s", row["dedupe_key"], error)
    return {"status": "failed"}


async def _current_epoch() -> int | None:
    def operation():
        rows = (
            get_supabase()
            .table("notification_state")
            .select("epoch")
            .eq("id", 1)
            .limit(1)
            .execute()
            .data
            or []
        )
        return rows[0]["epoch"] if rows else None

    return await _run(operation)


def _resend_error(response: httpx.Response) -> str:
    try:
        body = response.json()
        message = body.get("message") or body.get("name") or ""
    except ValueError:
        message = response.text[:200]
    return f"{response.status_code}: {message}"[:500]


async def _failed_try(notification_id: str, attempts: int, job_try: int, error: str) -> dict:
    final = job_try >= settings.EMAIL_MAX_TRIES

    await _run(lambda: _update(notification_id, {
        "status": "failed" if final else "pending",
        "attempts": attempts,
        "last_error": error,
    }))

    if final:
        logger.error("Email failed after %s tries | id=%s | %s", job_try, notification_id, error)
        return {"status": "failed"}

    logger.warning("Email send failed, retrying | id=%s | %s", notification_id, error)
    raise Retry(defer=_retry_delay(job_try))
