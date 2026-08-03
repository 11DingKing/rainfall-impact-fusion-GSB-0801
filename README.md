# 防汛多源证据融合服务

把 **雨量站、河道水位、现场快报、隐患点** 四类来源的证据统一 **校验 → 标准化 →
确定性聚合** 为「影响事件」，帮助值班员判断哪些证据能拼成同一次影响。

* **Python 3.13 + FastAPI + SQLAlchemy 2.0**
* 本地测试走 **SQLite**，schema/行为兼容生产 **PostgreSQL**（同一套 ORM + Alembic 迁移）
* 时间统一 **带时区 RFC 3339**，内部一律换算 **UTC**；**禁止无时区 datetime**
* 降雨统一 **毫米**、水位统一 **米**；**缺测值与数值 0 严格区分，禁止互相替代**
* 影响事件是「有效证据集合」的**纯函数**：不管重放顺序、重复、跨 UTC 日界、
  发生时间相同接收时间不同，最终 **质量优先级 / 事件版本 / 解释链 / 内容散列** 都一致
* **修正记录不覆盖原记录**（append-only，原始行保留并进入解释链）
* 批次 **原子提交**，中途失败整批回滚，不留半套聚合结果

---

## 1. 原生启动（不依赖容器）

需要本机可用的 [`uv`](https://docs.astral.sh/uv/)（用于获取 Python 3.13）。

```bash
# 1) 创建 Python 3.13 虚拟环境并安装依赖
uv venv --python 3.13 .venv
uv pip install -e ".[dev]"

# 2) 建库（SQLite，默认）+ 写入初始五条证据
.venv/bin/alembic upgrade head
.venv/bin/python -m app.cli seed

# 3) 启动服务
.venv/bin/uvicorn app.main:app --reload
#   打开 http://127.0.0.1:8000/docs 查看交互式 OpenAPI
```

不使用 `uv` 时，只要有 Python 3.13 亦可：`python3.13 -m venv .venv && .venv/bin/pip install -e ".[dev]"`。

### 切换到 PostgreSQL（与生产一致）

```bash
createdb fusion            # 或用你的 PG 实例
export FUSION_DATABASE_URL="postgresql+psycopg://<user>@localhost/fusion"
.venv/bin/alembic upgrade head
.venv/bin/python -m app.cli seed
.venv/bin/uvicorn app.main:app
```

`schema` 与行为完全一致：`GUID`/`UTCDateTime`/`JSONType` 在 PG 上分别落到
`UUID`/`TIMESTAMPTZ`/`JSONB`，在 SQLite 上落到可移植的等价类型。

---

## 2. 迁移（Alembic）

```bash
.venv/bin/alembic upgrade head          # 升级到最新
.venv/bin/alembic downgrade base        # 回滚
.venv/bin/alembic revision --autogenerate -m "xxx"   # 生成新迁移
```

迁移在 `env.py` 中对 SQLite 开启 `render_as_batch`，同一脚本可在 SQLite 与
PostgreSQL 上运行。初始迁移见 `migrations/versions/`。

---

## 3. API 概览

| 方法 & 路径 | 说明 |
|---|---|
| `POST /observations` | 批量接入四类证据（整批原子提交） |
| `POST /corrections` | 提交一条修正，带「预期有效前驱」做乐观并发；竞争只有一个成为有效链头，另一个返回稳定 `409 correction_conflict`/`predecessor_mismatch`，原记录不覆盖 |
| `GET /observations` | 检索标准化观测（`region_code`/`source_type` 过滤）；**keyset 游标分页**（`cursor` + `page_size`） |
| `GET /impact-events` | 检索影响事件，默认 `status=open`，`status=` 空查全部版本；**按 `event_key` 边界的 keyset 游标分页** |
| `GET /impact-events/{id}` | 影响事件详情（含解释链与证据明细） |
| `GET /healthz` | 健康检查 |

OpenAPI：启动后 `GET /openapi.json` 或浏览 `/docs`。

接入示例：

```bash
curl -X POST http://127.0.0.1:8000/observations \
  -H 'content-type: application/json' \
  -d '{"observations":[{
        "source_type":"rainfall","region_code":"330100",
        "occurred_at":"2026-08-01T08:00:00+08:00",
        "received_at":"2026-08-01T08:05:00+08:00",
        "quality":"verified","value":42.5,"unit":"mm",
        "external_id":"rain-20260801-001"}]}'
```

### 修正（并发安全）

修正是 **append-only** 的新观测，通过 `corrects_observation_id` 挂到当前有效链头；
原记录永不被覆盖。数据库对 `corrects_observation_id` 建 **单后继唯一约束**，
保证每个前驱至多一个后继——并发竞争时由 DB 裁决，只有一个修正成为有效链头。

```bash
# 迟到修正 rain-20260731-003 修正 rain-20260731-001（预期有效前驱=001）
curl -X POST http://127.0.0.1:8000/corrections \
  -H 'content-type: application/json' \
  -d '{"predecessor_external_id":"rain-20260731-001",
       "expected_predecessor_external_id":"rain-20260731-001",
       "correction":{"source_type":"rainfall","region_code":"330102",
         "occurred_at":"2026-08-01T03:30:00+08:00",
         "received_at":"2026-08-01T09:30:00+08:00",
         "quality":"verified","value":43.0,"unit":"mm",
         "external_id":"rain-20260731-003"}}'
```

竞争修正 `rain-20260731-004` 若仍以 001 为预期前驱，会得到稳定错误：

```json
{"code": "correction_conflict", "detail": "..."}   // 或 predecessor_mismatch
```

错误码稳定、机器可读：`predecessor_not_found`(404)、`predecessor_mismatch`(409)、
`correction_conflict`(409)、`invalid_cursor`(400)。见 [`app/errors.py`](app/errors.py)。

**幂等重放（at-least-once）**：修正按 `correction.external_id` 幂等。重复投递同一
修正（同 external_id 且指向同一有效前驱）不新增行、不重算，响应 `replayed: true`，
聚合、有效链头与页序均不漂移；若同一 external_id 指向不同前驱则返回
`correction_conflict`，原记录不覆盖。多轮修正（如 `001 → 003 → 005`）沿链推进，
数值为 `0` 的观测与 `missing` 始终可区分，解释链完整保留链上各记录（`001`/获胜修正
/最新修正）。

### Keyset 游标分页

列表接口用 **绑定筛选条件** 的不透明 `cursor` 取代 offset：

* `GET /observations` 按不可变键 `(received_at, occurred_at, observation_id)` 翻页；
* `GET /impact-events` 按稳定身份键 `event_key` 边界翻页（同一 key 的版本一次性返回）。

翻页途中插入迟到记录并触发影响事件重算，**既不会重复也不会漏项**：观测的排序键
写入后不变，事件的 `event_key` 不随重算移动位置。cursor 绑定筛选指纹，换条件复用旧
cursor 会得到 `400 invalid_cursor`。响应含 `items`、`next_cursor`（为 `null` 即末页）。

```bash
curl "http://127.0.0.1:8000/observations?region_code=330100&page_size=50"
# 用返回的 next_cursor 取下一页：
curl "http://127.0.0.1:8000/observations?region_code=330100&page_size=50&cursor=<next_cursor>"
```

---

## 4. 标准数据模型

`Observation`（追加写、不可变）必须保留的字段：
`observation_id`、`occurred_at`、`received_at`、`quality`、`value`、`unit`
（另含 `source_type`、`region_code`、`raw_value/raw_unit`、`attributes`、
`dedup_key`、`external_id`、`corrects_observation_id`）。

数据库层用 CHECK 约束 `missing_xor_value` 强制：
`quality=missing ⇔ value IS NULL`——**缺测与 0 永不混淆**；
用唯一约束 `observations_single_successor`（`corrects_observation_id`）保证
**每个前驱至多一个修正后继**，作为并发竞争裁决的基石。

---

## 5. 四类输入证据（初始数据）

| # | 来源 `source_type` | 地区编码 | 发生时间 (occurred_at) | 接收时间 (received_at) | 质量 quality | value / unit | 说明 |
|---|---|---|---|---|---|---|---|
| 1 | `rainfall` 雨量站 | 330100 | 2026-08-01T08:00:00+08:00 | 2026-08-01T08:05:00+08:00 | `verified` 已验证 | 42.5 / mm | 已验证雨量 |
| 2 | `rainfall` 雨量站 | 330100 | 2026-08-01T09:00:00+08:00 | 2026-08-01T09:04:00+08:00 | `missing` 缺测 | `null` / mm | 缺测，`value=null`，**绝不等同 0** |
| 3 | `water_level` 河道水位 | 330100 | 2026-08-01T08:30:00+08:00 | 2026-08-01T08:33:00+08:00 | `provisional` 临时 | 5.86 / m | 临时水位 |
| 4 | `field_report` 现场快报 | 330100 | 2026-08-01T08:45:00+08:00 | 2026-08-01T08:50:00+08:00 | `provisional` 临时 | 2 / none | 道路积水快报（无量纲分级） |
| 5 | `hazard_point` 隐患点 | 330100 | 2026-08-01T08:20:00+08:00 | 2026-08-01T08:25:00+08:00 | `provisional` 临时 | 1 / none | 边坡关注记录（无量纲等级） |

见 [`app/seed.py`](app/seed.py)。

---

## 6. 质量与降级规则

质量优先级（数字越小越优先，唯一定义于 [`app/enums.py`](app/enums.py)）：

| 质量等级 quality | 优先级 rank | 含义 | 降级规则 / 行为 |
|---|---|---|---|
| `verified` 已验证 | 0（最高） | 已复核数值 | 参与有效值；`best_quality` 取集合中最高者 |
| `provisional` 临时 | 1 | 未复核 | 有更高质量证据时在 `best_quality` 上让位，但数值仍参与聚合 |
| `estimated` 推算 | 2 | 插补/推算 | 同上，优先级更低 |
| `missing` 缺测 | 3（最低） | **无有效数值** | `value` 必须为 `null`；只登记“存在缺测”(`has_missing=true`)，**不提供数值、绝不以 0 顶替**；解释链中角色为 `missing` |
| 修正记录 correction | —（血缘） | 通过 `corrects_observation_id` 指向原始记录 | 原始记录降级为 `superseded`（保留不删），有效值以修正为准；**不覆盖原记录** |

数值降级（标准化）：降雨 `cm→×10`、`m→×1000` 归一到 mm；水位 `cm→÷100`、
`mm→÷1000` 归一到 m；未识别单位直接拒绝。见 [`app/normalization.py`](app/normalization.py)。

---

## 7. 测试

```bash
# 仅 SQLite
.venv/bin/python -m pytest -q

# 同时在 SQLite 与 PostgreSQL 下跑（DB 相关用例参数化，跑两遍）
createdb fusion_test
FUSION_TEST_PG_URL="postgresql+psycopg://postgres@localhost/fusion_test" \
  .venv/bin/python -m pytest -q
```

属性测试（Hypothesis）会不断打乱证据顺序、混入重复、跨 UTC 日界、发生时间相同
接收时间不同，并断言最终 **事件版本 / 质量优先级 / 解释链 / 内容散列** 一致。
`content_hash` 基于内容指纹（`dedup_key`）而非随机主键，故 SQLite 与 PostgreSQL
产出**逐字节一致**。

### 规则 → 测试文件对照

| 需求 / 规则 | 测试文件 |
|---|---|
| 带时区 RFC3339、UTC 归一、禁止 naive datetime | [`tests/test_timeutil.py`](tests/test_timeutil.py) |
| 单位标准化（mm/m）、缺测 vs 0 严格区分、dedup 键 | [`tests/test_normalization.py`](tests/test_normalization.py) |
| 幂等去重、批次原子回滚、缺测/0 落库约束、四源聚合 | [`tests/test_ingestion.py`](tests/test_ingestion.py) |
| 质量优先级、事件版本轴、修正不覆盖、跨 UTC 日界、解释链有序 | [`tests/test_aggregation.py`](tests/test_aggregation.py) |
| 重放顺序无关 + 重复 + 分批的确定性、单 OPEN 版本（属性测试） | [`tests/test_property_determinism.py`](tests/test_property_determinism.py) |
| 接入/检索/详情 API、OpenAPI、校验错误、API 幂等、修正端点冲突码 | [`tests/test_api.py`](tests/test_api.py) |
| 预期有效前驱、竞争修正稳定冲突码、单后继约束、原记录不覆盖、多轮修正+0/missing 可区分+幂等重放（SQLite+PG） | [`tests/test_corrections.py`](tests/test_corrections.py) |
| keyset 游标分页、翻页中插入迟到记录+重算不重复/不漏项、cursor 绑定筛选、重放修正页序/聚合不漂移 | [`tests/test_pagination.py`](tests/test_pagination.py) |

---

## 8. 目录结构

```
app/
  config.py          运行配置（DB URL；默认 SQLite）
  timeutil.py        RFC3339/UTC 工具，拒绝 naive datetime
  enums.py           来源/质量/单位/事件枚举 + 质量优先级
  dbtypes.py         可移植类型 GUID / UTCDateTime / JSONType
  db_base.py         声明式基类 + 命名约定
  models.py          ORM 模型（Observation / ImpactEvent / ImpactEvidence）
  schemas.py         Pydantic 接入/输出模型 + 校验（含 CorrectionIn）
  normalization.py   单位标准化 + dedup 键
  engine.py          确定性聚合引擎（纯函数式重算）
  service.py         接入 + 修正服务层（幂等 / 原子 / 并发裁决）
  errors.py          领域异常与稳定错误码
  pagination.py      绑定筛选条件的 keyset 游标编解码
  main.py            FastAPI 应用与路由
  seed.py            初始五条证据
  cli.py             init-db / seed / reset
migrations/          Alembic（SQLite/PG 通用）
tests/               pytest + hypothesis
```
