
import asyncio
import base64
import hashlib
import json
import logging
import time
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.db.supabase_client import get_supabase
from app.services import lead_export
from app.services.email_notifications import (
    mark_leads_viewed,
    notify_admin_login,
    unviewed_lead_count,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/admin",
    tags=["Admin CRM"],
)

security = HTTPBearer()

LEAD_STATUSES = {
    "new",
    "interested",
    "negotiating",
    "converted",
    "lost",
}

HIGH_INTENT_SCORE = 80

CUSTOMER_FIELDS = "customers(id, name, whatsapp_profile_name, phone_e164)"

FOLLOWUP_STATUSES = {
    "pending",
    "completed",
    "cancelled",
}


async def _run(operation):
    return await asyncio.to_thread(operation)


def _parse_timezone_datetime(value):
    try:
        parsed = datetime.fromisoformat(
            str(value).replace("Z", "+00:00")
        )
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=400,
            detail="Invalid datetime. Use ISO format with timezone.",
        )

    if parsed.tzinfo is None:
        raise HTTPException(
            status_code=400,
            detail="Datetime must include a timezone.",
        )

    return parsed


def _safe_search_value(value: str) -> str:
    # Prevent user input from breaking PostgREST filter expressions.
    return (
        value.strip()
        .replace(",", " ")
        .replace("(", " ")
        .replace(")", " ")
    )


# Verified tokens, so each dashboard request skips two Supabase calls.
ADMIN_CACHE_SECONDS = 60
ADMIN_CACHE_MAX = 500
_admin_cache: dict[str, tuple[float, dict]] = {}


def _cached_admin(key: str) -> dict | None:
    entry = _admin_cache.get(key)

    if entry and entry[0] > time.monotonic():
        return entry[1]

    _admin_cache.pop(key, None)
    return None


def _remember_admin(key: str, admin: dict) -> None:
    if len(_admin_cache) >= ADMIN_CACHE_MAX:
        _admin_cache.clear()

    _admin_cache[key] = (time.monotonic() + ADMIN_CACHE_SECONDS, admin)


async def require_admin(
    credentials: HTTPAuthorizationCredentials = Depends(security),
):
    """Validate Supabase access token and active admin membership."""

    token = credentials.credentials
    cache_key = hashlib.sha256(token.encode()).hexdigest()

    cached = _cached_admin(cache_key)
    if cached:
        return cached

    def operation():
        client = get_supabase()

        try:
            auth_response = client.auth.get_user(token)
            user = auth_response.user
        except Exception:
            logger.warning("Admin authentication failed")
            raise HTTPException(
                status_code=401,
                detail="Invalid or expired authentication token",
            )

        if not user:
            raise HTTPException(
                status_code=401,
                detail="Unauthenticated",
            )

        result = (
            client.table("admin_users")
            .select("id, email, role, is_active")
            .eq("id", user.id)
            .limit(1)
            .execute()
        )

        if not result.data:
            raise HTTPException(
                status_code=403,
                detail="Admin access required",
            )

        admin = result.data[0]

        if not admin.get("is_active"):
            raise HTTPException(
                status_code=403,
                detail="Admin account is inactive",
            )

        return {
            "id": user.id,
            "email": admin.get("email"),
            "role": admin.get("role"),
        }

    admin = await _run(operation)
    _remember_admin(cache_key, admin)
    return admin


@router.get("/me")
async def get_admin_profile(admin=Depends(require_admin)):
    return {"admin": admin}


@router.get("/dashboard")
async def get_dashboard_summary(admin=Depends(require_admin)):
    """Return dashboard totals using database-side counts."""

    def count(table, column=None, value=None, minimum=None):
        def operation():
            query = (
                get_supabase()
                .table(table)
                .select("id", count="exact", head=True)
            )

            if column and value is not None:
                query = query.eq(column, value)

            if column and minimum is not None:
                query = query.gte(column, minimum)

            return query.execute().count or 0

        return _run(operation)

    # The five counts run at the same time, not one after another.
    total, new, high_intent, pending_followups, converted = (
        await asyncio.gather(
            count("leads"),
            count("leads", "status", "new"),
            count("leads", "intent_score", minimum=HIGH_INTENT_SCORE),
            count("followups", "status", "pending"),
            count("leads", "status", "converted"),
        )
    )

    return {
        "total_leads": total,
        "new_leads": new,
        "high_intent_leads": high_intent,
        "pending_followups": pending_followups,
        "converted_leads": converted,
    }


