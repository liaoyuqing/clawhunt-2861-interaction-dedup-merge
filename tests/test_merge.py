"""AC3 and the merge rules around it."""

from __future__ import annotations

import uuid

from sqlalchemy import text

from tests.helpers import new_uuid, payload


def create(client, headers, **kwargs):
    response = client.post("/api/crm/interactions", json=payload(**kwargs), headers=headers)
    assert response.status_code == 201, response.text
    return response.json()["item"]


def merge(client, headers, master_id, duplicate_ids, **extra):
    body = {"master_id": master_id, "duplicate_ids": duplicate_ids, "confirm": True, **extra}
    return client.post("/api/crm/interactions/merge", json=body, headers=headers)


def test_merge_joins_two_different_summaries_with_separator(client, headers):
    company = new_uuid()
    master = create(client, headers, company_id=company, minutes=0, summary="第一段：客户到访确认年度框架")
    duplicate = create(client, headers, company_id=company, minutes=3, summary="第二段：补记付款条款与折扣")

    response = merge(client, headers, master["id"], [duplicate["id"]])
    assert response.status_code == 200, response.text
    body = response.json()

    merged = body["summary"]
    assert "第一段：客户到访确认年度框架" in merged
    assert "第二段：补记付款条款与折扣" in merged
    assert merged == "第一段：客户到访确认年度框架——第二段：补记付款条款与折扣"
    assert body["separator"] == "——"
    assert merged.count("——") == 1
    assert body["appended_ids"] == [duplicate["id"]]
    assert body["master"]["summary"] == merged


def test_merge_appends_duplicates_in_occurred_at_order(client, headers):
    company = new_uuid()
    first = create(client, headers, company_id=company, minutes=0, summary="最早的一段纪要")
    later = create(client, headers, company_id=company, minutes=20, summary="较晚的一段纪要")
    middle = create(client, headers, company_id=company, minutes=10, summary="中间的一段纪要")
    response = merge(client, headers, first["id"], [later["id"], middle["id"]])
    assert response.status_code == 200, response.text
    assert response.json()["summary"] == "最早的一段纪要——中间的一段纪要——较晚的一段纪要"


def test_near_identical_summary_is_not_appended(client, headers):
    company = new_uuid()
    master = create(client, headers, company_id=company, minutes=0, summary="活动签到：张总与李总到场")
    # Same text with a trailing comma -> similarity is far above 0.99.
    duplicate = create(client, headers, company_id=company, minutes=2, summary="活动签到：张总与李总到场，")
    response = merge(client, headers, master["id"], [duplicate["id"]])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["appended_ids"] == []
    assert body["summary"] == "活动签到：张总与李总到场"


def test_identical_summary_is_not_duplicated(client, headers):
    company = new_uuid()
    master = create(client, headers, company_id=company, minutes=0, summary="完全一致的一段纪要")
    duplicate = create(client, headers, company_id=company, minutes=5, summary="完全一致的一段纪要")
    body = merge(client, headers, master["id"], [duplicate["id"]]).json()
    assert body["summary"] == "完全一致的一段纪要"
    assert body["appended_ids"] == []


def test_merged_rows_are_soft_deleted_with_pointer(client, headers, session):
    company = new_uuid()
    master = create(client, headers, company_id=company, minutes=0, summary="主记录纪要")
    duplicate = create(client, headers, company_id=company, minutes=3, summary="被合并的纪要")
    assert merge(client, headers, master["id"], [duplicate["id"]]).status_code == 200

    row = session.execute(
        text("select merged_into_id, deleted_at, merged_at from crm_interaction where id = :id"),
        {"id": duplicate["id"]},
    ).one()
    assert str(row.merged_into_id) == master["id"]
    assert row.deleted_at is not None
    assert row.merged_at is not None

    master_row = session.execute(
        text("select deleted_at, merged_into_id from crm_interaction where id = :id"),
        {"id": master["id"]},
    ).one()
    assert master_row.deleted_at is None
    assert master_row.merged_into_id is None


def test_merge_takes_max_duration_and_fills_empty_fields(client, headers):
    company = new_uuid()
    master = create(
        client,
        headers,
        company_id=company,
        minutes=0,
        summary="主记录：初次拜访",
        duration_minutes=30,
        source="manual",
    )
    duplicate = create(
        client,
        headers,
        company_id=company,
        minutes=4,
        summary="补记：同一次拜访的续谈",
        duration_minutes=75,
        next_action="下周发送报价单",
        next_action_due="2026-05-20",
        lead_id="55555555-5555-4555-8555-555555555555",
        opportunity_id="66666666-6666-4666-8666-666666666666",
        source="event_push",
    )
    body = merge(client, headers, master["id"], [duplicate["id"]]).json()
    assert body["duration_minutes"] == 75
    assert body["next_action"] == "下周发送报价单"
    assert body["next_action_due"] == "2026-05-20"
    assert body["lead_id"] == "55555555-5555-4555-8555-555555555555"
    assert body["opportunity_id"] == "66666666-6666-4666-8666-666666666666"
    assert body["master"]["source"] == "manual"


