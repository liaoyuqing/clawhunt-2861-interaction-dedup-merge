"""AC2: a batch item that duplicates a stored row carries hints and still lands."""

from __future__ import annotations

import uuid

from tests.helpers import new_uuid, payload


def test_batch_item_duplicating_stored_row_gets_hint_and_is_saved(client, headers):
    company = new_uuid()
    first = client.post(
        "/api/crm/interactions",
        json=payload(company_id=company, minutes=0, summary="活动签到：张总到场"),
        headers=headers,
    )
    assert first.status_code == 201, first.text
    stored_id = first.json()["item"]["id"]
    assert first.json()["possible_duplicate_ids"] == []

    # Same company/type/contact, 4 minutes later, same summary -> duplicate.
    batch = client.post(
        "/api/crm/interactions/batch",
        json={
            "items": [
                payload(company_id=company, minutes=4, summary="活动签到：张总到场"),
                payload(company_id=company, minutes=30, summary="完全不同的一次电话沟通记录"),
            ]
        },
        headers=headers,
    )
    assert batch.status_code == 201, batch.text
    body = batch.json()
    assert body["created"] == 2
    assert body["items"][0]["possible_duplicate_ids"] == [stored_id]
    assert body["items"][1]["possible_duplicate_ids"] == []

    # Both rows are really in the database: the hint never blocks the write.
    second_id = body["items"][0]["item"]["id"]
    third_id = body["items"][1]["item"]["id"]
    assert {stored_id, second_id, third_id}.__len__() == 3
    listed = client.get(
        "/api/crm/interactions/duplicates",
        params={
            "company_id": company,
            "occurred_from": "2026-05-06T09:00:00+00:00",
            "occurred_to": "2026-05-06T12:00:00+00:00",
        },
        headers=headers,
    )
    assert listed.status_code == 200, listed.text
    groups = listed.json()["groups"]
    assert len(groups) == 1
    assert sorted(groups[0]["member_ids"]) == sorted([stored_id, second_id])
    assert groups[0]["max_pairwise_similarity"] >= 0.85


def test_in_batch_duplicate_is_reported_on_the_later_item(client, headers):
    company = new_uuid()
    batch = client.post(
        "/api/crm/interactions/batch",
        json={
            "items": [
                payload(company_id=company, minutes=0, summary="导入：会员企业来访"),
                payload(company_id=company, minutes=2, summary="导入：会员企业来访"),
                payload(company_id=company, minutes=4, summary="导入：会员企业来访"),
            ]
        },
        headers=headers,
    )
    assert batch.status_code == 201, batch.text
    items = batch.json()["items"]
    assert items[0]["possible_duplicate_ids"] == []
    assert items[1]["possible_duplicate_ids"] == [items[0]["item"]["id"]]
    assert sorted(items[2]["possible_duplicate_ids"]) == sorted(
        [items[0]["item"]["id"], items[1]["item"]["id"]]
    )
    assert batch.json()["created"] == 3


def test_nine_and_eleven_minutes_through_the_api(client, headers):
    company = new_uuid()
    base = client.post(
        "/api/crm/interactions",
        json=payload(company_id=company, minutes=0, summary="现场沟通年度框架协议"),
        headers=headers,
    ).json()
    base_id = base["item"]["id"]

    nine = client.post(
        "/api/crm/interactions",
        json=payload(company_id=company, minutes=9, summary="现场沟通年度框架协议"),
        headers=headers,
    )
    eleven = client.post(
        "/api/crm/interactions",
        json=payload(company_id=company, minutes=11, summary="现场沟通年度框架协议"),
        headers=headers,
    )
    assert nine.status_code == 201 and eleven.status_code == 201
    assert nine.json()["possible_duplicate_ids"] == [base_id]
    # The 11-minute row is out of the base row's window. It may still match the
    # 9-minute row (2 minutes away), but never the base row.
    assert base_id not in eleven.json()["possible_duplicate_ids"]


def test_hint_respects_org_isolation(client, headers, org_id):
    company = new_uuid()
    client.post(
        "/api/crm/interactions",
        json=payload(company_id=company, minutes=0, summary="跨租户样本"),
        headers=headers,
    )
    other_org = str(uuid.uuid4())
    other_headers = {**headers, "X-Org-Id": other_org}
    cross = client.post(
        "/api/crm/interactions",
        json=payload(company_id=company, minutes=1, summary="跨租户样本"),
        headers=other_headers,
    )
    assert cross.status_code == 201, cross.text
    assert cross.json()["possible_duplicate_ids"] == []


def test_missing_org_header_is_rejected(client):
    response = client.post(
        "/api/crm/interactions",
        json=payload(company_id=new_uuid()),
        headers={},
    )
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "ORG_REQUIRED"
