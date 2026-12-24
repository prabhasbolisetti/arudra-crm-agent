from datetime import datetime, timezone
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.api import admin
from app.main import app
from app.services import lead_export

# 24 Dec 2026, 10:00 PM in India.
NOW = datetime(2026, 12, 24, 16, 30, tzinfo=timezone.utc)

LEADS = [
    {
        "id": "lead-1",
        "created_at": "2026-12-24T05:00:00+00:00",
        "last_message_at": "2026-12-24T14:09:00+00:00",
        "product_model": "Galaxy S25 FE",
        "interested_product": None,
        "budget": 60000,
        "intent_score": 91,
        "status": "interested",
        "source": "whatsapp",
        "call_done_at": "2026-12-24T15:00:00+00:00",
        "customers": {
            "name": "=HYPERLINK(\"http://evil\")",
            "whatsapp_profile_name": "Ravi",
            "phone_e164": "+919999999999",
            "offers_opt_in": True,
            "offers_asked_at": "2026-12-24T14:09:00+00:00",
        },
    },
    {
        "id": "lead-2",
        "created_at": "2026-12-20T05:00:00+00:00",
        "last_message_at": None,
        "product_model": None,
        "interested_product": "Redmi A5",
        "budget": None,
        "intent_score": 35,
        "status": "new",
        "source": "whatsapp",
        "call_done_at": None,
        "customers": {"name": None, "whatsapp_profile_name": None, "phone_e164": "+918888888888"},
    },
]


def sheet_of(data: bytes):
    return load_workbook(BytesIO(data)).active


def test_today_range_is_the_shop_day_in_utc():
    start, end = lead_export.today_range(NOW)
    # Midnight India time = 18:30 UTC the day before.
    assert start == datetime(2026, 12, 23, 18, 30, tzinfo=timezone.utc)
    assert end == datetime(2026, 12, 24, 18, 30, tzinfo=timezone.utc)


def test_workbook_has_title_headers_and_rows():
    sheet = sheet_of(lead_export.build_workbook(LEADS, "today", NOW))

    assert sheet.title == "Today's leads"
    assert sheet["A1"].value == "Arudra Mobiles · Today's leads"
    assert sheet["A2"].value.startswith("Exported 24 Dec 2026, 10:00 PM · 2 leads")
    assert [c.value for c in sheet[4]][:4] == ["S.No", "First contact", "Last message", "Customer name"]
    assert sheet.freeze_panes == "A5"

    first = [c.value for c in sheet[5]]
    assert first[0] == 1
    # Times are shown in India time.
    assert first[1] == datetime(2026, 12, 24, 10, 30)
    assert first[2] == datetime(2026, 12, 24, 19, 39)
    assert first[5] == "+919999999999"
    assert first[6:12] == ["Galaxy S25 FE", 60000, 91, "Hot", "Interested", "Yes"]
    assert first[12] == datetime(2026, 12, 24, 20, 30)
    assert first[13] == "Wants offers"

    second = [c.value for c in sheet[6]]
    assert second[6] == "Redmi A5"
    assert second[9] == "Warm"
    assert second[11] == "No"
    assert second[13] == "Not asked"


def test_customer_text_is_never_a_formula():
    sheet = sheet_of(lead_export.build_workbook(LEADS, "all", NOW))
    cell = sheet["D5"]
    assert cell.data_type == "s"
    assert cell.value.startswith("=HYPERLINK")


def test_empty_export_still_has_headers():
    sheet = sheet_of(lead_export.build_workbook([], "all", NOW))
    assert sheet["A2"].value.endswith("· 0 leads")
    assert sheet["A4"].value == "S.No"
    assert sheet["A5"].value is None


def test_file_name_has_scope_and_date():
    assert lead_export.file_name("today", NOW) == "arudra-leads-today-2026-12-24.xlsx"


@pytest.fixture
def signed_in():
    app.dependency_overrides[admin.require_admin] = lambda: {"id": "admin-1"}
    yield
    app.dependency_overrides.clear()


def test_export_endpoint_returns_excel_file(signed_in, monkeypatch):
    asked = []

    def fetch(scope):
        asked.append(scope)
        return LEADS

    monkeypatch.setattr(lead_export, "fetch_leads", fetch)

    response = TestClient(app).get("/api/v1/admin/leads/export?scope=today")

    assert response.status_code == 200
    assert asked == ["today"]
    assert response.headers["content-type"] == admin.XLSX_TYPE
    assert 'filename="arudra-leads-today-' in response.headers["content-disposition"]
    assert sheet_of(response.content)["A2"].value.endswith("· 2 leads")


def test_export_rejects_unknown_scope(signed_in):
    response = TestClient(app).get("/api/v1/admin/leads/export?scope=week")
    assert response.status_code == 400


def test_export_needs_admin_login():
    response = TestClient(app).get("/api/v1/admin/leads/export")
    assert response.status_code in (401, 403)
