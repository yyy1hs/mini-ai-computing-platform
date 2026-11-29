# Mini AI Computing Platform（迷你智算平台）

一个本地可运行的单机 GPU 作业调度与管理平台，模拟多节点 GPU 集群的作业准入、排队、Best Fit 调度、资源回收与持久化恢复，并提供可视化中文控制台与 Kubernetes 演进设计文档。

## 1. 架构与目录结构

```text
.
├── backend/
│   ├── config.py          # DB_PATH 三级优先级解析与父目录自动创建
│   ├── database.py        # SQLite 引擎、PRAGMA foreign_keys=ON、幂等节点初始化
│   ├── exceptions.py      # 领域异常（TaskNotFoundError / InvalidTaskStateError）
│   ├── main.py            # create_app(db_path=None) 与薄路由 REST API
│   ├── models.py          # SQLAlchemy 2 模型（Node / Task）与 CHECK / FK 约束
│   ├── schemas.py         # Pydantic v2 严格输入校验与响应模型
│   └── service.py         # 进程锁 + 事务边界 + Best Fit 回填调度核心
├── frontend/
│   ├── index.html
│   ├── package.json
│   ├── package-lock.json  # 前端锁定依赖
│   ├── vite.config.js     # 开发代理 /api -> http://127.0.0.1:8000
│   └── src/
│       ├── api.js         # 相对路径 /api 请求封装与 FastAPI detail 解析
│       ├── App.jsx        # 中文 GPU 控制台（即时刷新、5 秒轮询、防旧响应覆盖）
│       ├── index.css
│       └── main.jsx
├── scripts/
│   └── smoke.py           # 零第三方依赖的真实 HTTP 黑盒验收脚本
├── tests/
│   ├── test_scheduler_service.py     # 服务层状态机与 Best Fit 核心测试
│   ├── test_api.py                   # REST API 状态码与 422/404/409 严格测试
│   ├── test_concurrency_recovery.py  # 方向 A：8 线程并发、终态竞争、回滚、重启恢复
│   └── test_k8s_manifest.py          # Kubernetes 双卡 Job YAML 静态解析断言
├── docs/
│   ├── contract.md        # 契约基线（模型、状态机、调度、HTTP 契约与 4→2→1 金标准）
│   ├── kubernetes.md      # Kubernetes 演进五问说明
│   └── ai-usage.md        # AI 协作过程、实测问题与核心代码清单
├── k8s/
│   └── job-example.yaml   # batch/v1 双卡 GPU Job 示例
├── pytest.ini
├── requirements.txt
└── requirements-lock.txt  # 后端锁定依赖
```

## 2. 技术选择与实测环境

- **后端**：同步 FastAPI + SQLAlchemy 2 + Pydantic v2 + 文件型 SQLite（单 worker 运行）
- **前端**：React 18 + Vite 6（通过相对路径 `/api` 代理访问后端，无额外状态库依赖）
- **测试与验收**：pytest + FastAPI TestClient + 纯标准库 `scripts/smoke.py` + PyYAML 静态清单断言
- **本机实测版本**：
  - macOS（Apple Silicon）
  - Python `3.12.1`
  - Node `v25.4.0`
  - npm `11.7.0`

## 3. 安装依赖

在仓库根目录执行：

```bash
# 1. 创建 Python 3.12 虚拟环境并安装锁定依赖
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-lock.txt

# 2. 使用 lockfile 精确安装前端依赖
npm --prefix frontend ci
```

## 4. 启动服务与访问地址

使用**两个终端**分别启动后端（限定单 worker）和前端 Vite 开发服务器：

### 终端 1：启动后端（监听 `127.0.0.1:8000`）

```bash
# 使用默认数据库 var/platform.db
.venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port 8000 --workers 1

# 如需用全新空库演示或验收（推荐），显式指定 DB_PATH：
DB_PATH=/tmp/mini-gpu-demo.db .venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port 8000 --workers 1
```

### 终端 2：启动前端（监听 `127.0.0.1:5173`）

```bash
npm --prefix frontend run dev
```

### 访问地址

- **Web 控制台**：http://127.0.0.1:5173/
- **后端 API 根路径**：http://127.0.0.1:8000/api
- **健康检查**：http://127.0.0.1:8000/api/health（及经 Vite 代理的 http://127.0.0.1:5173/api/health）
- **OpenAPI 文档**：http://127.0.0.1:8000/docs

### `DB_PATH` 解析规则与重启恢复

`create_app(db_path=None)` 按以下顺序确定 SQLite 文件路径，并自动创建父目录：
1. 显式传入的 `db_path` 参数
2. 环境变量 `DB_PATH`
3. 仓库内默认路径 `var/platform.db`

使用同一 `DB_PATH` 停服重启时，节点种子初始化保持幂等，已提交的任务、历史节点和资源占用完整恢复。

## 5. 调度策略与任务状态机

详细契约见 [docs/contract.md](docs/contract.md)。核心规则摘要：

- **节点规格**：`node-a`（4 卡）、`node-b`（2 卡），单任务只能运行在单台节点（不可跨节点拆卡）。
- **用量推导**：不单独维护易漂移的余额计数器，每次均由该节点 `status == 'RUNNING'` 的任务 `required_gpus` 实时求和推导，终态保留历史 `node_id` 但不再占卡。
- **四态状态机**：
  - `QUEUED`（`node_id` 必为空）→ 自动调度为 `RUNNING`，或手工 `cancel` 为 `CANCELED`
  - `RUNNING`（`node_id` 非空）→ 手工 `complete` 为 `COMPLETED`，或手工 `cancel` 为 `CANCELED`
  - `COMPLETED` / `CANCELED` 为不可变终态，任何重复或交叉动作返回 `409 Conflict` 且不改变资源。
