# clawhunt-2861 — CRM 互动重复识别与纪要合并

同一家企业、同一个联系人、同一种类型、10 分钟内的两条互动记录，如果纪要完全相同或
高度相似，就是一次重复录入。本服务把这条判断做成后端能力：写入时不拦截（只回报
`possible_duplicate_ids`），另外提供重复扫描与合并两个接口，把重复记录收拢到一条主记录上。

技术栈：Python 3.11 / FastAPI / SQLAlchemy 2 / Alembic / PostgreSQL 16（`pg_trgm`）。

## 判重规则

五条同时满足才算重复，实现在 `crm/dedup/interaction.py`：

| # | 条件 | 说明 |
|---|---|---|
| 1 | `company_id` 相同 | 跨企业永不重复 |
| 2 | `contact_id` 相同，或两边都为空 | `IS NOT DISTINCT FROM` 语义 |
| 3 | `type` 相同 | `visit` 与 `call` 不互相判重 |
| 4 | `occurred_at` 相差 ≤ `CRM_INTERACTION_DUP_MINUTES`（默认 10）| 含等号，10:00 整仍算重复 |
| 5 | 纪要字节相同，或 `similarity()` ≥ `CRM_INTERACTION_DUP_SIMILARITY`（默认 0.85）| 相同走短路，不做相似度计算 |

相似度由 PostgreSQL 的 `pg_trgm.similarity()` 计算，应用层不再复算一份。原因不是省事，
而是实测两份实现会给出不同数字（多字节字符的三元组提取规则不同），一份「差一点」的复算
会让同一个库里同一对记录在两个入口得到两种结论。因此缺 `pg_trgm` 时接口返回 503
`SIMILARITY_UNAVAILABLE`，而不是静默降级成另一种判定。

## 接口

| 方法 | 路径 | 作用 |
|---|---|---|
| POST | `/api/crm/interactions` | 建一条；响应含 `possible_duplicate_ids`，写入不拦截 |
| POST | `/api/crm/interactions/batch` | 批量建（1–200 条），逐条回报 `possible_duplicate_ids` |
| GET | `/api/crm/interactions/duplicates` | 按企业 + 时间区间返回重复分组 |
| POST | `/api/crm/interactions/merge` | 合并到 `master_id`，需要 `crm.interaction.merge` |
| GET | `/healthz` | 存活探针 |

批量接口逐条 flush，因此同一批里后一条能看见前一条，批内重复也会被报出来，但两条都落库。

`/duplicates` 的分组是匹配关系的传递闭包（并查集）：A~B、B~C 而 A!~C 时仍归为一组，
因为合并三个是运营真正想做的动作；每组的 `max_pairwise_similarity` 保留最强的那一对，
让「组内并非两两相似」这件事在响应里可见。区间跨度上限 90 天，超了返回 422 `RANGE_TOO_WIDE`。

合并规则：

- 必须同一企业，否则 422 `COMPANY_MISMATCH`；
- 纪要基准是**合并前**主记录的文本：被并记录与它相似度 ≥ 0.99 视为已被包含，不追加；
- 其余按 `occurred_at` 升序，用 `——` 追加到主记录纪要后面；
- 合并后纪要超过 5000 字，422 `SUMMARY_TOO_LONG`（带回 `length` 与 `limit`）；
- `duration_minutes` 取最大值；`next_action` / `next_action_due` / `lead_id` / `opportunity_id`
  主记录为空时取第一个非空；`source` 保留主记录；
- 被并记录写 `merged_into_id` + `merged_at` 并软删（`deleted_at`）；
- 写一条 `crm_change_log`，`action='merge'`，`before` / `after` 记录纪要、时长、关联字段与
  被并 id 列表。

## 跑起来

需要一个带 `pg_trgm` 的 PostgreSQL 16。官方镜像自带该扩展，用 Docker 起一个即可：

```
docker run -d --name crm-pg -p 55432:5432 -e POSTGRES_PASSWORD=<password> postgres:16
```

连接串只从环境变量读，仓库里没有任何写死的主机、账号或口令：

```
set CRM_DATABASE_URL=postgresql+psycopg://<user>:<password>@<host>:<port>/<database>
python -m alembic upgrade head
python -m uvicorn crm.app:app --port 8000
```

## 一条命令复跑

