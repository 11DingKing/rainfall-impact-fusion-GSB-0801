# Flood Control Evidence Fusion Service

防汛值班证据融合服务：统一接入雨量站、河道水位、现场快报、隐患点四类异构证据，完成校验、单位换算、时区标准化、确定性影响事件聚合与版本化解释链。

- Python 3.13（代码向下兼容 3.11+）
- FastAPI + SQLAlchemy 2.0 + Alembic
- 本地 SQLite，生产 PostgreSQL（schema 与行为兼容）
- 全部时间字段使用带时区 RFC 3339，服务内部统一 UTC，禁止 naive datetime
- 降雨量统一毫米（mm），水位统一米（m），缺测 null 与数值 0 严格区分

## 目录结构

```
app/
  main.py            FastAPI 入口、lifespan 建表
  api.py             四类证据接入 / 检索 / 事件详情路由
  config.py          pydantic-settings 配置（FUSION_DATABASE_URL 等）
  database.py        Engine / SessionLocal / get_db
  models.py          ORM 模型（UTCDateTime 保证跨 SQLite/PG 时区一致）
  schemas.py         Pydantic 请求/响应模型
  enums.py           SourceType / QualityGrade / 优先级
  standardizer.py    校验、单位换算、质量降级、缺测 vs 0 严格区分
  aggregator.py      确定性事件聚合、版本、解释链
  ingestion.py       批次接入（事务、去重、修正、失败回滚）
  seed.py            初始 5 条数据
alembic/             数据库迁移（SQLite/PostgreSQL 都可用）
tests/               单元、API、属性测试（含 Hypothesis）
```

## 原生启动（本地 SQLite）

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 迁移
alembic upgrade head

# 写入初始 5 条证据
python -m app.seed

# 启动服务
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

- 健康检查：`GET /health`
- OpenAPI：`GET /openapi.json` 或 `GET /docs`

## 生产 PostgreSQL

```bash
export FUSION_DATABASE_URL="postgresql+psycopg2://user:pass@host:5432/fusion"
alembic upgrade head
python -m app.seed
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

## 测试

```bash
# SQLite（默认 in-memory）
pytest -q

# 指定 PostgreSQL 跑同一套测试
FUSION_TEST_DATABASE_URL="postgresql+psycopg2://user:pass@host:5432/fusion_test" pytest -q
```

属性测试会随机打乱证据顺序、混入重复、跨 UTC 日界、同发生时间不同接收时间，保证最终聚合结果与解释链一致。

## API 摘要

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/v1/ingest/rainfall` | 接入雨量证据 |
| POST | `/api/v1/ingest/water-level` | 接入河道水位证据 |
| POST | `/api/v1/ingest/field-report` | 接入现场快报 |
| POST | `/api/v1/ingest/hazard-point` | 接入隐患点关注记录 |
| GET  | `/api/v1/observations` | 证据检索（按来源、地区、质量） |
| GET  | `/api/v1/observations/{observation_id}` | 证据详情 |
| GET  | `/api/v1/events` | 影响事件列表（默认仅活动版本） |
| GET  | `/api/v1/events/{event_key}?version=N` | 事件详情与解释链 |

## 关键不变量

1. 所有时间必须带时区（RFC 3339），内部统一 UTC；naive datetime 直接拒绝。
2. `value = null`（缺测）与 `value = 0`（真实零值）物理上不同，不会互相替换。
3. 重复证据只保留第一条非重复权威记录，后续重复标记为 duplicate，不覆盖原值。
4. 修正记录新增一行（质量降级为 `corrected`），原记录保留且不再参与聚合。
5. 事件按 `region_code + 时间窗（默认 360 分钟）` 聚类，事件键由 region 与首条 UTC 时间确定性生成。
6. 每次接入成功后全量重算：旧版本标记 `is_active=false` 并记录 `superseded_by_id`，新版本自增；解释链按质量优先级 + 发生时间排序。
7. 批次内任一条失败即回滚整个事务，不会留下半套事件或半成品证据。