- **Best Fit + 平局规则 + 允许队列回填**：
  - 新任务先以 `QUEUED` 入库，随后按自增 `id` 升序扫描待调度队列。
  - 在满足 `available_gpus >= required_gpus` 的节点中选分配后余量最小者（Best Fit），平局按节点名升序（`node-a` 优先）。
  - **为何允许队列回填（Backfill）**：当队首大任务（例如 3 卡）因两台节点各仅余 2 卡而暂时无法调度时，若严格 FIFO 队头阻塞，后续 1 卡/2 卡小任务也会被迫空等，GPU 利用率急剧下降；允许跳过当前放不下的大任务并回填小任务，可以在不破坏单节点约束的前提下最大化集群利用率（代价值得在生产演进中配合老化权重/预留防大任务饥饿）。

## 6. 自动化测试与真实 HTTP 验收

```bash
# 运行全量自动化测试（服务层 + API + 并发/回滚/重启 + K8s YAML 静态校验）
.venv/bin/pytest -v

# 构建前端生产产物
npm --prefix frontend run build

# 启动空库后端后，运行零第三方依赖的真实 HTTP 黑盒验收脚本
python3 scripts/smoke.py --base-url http://127.0.0.1:8000
```

`scripts/smoke.py` 会先断言目标库为空（绝不删除已有任务），随后执行 `4 → 2 → 1 → 完成首任务 → 重复完成(409) → 取消第三项 → 重复取消(409)`，并在每一步由 `GET /api/tasks` 明细独立重算节点已用卡数与 `GET /api/nodes` 交叉比对。

## 7. 快速演示（4 → 2 → 1 金标准）

1. 用空 `DB_PATH` 启动后端与 Vite，打开 http://127.0.0.1:5173/，可见 `node-a` `0 / 4`、`node-b` `0 / 2`。
2. 依次提交 4 卡、2 卡、1 卡任务：前两项分别运行在 `node-a`、`node-b`，第三项显示 `排队中 (QUEUED)` 且节点列为空、仅有「取消」按钮。
3. 点击首任务「完成」：首任务转为 `已完成 (COMPLETED)`，第三项在同一事务内自动补位到 `node-a`，节点余量变为 `node-a: 3`（已用 `1 / 4`）、`node-b: 0`（已用 `2 / 2`）。
4. 点击第三项「取消」：`node-a` 已用归零（`0 / 4`）；刷新整页后所有状态与余量保持一致。

## 8. 进阶文档入口

- **平台契约基线**：[docs/contract.md](docs/contract.md)
- **Kubernetes 五问设计**：[docs/kubernetes.md](docs/kubernetes.md)
- **双卡 Job 示例清单**：[k8s/job-example.yaml](k8s/job-example.yaml)
- **AI 协作与工程复盘**：[docs/ai-usage.md](docs/ai-usage.md)

## 9. 已知限制与适用边界

1. **单 worker + 进程内锁的适用边界**：
   - `SchedulerService` 使用进程级非重入 `threading.Lock` 保护“检查容量 → 更新状态 → 队列重调度 → 提交”的事务临界区，在**单进程多线程**（`uvicorn --workers 1`）边界内已通过 8 线程并发提交、终态竞争与中途失败回滚验证。
   - **不支持多 worker / 多副本部署**：不同进程不共享 `threading.Lock`，且默认 SQLite 并发写锁粒度较粗；若开启 `--workers > 1`，不同 worker 可能读到同一份过期余量造成超卖或触发 `database is locked`。
   - **多 worker / 多副本防重复调度演进方案**：
     1. **方案一（数据库事务串行化，推荐中小规模）**：迁移至 PostgreSQL，将“扫描排队任务 → 推导节点余量 → 更新为 `RUNNING`”放在同一数据库事务内，并通过事务级咨询锁（`SELECT pg_advisory_xact_lock(<cluster_lock_key>)`）或对节点行加排他锁（`SELECT ... FROM nodes ORDER BY name FOR UPDATE`）串行化多副本写入；同时对单任务状态变更使用条件更新（`WHERE id = :id AND status = 'RUNNING'`），保证多副本并发 `complete`/`cancel` 时仅一个成功。
     2. **方案二（API 无状态 + 单活调度器，推荐大规模）**：将多副本 API 层收口为仅做任务入库（`QUEUED`）与状态查询；调度循环抽离为独立 `Scheduler` 组件，借助 Kubernetes `Lease` 或 etcd 租约实现 Leader Election（同一时刻仅 Leader 副本执行调度扫描，故障自动摘除切主），既避免多副本重复调度，又提升吞吐。
     3. **验证方法**：演进后需使用多进程并发测试（`multiprocessing` 或多 `uvicorn` 进程压测同一共享库）验证高并发提交与终态竞争下的资源守恒与零重复调度。
2. **模拟执行模型**：任务为手工完成/取消模拟，不含真实 GPU 进程托管或失败态 `FAILED`；接入真实集群的设计边界见 [docs/kubernetes.md](docs/kubernetes.md)。
3. **无远端认证与多租户隔离**：定位为本地单机演示控制台，未引入登录鉴权与配额系统。
4. **允许回填的潜在饥饿风险**：连续提交小任务可能推迟大卡数任务（如 4 卡）的启动，生产环境可引入等待时间加权（aging）或资源预留策略。
