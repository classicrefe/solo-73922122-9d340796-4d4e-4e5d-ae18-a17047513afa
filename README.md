# 剧场话筒换频台（Theatre Mic Channel-Change Desk）

FastAPI + SQLite 实现的剧场无线话筒换频排单服务。两支话筒要对调频道时，
音响师先登记实况，系统按规则给出**步数最少**的换频单；无解时明确报出原因。
排单期间仍可登记实际换频或更新外场占用，单据会标注是否已过期，可一键重排。

## 业务规则

- 至多 **5 支话筒**，每支有当前频道与目标频道；至多 **8 个候选频道**。
- 每一步只换一支话筒；换后各支话筒频道必须互不相同。
- 可配置**禁配组**：话筒持有的频道集合不得占齐任何一个禁配组（每一步都校验）。
- **外场占用**的频道：已在其上的话筒可以留用到换出，但任何话筒都不能换入；
  因此它只限制移动目的地与终态，不限制起始实况。
- 规划器对频道分配状态做广度优先搜索（BFS），状态空间至多 `8P5 = 6720`，
  可保证步数最少且快速返回；搜尽即判无解并给出原因（目标重复 / 目标含外场
  占用频道 / 目标占齐禁配组 / 无可达路径等）。
- 全局 `state_version` 乐观并发：任何实况登记（实际换频、外场占用更新、
  话筒/频道/禁配组改动）都会使版本号 +1；换频单记录出单时的版本，
  查询时返回 `stale`，`reissue` 可按最新实况重排。

## 目录结构

```
app/
  main.py        FastAPI 路由（话筒、频道、禁配组、换频单、状态）
  planner.py     BFS 最少步数规划器（纯函数，可独立单测）
  database.py    SQLite / SQLAlchemy 模型、版本号与写锁
  schemas.py     Pydantic 请求/响应模型
tests/           pytest：规划器单测 12 项 + API 集成测试 11 项
Dockerfile
docker-compose.yml
```

## 用 Docker Compose 启动

```bash
docker compose up --build
```

- 服务地址：http://localhost:8000
- 交互文档：http://localhost:8000/docs （Swagger UI，可直接试接口）
- SQLite 数据持久化在命名卷 `mic-data`（容器内 `/data/mics.db`）。
- `SEED_SAMPLE=1` 时首次启动写入演示场景：
  - M1：CH1 → CH2，M2：CH2 → CH1（对调）
  - CH3 为空闲缓冲；CH4 外场占用；禁配组 `{CH3, CH4}`
  - 期望换频单为 3 步：M1 CH1→CH3，M2 CH2→CH1，M1 CH3→CH2

## 在 /docs 试“借空闲频道完成对调”

1. `GET /status` 查看演示实况。
2. `POST /plans` 出单，得到 3 步换频单（借用空闲 CH3）。
3. 依次 `POST /mics/{mic_id}/move` 按单登记实际换频；换入外场占用频道或与
   其他话筒撞频会返回 409。
4. 排单期间若改动实况（如 `PATCH /channels/{id}` 更新外场占用），再
   `GET /plans/{id}` 会看到 `"stale": true`；`POST /plans/{id}/reissue`
   按最新实况重排。
5. 全部执行完后再次 `POST /plans`，返回 0 步（已在目标上）。

## 主要接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/status` | 实况总览 + 当前 `state_version` |
| POST/GET | `/channels` | 候选频道登记（≤8），含外场占用标记 |
| PATCH/DELETE | `/channels/{id}` | 更新外场占用 / 删除（被引用时 409） |
| POST/GET | `/mics` | 话筒登记（≤5），含当前/目标频道 |
| PATCH/DELETE | `/mics/{id}` | 修改话筒 |
| POST | `/mics/{id}/move` | 登记一次实际换频（撞频/外场占用均拦截） |
| POST/GET/DELETE | `/forbidden-groups[/{id}]` | 禁配组维护 |
| POST | `/plans` | 按当前实况出最少步数换频单（无解给原因） |
| GET | `/plans[/{id}]` | 查询单据，含 `stale` 标记 |
| POST | `/plans/{id}/reissue` | 实况变化后按最新状态重排 |

## 本地开发与自测

```bash
pip install -r requirements.txt
MIC_DB_PATH=./data/dev.db SEED_SAMPLE=1 \
  uvicorn app.main:app --reload
pytest -q
```

测试使用临时 SQLite 库（`tests/conftest.py` 自动配置），不影响开发数据。
