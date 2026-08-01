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
| `GET /observations` | 检索标准化观测（可按 `region_code` / `source_type`） |
| `GET /impact-events` | 检索影响事件，默认只返回 `status=open`；传 `status=` 空可查全部版本 |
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
        "quality":"verified","value":42.5,"unit":"mm"}]}'
```

---

## 4. 标准数据模型

`Observation`（追加写、不可变）必须保留的字段：
`observation_id`、`occurred_at`、`received_at`、`quality`、`value`、`unit`
（另含 `source_type`、`region_code`、`raw_value/raw_unit`、`attributes`、
`dedup_key`、`corrects_observation_id`）。

数据库层用 CHECK 约束 `missing_xor_value` 强制：
`quality=missing ⇔ value IS NULL`——**缺测与 0 永不混淆**。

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
| 接入/检索/详情 API、OpenAPI、校验错误、API 幂等 | [`tests/test_api.py`](tests/test_api.py) |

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
  schemas.py         Pydantic 接入/输出模型 + 校验
  normalization.py   单位标准化 + dedup 键
  engine.py          确定性聚合引擎（纯函数式重算）
  service.py         接入服务层（幂等 + 原子）
  main.py            FastAPI 应用与路由
  seed.py            初始五条证据
  cli.py             init-db / seed / reset
migrations/          Alembic（SQLite/PG 通用）
tests/               pytest + hypothesis
```
