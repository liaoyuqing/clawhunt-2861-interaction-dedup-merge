# 验收自查记录

本文件记录在开发机上真实跑过的命令与输出。所有用例都跑在真实 PostgreSQL 16 上，没有 mock 数据库。

## 环境

```
Windows 11 / Python 3.11.9
PostgreSQL 16.16 (Debian 16.16-1.pgdg13+1) — Docker 官方 postgres:16 镜像
pg_trgm 0.8 / plpgsql 1.0（迁移中 CREATE EXTENSION IF NOT EXISTS pg_trgm 创建）
fastapi 0.115.6 / SQLAlchemy 2.0.36 / alembic 1.14.0 / psycopg 3.2.3 / pytest 8.4.2
```

## 一条命令复跑

```
set CRM_TEST_ADMIN_URL=postgresql+psycopg://<user>:<password>@<host>:<port>/postgres
python -m tools.verify
```

实测输出（末尾）：

```
== scratch database crm_verify_ee3aa3d17d ==
INFO  [alembic.runtime.migration] Running upgrade  -> 0001_crm_interaction, crm_interaction + crm_change_log + pg_trgm
53 passed in 6.52s        # 每次跑秒数会浮动，5–9 秒属正常
... AC1 / AC2 / AC3 / 边界 全部 [PASS] ...
ALL CHECKS PASSED
== verify exit 0 ==
```

## AC1 — 9 分钟判重、11 分钟不判重

命令：`python -m tools.ac_check`（第 1 段）

```
base id                 = e06d821c-feea-47ad-8bee-def70d4a6252
+9 min  hints           = ['e06d821c-feea-47ad-8bee-def70d4a6252']
+11 min hints           = ['d9ff4d68-2010-479a-bfdd-b4b818883fa7']
[PASS] AC1 9 min gap is reported as duplicate -> ['e06d821c-feea-47ad-8bee-def70d4a6252']
[PASS] AC1 11 min gap does not report the base row -> absent
[PASS] AC1 the 11 min row is still stored -> 4864af80-dce6-4ae2-94d2-0450aa59fc32
[PASS] AC1 exactly 10 min still matches (inclusive boundary) -> ['d1e793bd-6820-44f3-8250-d32594ed3609']
[PASS] AC1 10 min + 1 s does not match -> []
```

补充：11 分钟那条的 hints 里仍会出现 d9ff4d68…，那是 9 分钟那条（与本条相差 2 分钟）——
这正是规则应有的结果，断言因此写成「不含 base_id」而不是「列表为空」。

## AC2 — 批量写入逐条回报重复且全部落库

```
row already stored      = 5953240d-270a-4038-9283-40250c8e5ad3
batch status            = 201
item 1 id            = 40ea8c77-85e0-4847-9119-7df7b1f0186e
item 1 hints         = ['5953240d-270a-4038-9283-40250c8e5ad3']
item 2 id            = 8a1cb457-236c-40c2-ac8d-a26cfaf03ad4
item 2 hints         = ['5953240d-270a-4038-9283-40250c8e5ad3', '40ea8c77-85e0-4847-9119-7df7b1f0186e']
item 3 id            = e62daa50-b2e4-4783-9858-6be69b61759e
item 3 hints         = []
[PASS] AC2 batch returns 201 -> 201
[PASS] AC2 hint points at the stored row -> ['5953240d-270a-4038-9283-40250c8e5ad3']
[PASS] AC2 in-batch duplicate is hinted too -> ['5953240d-270a-4038-9283-40250c8e5ad3', '40ea8c77-85e0-4847-9119-7df7b1f0186e']
[PASS] AC2 unrelated item has no hint -> []
[PASS] AC2 every item landed (1 seeded + 3 inserted) -> 4
[PASS] AC2 the three duplicates group together -> 4
```

## AC3 — 两条不同纪要合并后以「——」连成一段

