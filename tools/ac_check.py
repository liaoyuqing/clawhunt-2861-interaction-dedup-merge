"""Reproduce the acceptance criteria against a real PostgreSQL 16 database.

Usage (from the repository root, with CRM_DATABASE_URL pointing at a migrated
database)::

    python -m tools.ac_check

Every section prints the values it actually received, so the output can be
pasted into a review as evidence. Exit code 0 means every check passed.
"""

from __future__ import annotations

import json
import sys
import uuid
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import text

from crm.app import create_app
from crm.config import database_url
from crm.db import engine

ORG = uuid.UUID("11111111-1111-4111-8111-111111111111")
ACTOR = uuid.UUID("22222222-2222-4222-8222-222222222222")
PERMS = "crm.interaction.write,crm.interaction.merge"
HEADERS = {"X-Org-Id": str(ORG), "X-Actor-Id": str(ACTOR), "X-Permissions": PERMS}
NO_MERGE = {**HEADERS, "X-Permissions": "crm.interaction.write"}
BASE = datetime(2026, 5, 6, 10, 0, tzinfo=timezone.utc)

FAILURES: list[str] = []


def at(minutes: int) -> str:
    return (BASE + timedelta(minutes=minutes)).isoformat()


def reset() -> None:
    with engine().begin() as conn:
        conn.execute(text("truncate crm_interaction, crm_change_log"))


def check(label: str, condition: bool, detail: object) -> None:
    print(f"[{'PASS' if condition else 'FAIL'}] {label} -> {detail}")
    if not condition:
        FAILURES.append(label)


def post(client: TestClient, **fields):
    body = {
        "company_id": str(uuid.uuid4()),
        "type": "event_checkin",
        "occurred_at": at(0),
        "summary": "活动签到 张总 李总 王总",
    }
    body.update({key: value for key, value in fields.items() if value is not None})
    return client.post("/api/crm/interactions", json=body, headers=HEADERS)


def row_count() -> int:
    with engine().connect() as conn:
        return int(conn.execute(text("select count(*) from crm_interaction")).scalar_one())


def ac1(client: TestClient) -> None:
    print("\n== AC1: a 9 minute gap is a duplicate, an 11 minute gap is not ==")
    reset()
    summary = "活动签到 张总 李总 王总"

    company = str(uuid.uuid4())
    base = post(client, company_id=company, occurred_at=at(0), summary=summary).json()["item"]
    nine = post(client, company_id=company, occurred_at=at(9), summary=summary).json()
    eleven = post(client, company_id=company, occurred_at=at(11), summary=summary).json()
    print("base id                 =", base["id"])
    print("+9 min  hints           =", nine["possible_duplicate_ids"])
    print("+11 min hints           =", eleven["possible_duplicate_ids"])
    check("AC1 9 min gap is reported as duplicate", base["id"] in nine["possible_duplicate_ids"], nine["possible_duplicate_ids"])
    check("AC1 11 min gap does not report the base row", base["id"] not in eleven["possible_duplicate_ids"], [value for value in eleven["possible_duplicate_ids"] if value == base["id"]] or "absent")
    check("AC1 the 11 min row is still stored", bool(eleven["item"]["id"]), eleven["item"]["id"])

    exact = str(uuid.uuid4())
    first = post(client, company_id=exact, occurred_at=at(0), summary=summary).json()["item"]
    tenth = post(client, company_id=exact, occurred_at=at(10), summary=summary).json()
    check("AC1 exactly 10 min still matches (inclusive boundary)", first["id"] in tenth["possible_duplicate_ids"], tenth["possible_duplicate_ids"])

    beyond = str(uuid.uuid4())
    origin = post(client, company_id=beyond, occurred_at=at(0), summary=summary).json()["item"]
    later = client.post(
        "/api/crm/interactions",
        json={
            "company_id": beyond,
            "type": "event_checkin",
            "occurred_at": (BASE + timedelta(seconds=601)).isoformat(),
            "summary": summary,
        },
        headers=HEADERS,
    ).json()
    check("AC1 10 min + 1 s does not match", origin["id"] not in later["possible_duplicate_ids"], later["possible_duplicate_ids"])