@router.get("/leads")
async def get_leads(
    search: Optional[str] = Query(default=None, max_length=100),
    status: Optional[str] = Query(default=None),
    product: Optional[str] = Query(default=None, max_length=100),
    min_intent: Optional[int] = Query(default=None, ge=0, le=100),
    call_done: Optional[bool] = Query(default=None),
    date_from: Optional[str] = Query(default=None),
    date_to: Optional[str] = Query(default=None),
    sort: str = Query(default="newest"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin=Depends(require_admin),
):
    """Return filtered leads with customer details and correct pagination."""

    if sort not in {"newest", "oldest", "intent", "called"}:
        raise HTTPException(
            status_code=400,
            detail="Invalid sort option",
        )

    if status and status not in LEAD_STATUSES:
        raise HTTPException(
            status_code=400,
            detail="Invalid lead status",
        )

    # Day filter (Today / Yesterday / Older), sent by the browser in its
    # own timezone. Calls are filtered by call time, leads by last message.
    start = _parse_timezone_datetime(date_from) if date_from else None
    end = _parse_timezone_datetime(date_to) if date_to else None

    def operation(call_columns: bool):
        client = get_supabase()
        filter_called = call_done if call_columns else None
        order = sort if call_columns or sort != "called" else "newest"
        date_column = "call_done_at" if order == "called" else "last_message_at"

        def base_query(count=None):
            query = (
                client.table("leads")
                .select(f"*, {CUSTOMER_FIELDS}", count=count)
            )

            if status:
                query = query.eq("status", status)

            if min_intent is not None:
                query = query.gte("intent_score", min_intent)

            # Leads page: not called yet. Calls done page: called.
            if filter_called is True:
                query = query.not_.is_("call_done_at", "null")
            elif filter_called is False:
                query = query.is_("call_done_at", "null")

            if start:
                query = query.gte(date_column, start.isoformat())
            if end:
                query = query.lt(date_column, end.isoformat())

            return query

        leads_by_id = {}

        if search:
            term = _safe_search_value(search)

            if term:
                pattern = f"%{term}%"

                # Match customer name or phone.
                customer_result = (
                    client.table("customers")
                    .select("id")
                    .or_(
                        f"name.ilike.{pattern},"
                        f"whatsapp_profile_name.ilike.{pattern},"
                        f"phone_e164.ilike.{pattern}"
                    )
                    .execute()
                )

                customer_ids = [
                    item["id"]
                    for item in (customer_result.data or [])
                ]

                # Match product or model.
                product_search_result = (
                    base_query()
                    .or_(
                        f"interested_product.ilike.{pattern},"
                        f"product_model.ilike.{pattern}"
                    )
                    .execute()
                )

                for lead in product_search_result.data or []:
                    leads_by_id[lead["id"]] = lead

                if customer_ids:
                    customer_search_result = (
                        base_query()
                        .in_("customer_id", customer_ids)
                        .execute()
                    )

                    for lead in customer_search_result.data or []:
                        leads_by_id[lead["id"]] = lead
        else:
            # Sort and page in the database: only one page is loaded.
            query = base_query(count="exact")

            if product:
                term = _safe_search_value(product)

                if term:
                    pattern = f"%{term}%"
                    query = query.or_(
                        f"interested_product.ilike.{pattern},"
                        f"product_model.ilike.{pattern}"
                    )

            if order == "intent":
                query = query.order("intent_score", desc=True, nullsfirst=False)
            elif order == "called":
                query = query.order("call_done_at", desc=True, nullsfirst=False)

            query = query.order(
                "last_message_at",
                desc=order != "oldest",
                nullsfirst=False,
            ).order("created_at", desc=order != "oldest")

            result = query.range(offset, offset + limit - 1).execute()

            return {
                "items": result.data or [],
                "count": result.count or 0,
                "limit": limit,
                "offset": offset,
                "call_tracking": call_columns,
            }

        leads = list(leads_by_id.values())

        # Apply product filter in memory when search was also supplied.
        if search and product:
            product_lower = product.lower()

            leads = [
                lead for lead in leads
                if product_lower in (
                    (lead.get("interested_product") or "")
                    + " "
                    + (lead.get("product_model") or "")
                ).lower()
            ]

        def activity(item):
            return item.get("last_message_at") or item.get("created_at") or ""

        if order == "called":
            leads.sort(
                key=lambda item: (item.get("call_done_at") or "", activity(item)),
                reverse=True,
            )
        elif order == "newest":
            leads.sort(key=activity, reverse=True)
        elif order == "oldest":
            leads.sort(key=activity)
        else:
            leads.sort(
                key=lambda item: (item.get("intent_score") or 0, activity(item)),
                reverse=True,
            )

        total_count = len(leads)
        page = leads[offset:offset + limit]

        return {
            "items": page,
            "count": total_count,
            "limit": limit,
            "offset": offset,
            "call_tracking": call_columns,
        }

    def run():
        try:
            return operation(call_columns=True)
        except Exception as exc:
            if "call_done" not in str(exc):
                raise

        # The call-done migration has not been run: show leads without
        # call tracking instead of failing.
        logger.warning(
            "leads.call_done_at missing; run "
            "supabase/migrations/20261223_lead_call_done.sql"
        )

        if call_done is True:
            return {
                "items": [], "count": 0, "limit": limit,
                "offset": offset, "call_tracking": False,
            }

        return operation(call_columns=False)

    return await _run(run)


@router.patch("/leads/{lead_id}")
async def update_lead_status(
    lead_id: str,
    payload: dict,
    admin=Depends(require_admin),
):
    """Update the status of one lead."""

    if set(payload.keys()) != {"status"}:
        raise HTTPException(
            status_code=400,
            detail="Only the status field can be updated here.",
        )

    new_status = payload.get("status")

    if new_status not in LEAD_STATUSES:
        raise HTTPException(
            status_code=400,
            detail=(
                "Invalid lead status. Allowed values: "
                "new, interested, negotiating, converted, lost."
            ),
        )

    def operation():
        client = get_supabase()

        result = (
            client.table("leads")
            .update({"status": new_status})
            .eq("id", lead_id)
            .execute()
        )

        if not result.data:
            raise HTTPException(
                status_code=404,
                detail="Lead not found",
            )

        return result.data[0]

    updated = await _run(operation)
    return {"lead": updated}


@router.patch("/leads/{lead_id}/call")
async def set_lead_call_done(
    lead_id: str,
    payload: dict,
    admin=Depends(require_admin),
):
    """Tick or untick "call done" for one lead."""

    if set(payload.keys()) != {"done"} or not isinstance(payload["done"], bool):
        raise HTTPException(
            status_code=400,
            detail='Send {"done": true} or {"done": false}.',
        )

    done = payload["done"]

    update = {
        "call_done_at": datetime.now(timezone.utc).isoformat() if done else None,
        "call_done_by": admin["id"] if done else None,
    }

    def operation():
        client = get_supabase()

        try:
            result = (
                client.table("leads")
                .update(update)
                .eq("id", lead_id)
                .execute()
            )
        except Exception as exc:
            if "call_done" in str(exc):
                logger.error("leads.call_done_at column missing")
                raise HTTPException(
                    status_code=500,
                    detail=(
                        "Call tracking is not set up in the database yet. "
                        "Run supabase/migrations/20261223_lead_call_done.sql "
                        "in the Supabase SQL editor."
                    ),
                )
            raise

        if not result.data:
            raise HTTPException(status_code=404, detail="Lead not found")

        return result.data[0]

    lead = await _run(operation)
    return {"lead": lead}


@router.post("/leads/{lead_id}/followups", status_code=201)
async def create_lead_followup(
    lead_id: str,
    payload: dict,
    admin=Depends(require_admin),
):
    """Create a pending follow-up linked to one lead and its customer."""

    allowed_fields = {"due_at", "note"}

    if not payload or not set(payload.keys()).issubset(allowed_fields):
        raise HTTPException(
            status_code=400,
            detail="Only due_at and note are accepted.",
        )

    if not payload.get("due_at"):
        raise HTTPException(
            status_code=400,
            detail="due_at is required.",
        )

    due_at = _parse_timezone_datetime(payload["due_at"])
    note = (payload.get("note") or "").strip()

    if len(note) > 1000:
        raise HTTPException(
            status_code=400,
            detail="Follow-up note cannot exceed 1000 characters.",
        )

    def operation():
        client = get_supabase()

        lead_result = (
            client.table("leads")
            .select("id, customer_id")
            .eq("id", lead_id)
            .limit(1)
            .execute()
        )

        if not lead_result.data:
            raise HTTPException(
                status_code=404,
                detail="Lead not found",
            )

        lead = lead_result.data[0]

        followup_data = {
            "lead_id": lead["id"],
            "customer_id": lead["customer_id"],
            "assigned_to": admin["id"],
            "note": note or None,
            "due_at": due_at.astimezone(timezone.utc).isoformat(),
            "status": "pending",
        }

        result = (
            client.table("followups")
            .insert(followup_data)
            .execute()
        )

        if not result.data:
            raise HTTPException(
                status_code=500,
                detail="Could not create follow-up.",
            )

        return result.data[0]

    followup = await _run(operation)
    return {"followup": followup}


XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@router.get("/leads/export")
async def export_leads(
    scope: str = Query(default="all"),
    admin=Depends(require_admin),
):
    """
    Download leads as an Excel file: scope=all (every lead) or
    scope=today (leads with a message today, shop timezone).
    """

    if scope not in lead_export.SCOPES:
        raise HTTPException(status_code=400, detail="scope must be all or today")

    def operation():
        leads = lead_export.fetch_leads(scope)
        return lead_export.build_workbook(leads, scope), len(leads)

    try:
        content, count = await _run(operation)
    except Exception:
        logger.exception("Lead export failed")
        raise HTTPException(status_code=500, detail="Could not create the Excel file")

    logger.info("Leads exported | scope=%s | rows=%s | admin=%s", scope, count, admin.get("id"))

    return Response(
        content=content,
        media_type=XLSX_TYPE,
        headers={
            "Content-Disposition": (
                f'attachment; filename="{lead_export.file_name(scope)}"'
            ),
            "Cache-Control": "no-store",
        },
    )


@router.get("/leads/{lead_id}")
async def get_lead_detail(
    lead_id: str,
    admin=Depends(require_admin),
):
    """Return a lead, customer, follow-ups and WhatsApp conversation."""

    def operation():
        client = get_supabase()

        lead_result = (
            client.table("leads")
            .select("*, customers(*)")
            .eq("id", lead_id)
            .limit(1)
            .execute()
        )

        if not lead_result.data:
            raise HTTPException(
                status_code=404,
                detail="Lead not found",
            )

        lead = lead_result.data[0]
        customer = lead.get("customers") or {}
        customer_id = lead["customer_id"]

        conversation_result = (
            client.table("conversations")
            .select("*")
            .eq("customer_id", customer_id)
            .eq("lead_id", lead_id)
            .order("started_at", desc=True)
            .limit(1)
            .execute()
        )

        conversation = (
            conversation_result.data[0]
            if conversation_result.data
            else None
        )

        messages = []

        if conversation:
            message_result = (
                client.table("messages")
                .select("*")
                .eq("conversation_id", conversation["id"])
                .order("created_at", desc=True)
                .limit(200)
                .execute()
            )
            # Newest 200, displayed oldest first.
            messages = list(reversed(message_result.data or []))

        followups_result = (
            client.table("followups")
            .select("*")
            .eq("lead_id", lead_id)
            .order("due_at", desc=False)
            .execute()
        )

        return {
            "lead": lead,
            "customer": customer,
            "conversation": conversation,
            "messages": messages,
            "followups": followups_result.data or [],
        }

    return await _run(operation)


@router.get("/followups")
async def get_followups(
    status: Optional[str] = Query(default=None),
    admin=Depends(require_admin),
):
    """Return follow-ups with customer and product information."""

    if status and status not in FOLLOWUP_STATUSES:
        raise HTTPException(
            status_code=400,
            detail="Invalid follow-up status",
        )

    def operation():
        client = get_supabase()

        query = (
            client.table("followups")
            .select(
                "*, customers(name, whatsapp_profile_name, phone_e164), "
                "leads(interested_product, product_model)"
            )
            .order("due_at", desc=False)
        )

        if status:
            query = query.eq("status", status)

        result = query.execute()

        return {
            "items": result.data or [],
            "count": len(result.data or []),
        }

    response, unviewed = await asyncio.gather(
        _run(operation),
        unviewed_lead_count(),
    )

    # New leads since the dashboard was last opened (None: not set up).
    response["unviewed_count"] = unviewed
    return response


@router.patch("/followups/{followup_id}")
async def update_followup(
    followup_id: str,
    payload: dict,
    admin=Depends(require_admin),
):
    """Complete, cancel, or reschedule an existing follow-up."""

    allowed_fields = {"status", "due_at", "note"}

    if not payload or not set(payload.keys()).issubset(allowed_fields):
        raise HTTPException(
            status_code=400,
            detail="Only status, due_at and note can be updated.",
        )

    update_data = {}

    if "status" in payload:
        status = payload["status"]

        if status not in FOLLOWUP_STATUSES:
            raise HTTPException(
                status_code=400,
                detail="Invalid follow-up status",
            )

        update_data["status"] = status
        update_data["completed_at"] = (
            datetime.now(timezone.utc).isoformat()
            if status == "completed"
            else None
        )

    if "due_at" in payload:
        due_at = _parse_timezone_datetime(payload["due_at"])
        update_data["due_at"] = (
            due_at.astimezone(timezone.utc).isoformat()
        )

    if "note" in payload:
        note = (payload["note"] or "").strip()

        if len(note) > 1000:
            raise HTTPException(
                status_code=400,
                detail="Follow-up note cannot exceed 1000 characters.",
            )

        update_data["note"] = note or None

    def operation():
        client = get_supabase()

        result = (
            client.table("followups")
            .update(update_data)
            .eq("id", followup_id)
            .execute()
        )

        if not result.data:
            raise HTTPException(
                status_code=404,
                detail="Follow-up not found",
            )

        return result.data[0]

    updated = await _run(operation)
    return {"followup": updated}


def session_id_from_token(token: str) -> str:
    """
    The Supabase session id ("session_id" claim) of an access token that
    require_admin has already verified. It stays the same across token
    refreshes, so it identifies one sign-in. Falls back to a token hash.
    """

    try:
        part = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        if claims.get("session_id"):
            return str(claims["session_id"])
    except Exception:
        pass
    return hashlib.sha256(token.encode()).hexdigest()[:32]


async def _record_session_event(request, admin, credentials, event):

    forwarded = request.headers.get("x-forwarded-for", "")
    ip = forwarded.split(",")[0].strip() or (
        request.client.host if request.client else None
    )

    try:
        queued = await notify_admin_login(
            request.app.state.redis,
            admin,
            session_id=session_id_from_token(credentials.credentials),
            ip=ip,
            user_agent=request.headers.get("user-agent"),
            event=event,
        )
    except Exception:
        logger.exception("%s notification failed", event.title())
        queued = None

    return {"email_queued": bool(queued)}


@router.post("/session/login")
async def record_admin_login(
    request: Request,
    admin=Depends(require_admin),
    credentials: HTTPAuthorizationCredentials = Depends(security),
):
    """
    Called by the dashboard after sign-in is verified. Queues one login
    email per sign-in session; page refreshes of the same session do
    nothing.
    """

    return await _record_session_event(request, admin, credentials, "login")


@router.post("/session/logout")
async def record_admin_logout(
    request: Request,
    admin=Depends(require_admin),
    credentials: HTTPAuthorizationCredentials = Depends(security),
):
    """Called by the dashboard just before sign-out: one email per session."""

    return await _record_session_event(request, admin, credentials, "logout")


@router.post("/notifications/seen")
async def mark_notifications_seen(admin=Depends(require_admin)):
    """
    The dashboard was opened: reset the unviewed-lead counter (lead
    statuses are not changed). Returns how many new leads were waiting.
    """

    try:
        waiting = await mark_leads_viewed(admin["id"])
    except Exception:
        logger.exception("Could not reset the unviewed-lead counter")
        raise HTTPException(
            status_code=503,
            detail=(
                "Lead notifications are not set up yet. Run "
                "supabase/migrations/20261224_email_notifications.sql."
            ),
        )

    return {"new_leads": waiting}


@router.get("/notifications")
async def get_latest_lead_notifications(
    limit: int = Query(default=10, ge=1, le=50),
    admin=Depends(require_admin),
):
    """Return recent leads for the dashboard notification panel."""

    def operation():
        client = get_supabase()

        result = (
            client.table("leads")
            .select(
                "id, status, interested_product, product_model, "
                "intent_score, created_at, last_message_at, "
                "customers(name, whatsapp_profile_name, phone_e164)"
            )
            .order("last_message_at", desc=True, nullsfirst=False)
            .limit(limit)
            .execute()
        )

        return {
            "items": result.data or [],
            "count": len(result.data or []),
        }

    return await _run(operation)
