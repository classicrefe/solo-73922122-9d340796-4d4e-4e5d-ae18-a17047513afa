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

### 扫频核对（可选）

- 两个固定测点分开登记读数：`stage_mouth`（舞台口）、`side_stage`（侧台）。
- 每次上报可只含部分候选频道，每个频道每个测点各填 **UTC 采样时刻** 与
  **有无外场信号**。采样时刻不得晚于服务收到上报的时刻（否则 400）。
- 同一测点 + 同一频道以 `sampled_at` **最新**的一条为准；更早或**同刻**的
  重报不会覆盖原值（响应中列为 `ignored` / `stale_ignored`）。
- 读数在采样后 **满 60 秒即失效**（59 秒仍有效）。过期或从未上报的测点
  在查询中标记为需补扫。
- 可换入 = 未被手工标占 **且** 两个测点都有当前有效、且都报“无外场信号”
  的读数。已在用的频道可留用，不必换入。
- 出单可选用扫频结果（`{"use_scan": true}`）；重排默认沿用原单的选项。
  整张单在**同一判定时刻**（`judgement_at`）判断所有频道的换入资格。
- 查单时，若当前可换入频道集合与出单时冻结的集合不同，则 `scan_stale` 为
  真，`expired` 为真——即使其间没有任何新上报（单纯读数到期也会触发）。
- 未选扫频的单据行为完全照旧，不受读数影响。

## 目录结构

```
app/
  main.py        FastAPI 路由（话筒、频道、禁配组、扫频读数、换频单、状态）
  scan.py        扫频读数判定（最新取样、60 秒到期、两测点核对）
  planner.py     BFS 最少步数规划器（纯函数，可独立单测）
  database.py    SQLite / SQLAlchemy 模型、版本号与写锁
  schemas.py     Pydantic 请求/响应模型
tests/           pytest：规划器单测 + 扫频单测 + API 集成测试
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

## 在 /docs 试“扫频补扫”与“读数到期”

1. `POST /scan/readings`，先只报 `stage_mouth` 一个测点，例如：
   ```json
   {"readings": [{"point": "stage_mouth", "channel": "CH3",
                  "sampled_at": "2026-01-01T12:00:00Z",
                  "external_signal": false}]}
   ```
2. `GET /scan/channels` 可见 CH3 的 `side_stage` 为 `missing`，
   `needs_rescan_points` 含 `side_stage`。
3. 补报 `side_stage` 后，CH3 变为 `enterable: true`。
4. `POST /plans`，body 用 `{"use_scan": true}`；出单返回
   `judgement_at` 与冻结的 `enterable_channels`。
5. 试用期：`GET /scan/channels?as_of=<采样后 61 秒的 UTC 时刻>` 可见
   两个测点均 `expired`，`enterable: false`；不产生任何新上报，
   `GET /plans/{id}` 也会显示 `scan_stale: true`、`expired: true`。
6. `POST /plans/{id}/reissue` 默认沿用扫频选项，可按最新读数重排。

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
| POST | `/plans` | 按当前实况出最少步数换频单（无解给原因）；可传 `{"use_scan": true}` |
| GET | `/plans[/{id}]` | 查询单据，含 `stale` / `scan_stale` / `expired` 标记 |
| POST | `/plans/{id}/reissue` | 实况变化后按最新状态重排（默认沿用扫频选项） |
| POST | `/scan/readings` | 上报部分候选频道的扫频读数（逐测点 UTC 采样时刻 + 有无信号） |
| GET | `/scan/channels[/{name}]` | 各频道扫频总览：手工标占、何处测到信号、何处需补扫、是否可换入；`as_of` 可试到期 |

## 本地开发与自测

```bash
pip install -r requirements.txt
MIC_DB_PATH=./data/dev.db SEED_SAMPLE=1 \
  uvicorn app.main:app --reload
pytest -q
```

测试使用临时 SQLite 库（`tests/conftest.py` 自动配置），不影响开发数据。
