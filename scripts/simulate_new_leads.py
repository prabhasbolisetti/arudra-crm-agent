"""
Test the email notifications with the 8 seeded demo leads.

Each demo lead goes through the same code as a real new lead
(first-lead email + unviewed counter). Real emails are sent by the
running queue worker.

    .venv/bin/python -m scripts.simulate_new_leads 5     # count 5 demo leads
    .venv/bin/python -m scripts.simulate_new_leads 1     # one more (6th)
    .venv/bin/python -m scripts.simulate_new_leads --reset

--reset makes the demo leads countable again (it only touches the demo
leads, never real ones). A lead is counted once, so without --reset a
demo lead that was already counted is skipped.
"""

import argparse
import asyncio

from app.db.supabase_client import get_supabase
from app.queue.redis import create_redis_pool
from app.services.email_notifications import notify_new_lead

DEMO_PREFIX = "aaaaaaaa-aaaa-4aaa-8aaa-"
DEMO_LEADS = [f"{DEMO_PREFIX}aaaaaaaaaaa{n}" for n in range(1, 9)]


def counted_demo_leads() -> set[str]:
    rows = (
        get_supabase()
        .table("notification_counted_leads")
        .select("lead_id")
        .in_("lead_id", DEMO_LEADS)
        .execute()
        .data
        or []
    )
    return {row["lead_id"] for row in rows}


def unviewed_count() -> int:
    rows = get_supabase().table("notification_state").select("unviewed_count").execute().data
    return rows[0]["unviewed_count"] if rows else 0


async def simulate(count: int) -> None:
    fresh = [lead for lead in DEMO_LEADS if lead not in counted_demo_leads()]

    if not fresh:
        print("All demo leads were already counted. Run with --reset first.")
        return

    redis = await create_redis_pool()

    try:
        for lead_id in fresh[:count]:
            await notify_new_lead(redis, {"id": lead_id})
            print(f"New lead counted | unviewed leads now: {unviewed_count()}")
    finally:
        await redis.aclose()

    print("Done. Watch the queue worker terminal for 'Email sent'.")


def reset() -> None:
    (
        get_supabase()
        .table("notification_counted_leads")
        .delete()
        .in_("lead_id", DEMO_LEADS)
        .execute()
    )
    print("Demo leads can be counted again.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("count", nargs="?", type=int, default=5)
    parser.add_argument("--reset", action="store_true")
    args = parser.parse_args()

    if args.reset:
        reset()
    else:
        asyncio.run(simulate(args.count))