`tools/verify.py` 会建一个临时库、跑迁移、跑全部用例、再跑验收脚本，最后把库删掉：

```
set CRM_TEST_ADMIN_URL=postgresql+psycopg://<user>:<password>@<host>:<port>/postgres
python -m tools.verify
```

输出以 `== verify exit 0 ==` 收尾即全部通过。`CRM_TEST_ADMIN_URL` 指向的账号需要
`CREATE DATABASE` 权限；临时库名随机（`crm_verify_<hex>`），不会撞上已有库。

也可以分开跑：

```
python -m pytest -q          # 需要 CRM_TEST_ADMIN_URL
python -m tools.ac_check     # 需要 CRM_DATABASE_URL 指向已迁移的库
```

`tools/ac_check.py` 按 AC 逐段打印实际取值（判重 id、合并后的纪要、错误响应），输出可直接
贴进验收记录；任一检查失败时退出码为 1，并列出失败项。

想验证真实 HTTP 而不是进程内调用，另起一个 uvicorn 再跑冒烟脚本：

```
python -m uvicorn crm.app:app --port 8000
python -m tools.live_smoke http://<host>:8000
```

`live_smoke.py` 用 httpx 走真实网络：探活、9/11 分钟判重、合并两条纪要，打印实际响应。

## 配置

| 环境变量 | 默认 | 作用 |
|---|---|---|
| `CRM_DATABASE_URL` | 无（必填）| SQLAlchemy 连接串 |
| `CRM_INTERACTION_DUP_MINUTES` | `10` | 判重时间窗口（分钟）|
| `CRM_INTERACTION_DUP_SIMILARITY` | `0.85` | 纪要相似度阈值 |
| `CRM_INTERACTION_SUMMARY_MAX_CHARS` | `5000` | 合并后纪要上限 |
| `CRM_DUPLICATES_MAX_SPAN_DAYS` | `90` | 扫描区间上限（天）|
| `CRM_TEST_ADMIN_URL` | 无 | 仅测试用，可建库的账号 |
| `CRM_SMOKE_URL` | `http://api.smoke.test:8801` | 冒烟脚本目标地址（`.test` 为保留域名，仅占位）|

## 依赖工单（当前用桩）

本模块交付时，下面两张工单尚未合入，因此各留一个替换点，接线处只有一处：

| 工单 | 缺口 | 桩的位置 | 替换方式 |
|---|---|---|---|
| S2-IAM | 身份与权限 | `crm/deps.py` 的 `get_actor()`，从 `X-Actor-Id` / `X-Org-Id` / `X-Permissions` 头取 | 换成真实 IAM 依赖，只保留 `Actor` 形状与 `require_permission` |
| 共享变更流水 | `record_change` | `crm/changelog.py`，默认实现写本库 `crm_change_log` 表 | 用 `set_recorder()` 注入共享实现，调用方不改 |

两个桩都是可运行的实现（不是空函数）：权限码缺失返回 403，变更流水真的写进表里，
所以合并审计在没有 S2-IAM 的环境里也能验收。

## 目录

```
crm/
  config.py              环境变量读取与默认值
  db.py                  engine / session（每个请求一个事务）
  models.py              crm_interaction、crm_change_log
  dedup/interaction.py   判重规则（唯一实现，SQL 侧）
  services.py            写入、批量写入、合并计划与应用
  schemas.py             请求/响应模型
  routers/interactions.py 四个业务路由
  deps.py                IAM 桩
  changelog.py           变更流水桩
  app.py                 应用工厂
alembic/versions/0001_crm_interaction.py   建表、索引、pg_trgm
tests/                   53 个用例，跑在真实 PostgreSQL 16 上
tools/verify.py          迁移 + 用例 + 验收 一条命令
tools/ac_check.py        按 AC 打印实测结果
docs/CHECKS.md           实测输出留档
```

## 表结构约定

`crm_interaction` 遵循系统统一约定：`id` 为 UUID 主键，另有 `org_id`、`site_id`、
`created_at`、`created_by`、`updated_at`、`deleted_at`（软删除）。合并相关的两个字段
`merged_into_id` / `merged_at` 只写在被并记录上。索引 `ix_crm_interaction_dedup`
覆盖 `(org_id, company_id, type, occurred_at)`，正好是判重的收窄路径；`summary` 另建
`gin_trgm_ops` GIN 索引备用。