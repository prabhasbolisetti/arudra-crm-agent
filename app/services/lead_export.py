"""
Excel (.xlsx) export of leads for the dashboard's Download button.

Two scopes:
- "all":   every lead
- "today": leads with a customer message today (shop timezone), the
           same leads the dashboard shows under "Today"

Times are written as real Excel dates in the shop timezone
(settings.NOTIFY_TIMEZONE, Asia/Kolkata), so Excel can sort and filter
them.
"""

from datetime import datetime, time, timedelta, timezone
from io import BytesIO
from zoneinfo import ZoneInfo

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.config import settings
from app.db.supabase_client import get_supabase

SCOPES = {"all", "today"}
PAGE_SIZE = 1000

LEAD_FIELDS = (
    "id, created_at, last_message_at, interested_product, product_model, "
    "budget, intent_score, status, source, call_done_at"
)
CUSTOMER_FIELDS = "name, whatsapp_profile_name, phone_e164"
OFFERS_FIELDS = ", offers_opt_in, offers_asked_at"

# (header, width)
COLUMNS = [
    ("S.No", 6),
    ("First contact", 18),
    ("Last message", 18),
    ("Customer name", 22),
    ("WhatsApp name", 20),
    ("Phone", 16),
    ("Interested in", 30),
    ("Budget (₹)", 12),
    ("Intent score", 12),
    ("Level", 8),
    ("Status", 13),
    ("Call done", 10),
    ("Called at", 18),
    ("Offers", 16),
    ("Source", 11),
]

DATE_FORMAT = "dd-mmm-yyyy hh:mm AM/PM"
HEADER_FILL = PatternFill("solid", start_color="1F2937")
TITLE_FONT = Font(bold=True, size=14)


def shop_zone() -> ZoneInfo:
    return ZoneInfo(settings.NOTIFY_TIMEZONE)


def today_range(now: datetime | None = None) -> tuple[datetime, datetime]:
    """Start and end of today in the shop timezone, as UTC datetimes."""

    zone = shop_zone()
    local = (now or datetime.now(timezone.utc)).astimezone(zone)
    start = datetime.combine(local.date(), time.min, tzinfo=zone)
    return start.astimezone(timezone.utc), (start + timedelta(days=1)).astimezone(timezone.utc)


def fetch_leads(scope: str, now: datetime | None = None) -> list[dict]:
    """Leads with customer details, newest activity first (all pages)."""

    client = get_supabase()
    start, end = today_range(now) if scope == "today" else (None, None)

    def run(customer_fields: str) -> list[dict]:
        rows: list[dict] = []
        offset = 0

        while True:
            query = (
                client.table("leads")
                .select(f"{LEAD_FIELDS}, customers({customer_fields})")
                .order("last_message_at", desc=True, nullsfirst=False)
                .order("created_at", desc=True)
            )
            if start:
                query = query.gte("last_message_at", start.isoformat()).lt(
                    "last_message_at", end.isoformat()
                )

            page = query.range(offset, offset + PAGE_SIZE - 1).execute().data or []
            rows.extend(page)

            if len(page) < PAGE_SIZE:
                return rows
            offset += PAGE_SIZE

    try:
        return run(CUSTOMER_FIELDS + OFFERS_FIELDS)
    except Exception as exc:
        # Offers migration not run yet: export without that column's data.
        if "offers_" not in str(exc):
            raise
        return run(CUSTOMER_FIELDS)


def _local(value) -> datetime | None:
    """A database timestamp as a timezone-free shop-time datetime for Excel."""

    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(shop_zone()).replace(tzinfo=None)


def level(score) -> str:
    """Same levels as the dashboard and lead scoring."""

    score = score or 0
    if score >= 60:
        return "Hot"
    if score >= 30:
        return "Warm"
    return "Cold"


def offers_label(customer: dict) -> str:
    if customer.get("offers_opt_in") is True:
        return "Wants offers"
    if customer.get("offers_opt_in") is False:
        return "No offers"
    if customer.get("offers_asked_at"):
        return "Asked, no answer"
    return "Not asked"


def lead_row(number: int, lead: dict) -> list:
    customer = lead.get("customers") or {}
    return [
        number,
        _local(lead.get("created_at")),
        _local(lead.get("last_message_at")),
        customer.get("name") or "",
        customer.get("whatsapp_profile_name") or "",
        customer.get("phone_e164") or "",
        lead.get("product_model") or lead.get("interested_product") or "",
        lead.get("budget"),
        lead.get("intent_score") or 0,
        level(lead.get("intent_score")),
        (lead.get("status") or "").replace("_", " ").title(),
        "Yes" if lead.get("call_done_at") else "No",
        _local(lead.get("call_done_at")),
        offers_label(customer),
        (lead.get("source") or "").title(),
    ]


def build_workbook(leads: list[dict], scope: str, now: datetime | None = None) -> bytes:
    """The .xlsx file: a title line, then one row per lead."""

    exported = (now or datetime.now(timezone.utc)).astimezone(shop_zone())
    title = "Today's leads" if scope == "today" else "All leads"

    book = Workbook()
    sheet = book.active
    sheet.title = title

    sheet["A1"] = f"Arudra Mobiles · {title}"
    sheet["A1"].font = TITLE_FONT
    sheet["A2"] = (
        f"Exported {exported.strftime('%d %b %Y, %I:%M %p')} · "
        f"{len(leads)} lead{'s' if len(leads) != 1 else ''}"
    )
    sheet["A2"].font = Font(italic=True, color="6B7280")

    header_row = 4
    for column, (name, width) in enumerate(COLUMNS, start=1):
        cell = sheet.cell(row=header_row, column=column, value=name)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(vertical="center")
        sheet.column_dimensions[get_column_letter(column)].width = width

    date_columns = {2, 3, 13}
    for number, lead in enumerate(leads, start=1):
        row = header_row + number
        for column, value in enumerate(lead_row(number, lead), start=1):
            cell = sheet.cell(row=row, column=column, value=value)
            if isinstance(value, str):
                # Customer text is data, never a formula ("=..." stays text).
                cell.data_type = "s"
            if column in date_columns and value:
                cell.number_format = DATE_FORMAT
            if column == 8 and value is not None:
                cell.number_format = "#,##0"

    sheet.freeze_panes = sheet.cell(row=header_row + 1, column=1)
    last_row = header_row + max(len(leads), 1)
    sheet.auto_filter.ref = f"A{header_row}:{get_column_letter(len(COLUMNS))}{last_row}"

    buffer = BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def file_name(scope: str, now: datetime | None = None) -> str:
    day = (now or datetime.now(timezone.utc)).astimezone(shop_zone()).strftime("%Y-%m-%d")
    return f"arudra-leads-{scope}-{day}.xlsx"
