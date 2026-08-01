# Rainfall Impact Fusion Service

防汛值班证据融合服务：统一接入**雨量站、河道水位、现场快报、隐患点**四类异构证据，完成校验、单位/时区标准化、质量定级、修正链管理，并按地区和时间间隙聚合成可解释的影响事件。

- Python 3.13 · FastAPI · SQLAlchemy 2.0 · Alembic · Pydantic v2 · pytest + Hypothesis
- 本地测试走 SQLite，schema 与行为兼容 PostgreSQL（`postgresql+psycopg://...`）。
- 所有时间字段均为带时区 RFC 3339，服务内部统一换算为 UTC，**禁止无时区 datetime**。
- 降雨量统一毫米（mm）、水位统一米（m）；缺测 `null` 与数值 `0` 严格区分，互不替代。

## 目录结构

```
app/
  main.py              FastAPI 应用工厂
  config.py            环境配置（FUSION_ 前缀）
  db/
    session.py         引擎 / Session / Base
    types.py           UTCDateTime：SQLite 存 RFC3339 字符串，PG 用 TIMESTAMPTZ
  models/              ORM 模型与枚举
  schemas/             Pydantic 输入/输出模型
  services/
    standardizer.py    四类输入 -> 标准模型（单位换算、时区、质量）
    quality.py         质量等级、优先级、降级规则
    aggregator.py      纯函数聚类 + 内容寻址版本 + 解释链
    ingestion.py       全有全无批处理与幂等去重
  api/v1/              observations / events / batches 路由
  seed.py              初始五条证据
alembic/               迁移（SQLite / PostgreSQL 通用）
tests/                 单元、API、原子性、Hypothesis 属性测试
```

标准模型（`Observation`）保留 `observation_id`、`occurred_at`、`received_at`、`quality`、`value`、`unit`，并追加 `source_type`、`region_code`、`original_payload`、`corrected_id`、`batch_id`、`created_at`。

## 原生启动

需要 Python 3.13。

```bash
# 1. 创建虚拟环境并安装
python3.13 -m venv .venv
.venv/bin/pip install -e ".[dev]"          # 含 pytest / hypothesis / ruff / mypy
# 生产 PostgreSQL 驱动：.venv/bin/pip install -e ".[postgres]"

# 2. 准备配置
cp .env.example .env
# 默认使用本地 SQLite 文件 fusion.db；生产改成 postgresql+psycopg://...

# 3a. 用迁移建表（推荐）
.venv/bin/alembic upgrade head

# 3b. 或直接由模型建表（快速本地启动）
#     （seed 脚本也会自动 create_all）

# 4. 载入初始五条证据
.venv/bin/python -m app.seed

# 5. 启动服务
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

启动后：
- OpenAPI / Swagger：http://127.0.0.1:8000/docs
- 健康检查：`GET /health`

### PostgreSQL

```bash
export FUSION_DATABASE_URL="postgresql+psycopg://fusion:fusion@localhost:5432/fusion"
.venv/bin/pip install -e ".[postgres]"
.venv/bin/alembic upgrade head
.venv/bin/python -m app.seed
```

## 主要 API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/v1/observations/ingest` | 批量接入四类证据（请求体带 discriminator `source_type`），全有全无 |
| POST | `/api/v1/observations/correct` | 提交修正（新 `observation_id` + `corrects_observation_id`），不覆盖原记录 |
| GET | `/api/v1/observations` | 按地区、类型、质量、时间窗检索 |
| GET | `/api/v1/observations/{observation_id}` | 单条标准证据详情 |
| GET | `/api/v1/events` | 影响事件列表/检索 |
| GET | `/api/v1/events/{event_key}` | 事件详情：汇总 + 解释链 |
| GET | `/api/v1/batches/{batch_id}` | 批次状态 |

### 接入示例

```bash
curl -s -X POST http://127.0.0.1:8000/api/v1/observations/ingest \
  -H 'Content-Type: application/json' \
  -d '{
    "items": [
      {"source_type":"rainfall","observation_id":"r-1","region_code":"330106",
       "occurred_at":"2026-07-15T07:30:00+08:00","received_at":"2026-07-15T07:35:00+08:00",
       "station_id":"STA-001","rainfall":42.5,"unit":"mm","quality":"verified"}
    ]
  }'
```

`source_type` 取值：`rainfall` / `water_level` / `field_report` / `hazard_point`，每类有各自字段（雨量 `rainfall`、水位 `level`、快报 `report_type`、隐患点 `hazard_type` 等）。

## 设计要点（与顺序无关、可重放）

- **只追加、不覆盖**：修正是新行，`corrected_id` 指向原记录；原记录永远保留，解释链完整可追溯。
- **修正链选优**：同一修正链内按 `(质量等级 desc, received_at desc, observation_id)` 选“生效记录”，低质量修正不能降级高质量原始记录。
- **确定性聚合**：先按 `(occurred_at, received_at, observation_id)` 排序，再做基于时间间隙（默认 360 分钟）的聚类，**不按 UTC 日界切分**，天然支持跨 UTC 日界。
- **内容寻址版本**：事件 `version` / `version_hash` 由规范化后的成员与汇总计算，相同证据集合无论以何种顺序重放都得到相同版本与解释链。
- **全有全无批次**：批量接入、修正、重建聚合在同一事务内；任何失败整体回滚，不留半成品聚合。
- **幂等去重**：相同 `observation_id` 且内容完全一致视为重复并跳过；同 id 不同内容返回 `409`，必须走修正接口。

## 测试

```bash
.venv/bin/pytest                      # 全部测试（SQLite 内存库）
.venv/bin/pytest -q --tb=short
.venv/bin/ruff check app tests
.venv/bin/mypy app
```

`tests/test_order_invariance.py` 使用 Hypothesis 随机打乱证据顺序、混入重复记录、跨 UTC 日界数据、相同 `occurred_at` 但不同 `received_at` 的数据，并拆分到不同批次，断言事件版本与解释链在任意重放顺序下完全一致。标记为 `postgres` 的用例可在配置好 `PG_TEST_URL` 后对 PostgreSQL 运行。
