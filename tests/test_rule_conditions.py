"""Every condition of the rule, exercised through the HTTP API.

``test_boundary_window.py`` pins the time condition with a stand-in
similarity; here the real ``pg_trgm`` decides, so a change to any of the five
conditions shows up as a failing endpoint test.
"""

from __future__ import annotations

import uuid

from tests.helpers import new_uuid, payload


def post(client, headers, **kwargs):
    response = client.post("/api/crm/interactions", json=payload(**kwargs), headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def test_different_company_is_not_a_duplicate(client, headers):
    summary = "同一份纪要被两家企业记录"
    first = post(client, headers, company_id=new_uuid(), minutes=0, summary=summary)
    other = post(client, headers, company_id=new_uuid(), minutes=2, summary=summary)
    assert other["possible_duplicate_ids"] == []
    assert first["possible_duplicate_ids"] == []


def test_different_type_is_not_a_duplicate(client, headers):
    company = new_uuid()
    summary = "活动签到 张总 李总 王总"
    post(client, headers, company_id=company, minutes=0, summary=summary, type="event_checkin")
    other = post(client, headers, company_id=company, minutes=2, summary=summary, type="visit")
    assert other["possible_duplicate_ids"] == []


def test_different_contact_is_not_a_duplicate(client, headers):
    company = new_uuid()
    contact_a = new_uuid()
    contact_b = new_uuid()
    summary = "拜访记录：讨论年度合作"
    post(client, headers, company_id=company, minutes=0, summary=summary, contact_id=contact_a)
    other = post(client, headers, company_id=company, minutes=2, summary=summary, contact_id=contact_b)
    assert other["possible_duplicate_ids"] == []


def test_empty_contacts_on_both_rows_are_a_duplicate(client, headers):
    company = new_uuid()
    summary = "导入记录：会员企业来访登记"
    first = post(client, headers, company_id=company, minutes=0, summary=summary)
    other = post(client, headers, company_id=company, minutes=3, summary=summary)
    assert other["possible_duplicate_ids"] == [first["item"]["id"]]


def test_empty_contact_versus_set_contact_is_not_a_duplicate(client, headers):
    company = new_uuid()
    summary = "导入记录：会员企业来访登记"
    post(client, headers, company_id=company, minutes=0, summary=summary)
    other = post(client, headers, company_id=company, minutes=1, summary=summary, contact_id=new_uuid())
    assert other["possible_duplicate_ids"] == []


def test_similar_but_not_identical_summary_still_matches(client, headers):
    """0.875 similarity, i.e. above the 0.85 cut-off and below 1.0."""
    company = new_uuid()
    short = "活动签到 张总 李总 王总"
    longer = "活动签到 张总 李总 王总 赵"
    first = post(client, headers, company_id=company, minutes=0, summary=short)
    other = post(client, headers, company_id=company, minutes=1, summary=longer)
    assert other["possible_duplicate_ids"] == [first["item"]["id"]]


def test_unrelated_summary_is_not_a_duplicate(client, headers):
    company = new_uuid()
    post(client, headers, company_id=company, minutes=0, summary="活动签到 张总 李总 王总")
    other = post(
        client,
        headers,
        company_id=company,
        minutes=1,
        summary="电话沟通：确认下季度排期与场地档期",
    )
    assert other["possible_duplicate_ids"] == []


def test_duplicate_scan_groups_only_matching_pairs(client, headers):
    company = new_uuid()
    a = post(client, headers, company_id=company, minutes=0, summary="活动签到 张总 李总 王总")["item"]
    b = post(client, headers, company_id=company, minutes=3, summary="活动签到 张总 李总 王总")["item"]
    c = post(client, headers, company_id=company, minutes=6, summary="活动签到 张总 李总 王总")["item"]
    post(client, headers, company_id=company, minutes=400, summary="活动签到 张总 李总 王总")
    post(client, headers, company_id=company, minutes=5, summary="另一家企业完全不同的话题", type="call")

    body = client.get(
        "/api/crm/interactions/duplicates",
        params={
            "company_id": company,
            "occurred_from": "2026-05-06T09:00:00+00:00",
            "occurred_to": "2026-05-06T12:00:00+00:00",
        },
        headers=headers,
    ).json()
    assert len(body["groups"]) == 1
    group = body["groups"][0]
    assert group["member_ids"] == [a["id"], b["id"], c["id"]]
    assert group["span_seconds"] == 360
    assert group["type"] == "event_checkin"
    assert body["window_minutes"] == 10
    assert body["similarity_threshold"] == 0.85
    # Four rows fall inside 09:00-12:00 (the +400 minute row lands at 16:40).
    assert body["scanned"] == 4


def test_duplicate_scan_ignores_merged_rows(client, headers):
    company = new_uuid()
    a = post(client, headers, company_id=company, minutes=0, summary="主记录纪要")["item"]
    b = post(client, headers, company_id=company, minutes=2, summary="另一段纪要")["item"]
    merged = client.post(
        "/api/crm/interactions/merge",
        json={"master_id": a["id"], "duplicate_ids": [b["id"]], "confirm": True},
        headers=headers,
    )
    assert merged.status_code == 200, merged.text
    body = client.get(
        "/api/crm/interactions/duplicates",
        params={
            "company_id": company,
            "occurred_from": "2026-05-06T09:00:00+00:00",
            "occurred_to": "2026-05-06T12:00:00+00:00",
        },
        headers=headers,
    ).json()
    assert body["groups"] == []


def test_duplicate_scan_requires_company_and_range(client, headers):
    response = client.get("/api/crm/interactions/duplicates", headers=headers)
    assert response.status_code == 422


def test_occurred_at_must_carry_a_timezone(client, headers):
    body = payload(company_id=new_uuid())
    body["occurred_at"] = "2026-05-06T10:00:00"
    response = client.post("/api/crm/interactions", json=body, headers=headers)
    assert response.status_code == 422