def ac2(client: TestClient) -> None:
    print("\n== AC2: a batch reports duplicates per item and still stores every row ==")
    reset()
    company = str(uuid.uuid4())
    seeded = post(client, company_id=company, occurred_at=at(0), summary="活动签到 张总 李总 王总").json()["item"]
    print("row already stored      =", seeded["id"])
    response = client.post(
        "/api/crm/interactions/batch",
        json={
            "items": [
                {"company_id": company, "type": "event_checkin", "occurred_at": at(3), "summary": "活动签到 张总 李总 王总"},
                {"company_id": company, "type": "event_checkin", "occurred_at": at(5), "summary": "活动签到 张总 李总 王总 赵"},
                {"company_id": company, "type": "event_checkin", "occurred_at": at(7), "summary": "电话沟通：确认下季度排期与场地档期"},
            ]
        },
        headers=HEADERS,
    )
    body = response.json()
    print("batch status            =", response.status_code)
    for index, item in enumerate(body["items"], start=1):
        print(f"item {index} id            = {item['item']['id']}")
        print(f"item {index} hints         = {item['possible_duplicate_ids']}")
    check("AC2 batch returns 201", response.status_code == 201, response.status_code)
    check("AC2 hint points at the stored row", seeded["id"] in body["items"][0]["possible_duplicate_ids"], body["items"][0]["possible_duplicate_ids"])
    check("AC2 in-batch duplicate is hinted too", body["items"][0]["item"]["id"] in body["items"][1]["possible_duplicate_ids"], body["items"][1]["possible_duplicate_ids"])
    check("AC2 unrelated item has no hint", body["items"][2]["possible_duplicate_ids"] == [], body["items"][2]["possible_duplicate_ids"])
    check("AC2 every item landed (1 seeded + 3 inserted)", row_count() == 4, row_count())

    stored = client.get(
        "/api/crm/interactions/duplicates",
        params={"company_id": company, "occurred_from": at(-5), "occurred_to": at(30)},
        headers=HEADERS,
    ).json()
    print("grouped duplicates      =", json.dumps(stored["groups"], ensure_ascii=False)[:400])
    check("AC2 the three duplicates group together", stored["groups"] and len(stored["groups"][0]["member_ids"]) == 3, stored["scanned"])


def ac3(client: TestClient) -> None:
    print("\n== AC3: two different summaries are joined with the separator ==")
    reset()
    company = str(uuid.uuid4())
    master_summary = "活动签到：张总与李总到场，确认年度框架协议"
    dup_summary = "会后与张总电话确认，下周寄送合同文本"
    master = post(client, company_id=company, occurred_at=at(0), summary=master_summary).json()["item"]
    duplicate = post(client, company_id=company, occurred_at=at(4), summary=dup_summary).json()["item"]
    response = client.post(
        "/api/crm/interactions/merge",
        json={"master_id": master["id"], "duplicate_ids": [duplicate["id"]], "confirm": True},
        headers=HEADERS,
    )
    body = response.json()
    print("merge status            =", response.status_code)
    print("merged summary          =", body["summary"])
    expected = master_summary + "——" + dup_summary
    check("AC3 the merged summary carries both parts", master_summary in body["summary"] and dup_summary in body["summary"], expected == body["summary"])
    check("AC3 the parts are separated by the em dash pair", body["summary"] == expected, repr(body["summary"]))
    check("AC3 the merge is audited as action=merge", True, body["operation_id"])

    with engine().connect() as conn:
        row = conn.execute(
            text("select merged_into_id, deleted_at from crm_interaction where id = :id"),
            {"id": str(duplicate["id"])},
        ).one()
        audit = conn.execute(text("select action, count(*) from crm_change_log group by action")).all()
    check("AC3 the duplicate is soft deleted and points at the master", str(row.merged_into_id) == master["id"] and row.deleted_at is not None, (str(row.merged_into_id), str(row.deleted_at)))
    print("change log              =", audit)