def test_merge_keeps_master_values_when_already_set(client, headers):
    company = new_uuid()
    master = create(
        client,
        headers,
        company_id=company,
        minutes=0,
        summary="主记录纪要",
        next_action="主记录的下步动作",
        duration_minutes=90,
    )
    duplicate = create(
        client,
        headers,
        company_id=company,
        minutes=2,
        summary="被合并纪要",
        next_action="另一条下步动作",
        duration_minutes=10,
    )
    body = merge(client, headers, master["id"], [duplicate["id"]]).json()
    assert body["next_action"] == "主记录的下步动作"
    assert body["duration_minutes"] == 90


def test_cross_company_merge_is_rejected(client, headers):
    company_a = new_uuid()
    company_b = new_uuid()
    master = create(client, headers, company_id=company_a, minutes=0, summary="A 企业的纪要")
    foreign = create(client, headers, company_id=company_b, minutes=1, summary="B 企业的纪要")
    response = merge(client, headers, master["id"], [foreign["id"]])
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "COMPANY_MISMATCH"
    assert len(detail["company_ids"]) == 2


def test_merge_beyond_5000_characters_is_rejected(client, headers):
    company = new_uuid()
    master = create(client, headers, company_id=company, minutes=0, summary="甲" * 3000)
    duplicate = create(client, headers, company_id=company, minutes=2, summary="乙" * 2500)
    response = merge(client, headers, master["id"], [duplicate["id"]])
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "SUMMARY_TOO_LONG"
    assert detail["limit"] == 5000
    # 3000 + "——" (2 characters) + 2500
    assert detail["length"] == 3000 + 2 + 2500


def test_merge_requires_confirm_true(client, headers):
    company = new_uuid()
    master = create(client, headers, company_id=company, minutes=0, summary="主记录")
    duplicate = create(client, headers, company_id=company, minutes=1, summary="重复记录")
    response = client.post(
        "/api/crm/interactions/merge",
        json={"master_id": master["id"], "duplicate_ids": [duplicate["id"]], "confirm": False},
        headers=headers,
    )
    assert response.status_code == 422


def test_merge_accepts_at_most_ten_duplicates(client, headers):
    company = new_uuid()
    master = create(client, headers, company_id=company, minutes=0, summary="主记录")
    response = merge(client, headers, master["id"], [new_uuid() for _ in range(11)])
    assert response.status_code == 422
    assert "duplicate_ids" in str(response.json()["detail"]).lower() or response.status_code == 422


def test_merge_requires_the_permission_code(client, headers):
    company = new_uuid()
    master = create(client, headers, company_id=company, minutes=0, summary="主记录")
    duplicate = create(client, headers, company_id=company, minutes=1, summary="重复记录")
    response = merge(
        client,
        {**headers, "X-Permissions": "crm.interaction.write"},
        master["id"],
        [duplicate["id"]],
    )
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "PERMISSION_DENIED"


def test_already_merged_duplicate_cannot_be_merged_again(client, headers):
    company = new_uuid()
    master = create(client, headers, company_id=company, minutes=0, summary="主记录")
    duplicate = create(client, headers, company_id=company, minutes=1, summary="重复记录")
    assert merge(client, headers, master["id"], [duplicate["id"]]).status_code == 200
    again = merge(client, headers, master["id"], [duplicate["id"]])
    assert again.status_code == 404
    assert again.json()["detail"]["code"] == "DUPLICATE_NOT_FOUND"


def test_merge_writes_one_change_log_entry(client, headers, session):
    company = new_uuid()
    master = create(client, headers, company_id=company, minutes=0, summary="主记录纪要")
    duplicate = create(client, headers, company_id=company, minutes=1, summary="被合并纪要")
    body = merge(client, headers, master["id"], [duplicate["id"]], reason="现场重复录入").json()

    rows = session.execute(
        text("select action, object_type, operation_id, reason, before, after from crm_change_log"),
    ).all()
    assert len(rows) == 1
    row = rows[0]
    assert row.action == "merge"
    assert row.object_type == "crm.interaction"
    assert str(row.operation_id) == body["operation_id"]
    assert row.reason == "现场重复录入"
    assert row.before["summary"] == "主记录纪要"
    assert row.after["summary"] == "主记录纪要——被合并纪要"
    assert row.after["merged_ids"] == [duplicate["id"]]


def test_duplicate_scan_rejects_ranges_over_90_days(client, headers):
    response = client.get(
        "/api/crm/interactions/duplicates",
        params={
            "company_id": new_uuid(),
            "occurred_from": "2026-01-01T00:00:00+00:00",
            "occurred_to": "2026-05-01T00:00:00+00:00",
        },
        headers=headers,
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "RANGE_TOO_WIDE"
    assert response.json()["detail"]["limit_days"] == 90


def test_duplicate_scan_accepts_exactly_90_days(client, headers):
    response = client.get(
        "/api/crm/interactions/duplicates",
        params={
            "company_id": new_uuid(),
            "occurred_from": "2026-01-01T00:00:00+00:00",
            "occurred_to": "2026-04-01T00:00:00+00:00",
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["groups"] == []
