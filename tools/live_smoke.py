"""Live HTTP smoke test against a running uvicorn instance."""

import json, os, sys, uuid
from datetime import datetime, timedelta, timezone

import httpx

BASE = datetime(2026, 5, 6, 10, 0, tzinfo=timezone.utc)
URL = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("CRM_SMOKE_URL", "http://api.smoke.test:8801")
H = {"X-Org-Id": "11111111-1111-4111-8111-111111111111",
     "X-Actor-Id": "22222222-2222-4222-8222-222222222222",
     "X-Permissions": "crm.interaction.write,crm.interaction.merge"}


def at(minutes):
    return (BASE + timedelta(minutes=minutes)).isoformat()


company = str(uuid.uuid4())
with httpx.Client(base_url=URL, timeout=10) as client:
    print("healthz     =", client.get("/healthz").json())
    base = client.post("/api/crm/interactions", headers=H, json={
        "company_id": company, "type": "event_checkin",
        "occurred_at": at(0), "summary": "活动签到 张总 李总 王总"}).json()
    nine = client.post("/api/crm/interactions", headers=H, json={
        "company_id": company, "type": "event_checkin",
        "occurred_at": at(9), "summary": "活动签到 张总 李总 王总"}).json()
    eleven = client.post("/api/crm/interactions", headers=H, json={
        "company_id": company, "type": "event_checkin",
        "occurred_at": at(11), "summary": "活动签到 张总 李总 王总"}).json()
    print("base id     =", base["item"]["id"])
    print("+9  hints   =", nine["possible_duplicate_ids"])
    print("+11 hints   =", eleven["possible_duplicate_ids"])
    print("9 min dup   =", base["item"]["id"] in nine["possible_duplicate_ids"])
    print("11 min dup  =", base["item"]["id"] in eleven["possible_duplicate_ids"])

    master = client.post("/api/crm/interactions", headers=H, json={
        "company_id": str(uuid.uuid4()), "type": "visit",
        "occurred_at": at(0), "summary": "活动签到：张总与李总到场，确认年度框架协议"}).json()["item"]
    dup = client.post("/api/crm/interactions", headers=H, json={
        "company_id": master["company_id"], "type": "visit",
        "occurred_at": at(4), "summary": "会后与张总电话确认，下周寄送合同文本"}).json()["item"]
    merged = client.post("/api/crm/interactions/merge", headers=H, json={
        "master_id": master["id"], "duplicate_ids": [dup["id"]], "confirm": True})
    print("merge status=", merged.status_code)
    print("merged      =", merged.json()["summary"])