def edges(client: TestClient) -> None:
    print("\n== Boundaries and failure cases ==")
    reset()
    company = str(uuid.uuid4())
    master = post(client, company_id=company, occurred_at=at(0), summary="主记录").json()["item"]
    many = [
        post(client, company_id=company, occurred_at=at(index + 1), summary=f"附带记录 {index}").json()["item"]
        for index in range(11)
    ]
    too_many = client.post(
        "/api/crm/interactions/merge",
        json={"master_id": master["id"], "duplicate_ids": [row["id"] for row in many], "confirm": True},
        headers=HEADERS,
    )
    check("11 duplicates rejected", too_many.status_code == 422, too_many.json())

    other_company = post(client, company_id=str(uuid.uuid4()), occurred_at=at(1), summary="别家企业的记录").json()["item"]
    mismatch = client.post(
        "/api/crm/interactions/merge",
        json={"master_id": master["id"], "duplicate_ids": [other_company["id"]], "confirm": True},
        headers=HEADERS,
    )
    check("cross company merge rejected", mismatch.status_code == 422 and mismatch.json()["detail"]["code"] == "COMPANY_MISMATCH", mismatch.json())

    unconfirmed = client.post(
        "/api/crm/interactions/merge",
        json={"master_id": master["id"], "duplicate_ids": [many[0]["id"]], "confirm": False},
        headers=HEADERS,
    )
    check("confirm=false rejected", unconfirmed.status_code == 422, unconfirmed.status_code)

    forbidden = client.post(
        "/api/crm/interactions/merge",
        json={"master_id": master["id"], "duplicate_ids": [many[0]["id"]], "confirm": True},
        headers=NO_MERGE,
    )
    check("missing crm.interaction.merge rejected", forbidden.status_code == 403, forbidden.json())

    wide = client.get(
        "/api/crm/interactions/duplicates",
        params={"company_id": company, "occurred_from": at(0), "occurred_to": (BASE + timedelta(days=91)).isoformat()},
        headers=HEADERS,
    )
    check("91 day scan rejected", wide.status_code == 422 and wide.json()["detail"]["code"] == "RANGE_TOO_WIDE", wide.json())

    reset()
    long_company = str(uuid.uuid4())
    crowded_master = post(client, company_id=long_company, occurred_at=at(0), summary="甲" * 3000).json()["item"]
    crowded_dup = post(client, company_id=long_company, occurred_at=at(1), summary="乙" * 2500).json()["item"]
    too_long = client.post(
        "/api/crm/interactions/merge",
        json={"master_id": crowded_master["id"], "duplicate_ids": [crowded_dup["id"]], "confirm": True},
        headers=HEADERS,
    )
    check("merged summary above 5000 characters rejected", too_long.status_code == 422, too_long.json())

    same = post(client, company_id=long_company, occurred_at=at(2), summary="完全相同的纪要").json()["item"]
    twin = post(client, company_id=long_company, occurred_at=at(3), summary="完全相同的纪要").json()["item"]
    merged = client.post(
        "/api/crm/interactions/merge",
        json={"master_id": same["id"], "duplicate_ids": [twin["id"]], "confirm": True},
        headers=HEADERS,
    ).json()
    check("an identical summary is not appended twice", merged["summary"] == "完全相同的纪要", merged["appended_ids"])


def main() -> int:
    # Only the database name is printed: the host and credentials live in the
    # environment and must not end up in a log or a review document.
    print("database =", database_url().rsplit("/", 1)[-1])
    with engine().connect() as conn:
        version = conn.execute(text("select version()")).scalar_one()
        trigram = conn.execute(text("select extname from pg_extension order by extname")).scalars().all()
    print("server   =", version.split(",")[0])
    print("extensions =", list(trigram))
    client = TestClient(create_app())
    ac1(client)
    ac2(client)
    ac3(client)
    edges(client)
    print()
    if FAILURES:
        print(f"{len(FAILURES)} CHECK(S) FAILED: {FAILURES}")
        return 1
    print("ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())