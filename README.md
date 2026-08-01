# 防汛证据融合服务

雨量站 / 河道水位 / 现场快报 / 隐患点 四类证据的接入、校验、标准化与影响事件聚合。

- Python 3.13 + FastAPI + SQLAlchemy 2.0 + Alembic
- 本地开发/测试：SQLite（默认）；生产：PostgreSQL（`DATABASE_URL` 一键切换，同一套 schema 与代码路径）
- 时间：输入必须是带时区的 RFC 3339，服务内部统一换算为 UTC 存储；无时区 datetime 一律 422
- 单位：降雨量统一 `mm`、水位统一 `m`（接受 mm/cm/m 输入，十进制定量到 0.001）
- 缺测：`value = null` 表示缺测，与数值 `0` 严格区分，禁止互相替代
- 标准模型保留 `observation_id`、`occurred_at`、`received_at`、`quality`、`value`、`unit`（另存声明质量、原始值/单位、原始报文）

## 快速开始（原生启动）

```bash
python3.13 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt   # 生产可只装 requirements.txt

alembic upgrade head                  # 建表（默认 sqlite:///./rainfall_fusion.db）
python -m app.seed                    # 写入 5 条初始证据（幂等，可重复执行）
uvicorn app.main:app --reload         # 启动服务
```

OpenAPI 文档：http://127.0.0.1:8000/docs （机器可读：/openapi.json）

## 接入 PostgreSQL（生产）

```bash
export DATABASE_URL="postgresql+psycopg://user:pass@host:5432/dbname"
alembic upgrade head
python -m app.seed
uvicorn app.main:app
```

## 自动化测试

```bash
# SQLite（默认，临时文件库，表结构走真实 Alembic 迁移）
python -m pytest

# PostgreSQL（同一套测试原样复跑）
docker run -d --name pg-fusion -e POSTGRES_PASSWORD=postgres -p 5432:5432 postgres:17
TEST_DATABASE_URL="postgresql+psycopg://postgres:postgres@127.0.0.1:5432/postgres" python -m pytest
```

## API 一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/v1/observations/batch` | 批量接入证据；单事务（含聚合重算），中途失败整体回滚；幂等去重 |
| GET | `/api/v1/observations` | 检索观测（region_code / source_type / quality / 时间范围 / 分页） |
| GET | `/api/v1/observations/{id}` | 观测详情（含 `corrected_by` 修正链） |
| GET | `/api/v1/impact-events` | 检索影响事件（region_code / 活跃时间范围 / 分页） |
| GET | `/api/v1/impact-events/{id}` | 事件详情（成员 + 解释链） |
| GET | `/healthz` | 健康检查 |

## 关键设计

- **幂等与修正**：`observation_id` 即记录身份，内容不可变。同 id 同内容重复投递记为
  duplicate；同 id 不同内容返回 409，绝不覆盖原记录。修正 = 新 `observation_id` +
  `corrects` 指向原记录，原记录保留并在解释链中标记 `superseded`，不参与峰值计算。
- **确定性聚合**：同一 `region_code` 内按 `(occurred_at, observation_id)` 升序做
  固定间隔聚类（默认相邻间隔 ≤ 3h，可用 `FUSION_GAP_HOURS` 调整），天然支持跨 UTC
  日界。`event_id = sha256(region_code + 排序后成员 id 集合)`，`version = 成员数`，
  `updated_at = 成员最大 received_at` —— 均只取决于最终内容，与重放顺序无关。
- **质量优先级**：`verified > provisional > suspect > missing`，事件取有效成员中的最优质量。
- **原子性**：批次内所有观测写入与影响事件重算在同一事务提交；任一条失败整体回滚，
  不会留下半套聚合结果。