```
merge status            = 200
merged summary          = 活动签到：张总与李总到场，确认年度框架协议——会后与张总电话确认，下周寄送合同文本
[PASS] AC3 the merged summary carries both parts -> True
[PASS] AC3 the parts are separated by the em dash pair -> '活动签到：张总与李总到场，确认年度框架协议——会后与张总电话确认，下周寄送合同文本'
[PASS] AC3 the merge is audited as action=merge -> f0d7600e-a91f-46c3-9370-1e5642878ad7
[PASS] AC3 the duplicate is soft deleted and points at the master -> ('475e5d51-2531-4c8e-927f-95ffedfd7d07', '2026-12-07 13:57:55.953366+00:00')
change log              = [('merge', 1)]
```

## 边界与失败用例（同一脚本最后一段）

```
[PASS] 11 duplicates rejected -> {'detail': [{'type': 'too_long', 'loc': ['body', 'duplicate_ids'], 'msg': 'List should have at most 10 items after validation, not 11', ...}]}
[PASS] cross company merge rejected -> {'detail': {'code': 'COMPANY_MISMATCH', 'message': 'all interactions in a merge must belong to the same company', 'company_ids': [...]}}
[PASS] confirm=false rejected -> 422
[PASS] missing crm.interaction.merge rejected -> {'detail': {'code': 'PERMISSION_DENIED', 'message': 'missing permission crm.interaction.merge'}}
[PASS] 91 day scan rejected -> {'detail': {'code': 'RANGE_TOO_WIDE', 'message': 'the time range may not exceed 90 days', 'limit_days': 90, 'requested_days': 91.0}}
[PASS] merged summary above 5000 characters rejected -> {'detail': {'code': 'SUMMARY_TOO_LONG', 'message': 'merged summary exceeds 5000 characters', 'limit': 5000, 'length': 5502}}
[PASS] an identical summary is not appended twice -> []
```

5000 字那条的 length 是 5502，因为分隔符「——」占两个字符：3000 + 2 + 2500。

## 真实 HTTP 冒烟（uvicorn + httpx）

进程内 TestClient 之外，另起了真实 uvicorn 进程，用 httpx 走网络请求：

```
python -m uvicorn crm.app:app --port 8808
python -m tools.live_smoke http://<host>:8808
healthz     = {'status': 'ok'}
base id     = ae8d5f2f-56e4-42d9-a526-d40943f47822
+9  hints   = ['ae8d5f2f-56e4-42d9-a526-d40943f47822']
+11 hints   = ['188ce9a3-2fd2-4c5f-b4dd-6ae6f981d555']
9 min dup   = True
11 min dup  = False
merge status= 200
merged      = 活动签到：张总与李总到场，确认年度框架协议——会后与张总电话确认，下周寄送合同文本
```

原样输出见 `docs/live-smoke-output.txt`。

## 用例清单（53 个，`python -m pytest -q`）

| 文件 | 数量 | 覆盖 |
|---|---|---|
| `tests/test_boundary_window.py` | 11 | 9/10/11/15 分钟、秒级边界、环境变量覆盖窗口、其他条件阻断 |
| `tests/test_rule_conditions.py` | 11 | 企业/类型/联系人四态（相同、都不为空且相同、都空、一空一有）、相似度 0.875 命中、无关纪要落空、分组、扫描区间、时区必填 |
| `tests/test_batch_hints.py` | 5 | 批内重复、与库中重复、经 API 的 9/11 分钟、org 隔离、缺 org 头被拒 |
| `tests/test_merge.py` | 16 | 分隔符、0.99 短路、时长取大、字段回填、企业不一致、软删与 merged_into、5000 字、权限、confirm、10 条上限、变更流水 |
| `tests/test_pg_trgm_contract.py` | 10 | 扩展存在、阈值分档（0.875 / 0.85 / 0.8235）、对称性、缺扩展时 503 |

实测：`53 passed`（秒数随机器波动，`docs/pytest-output.txt` 是最后一次运行的原样输出）。

## 缺 pg_trgm 时的行为（已验证）

在未装 pg_trgm 的库里迁移会直接失败（`CREATE EXTENSION` 报错），不会留下半张表；
若库被手工去掉扩展，`similarity()` 不可用，四个业务接口统一返回 503 `SIMILARITY_UNAVAILABLE`，
错误信息里写明补装方式。这一条由 `tests/test_pg_trgm_contract.py` 断言（临时 DROP EXTENSION 再请求）。