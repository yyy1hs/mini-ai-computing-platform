# AI 协作记录与工程复盘（AI Usage）

## 1. 实际使用的工具与协作方式

本项目在本地目录 `/Users/yang/Desktop/project_test` 中使用 **Antigravity**（代理式 AI 开发环境）按 7 阶段渐进交付，所有代码、测试、进程启停、真实 HTTP 验收与浏览器点击均在本地真实执行并核对结果。

| 阶段 | AI 参与内容 | 人工/客观验证手段 | 对应提交 |
| --- | --- | --- | --- |
| 第 1 阶段 | 初始化 `main` 基线与 `feat/mini-platform`、撰写 `docs/contract.md`、搭建 FastAPI + Vite 骨架与依赖锁文件 | 双终端实启 8000/5173，实测 `/api/health` 均返回 200 与相同 JSON | `088634a` |
| 第 2 阶段 | 先写 TDD 红灯业务测试，再实现 SQLAlchemy 2 模型、SQLite 约束与 `SchedulerService` | 7 项服务层测试先全红（`NotImplementedError`）后全绿；并在临时副本执行 Best Fit → First Fit 变异核验 | `36defb7` |
| 第 3 阶段 | 实现 Pydantic v2 严格校验、REST API 薄路由、20 项 HTTP 测试与零第三方依赖 `scripts/smoke.py` | 分别运行服务层与 API 测试；在独立临时 `DB_PATH` 的单 worker 服务上实跑 `smoke.py` 退出码 0 | `7be90f2` |
| 第 4 阶段 | 实现中文 React 控制台（即时刷新、5 秒轮询、防旧响应覆盖、FastAPI detail 适配、错误保留表单） | `npm ci` & `npm run build` 通过；通过内置真实浏览器完成 4→2→1、完成补位、取消、整页刷新、后端停服报错与重启自动恢复全流程 | `7c7100a` |
| 第 5 阶段 | 编写方向 A 4 项并发/竞争/回滚/重启测试 | `pytest` 31/31 全绿；另启真实 uvicorn 进程在同文件上停服重启（PID `2551` → `2963`）核对前后响应一致 | `9159af7` |
| 第 6 阶段 | 对照 `backend/models.py` 撰写 `docs/kubernetes.md` 五问、双卡 `k8s/job-example.yaml` 与静态校验测试 | PyYAML 解析断言 GVK、单 Pod、`Never`、`nvidia-smi -L` 及双卡 `requests/limits` 通过（32/32） | `938a02b` |
| 第 7 阶段 | 补全中文 README 与本说明，执行本地干净 clone 全量复验与 PR 正文准备 | 在 `/tmp/mini_gpu_clean_clone` 重新安装锁定依赖、跑全量 pytest、构建前端、跑 `smoke.py` 及独立空库浏览器验收 | 见最终交付 SHA |

## 2. 实际观察到的问题、修正与核验记录

以下均为本次开发与实测过程中真实发生并解决的记录：

1. **pytest 导入路径缺失（`ModuleNotFoundError: No module named 'backend'`）**
   - **现象**：第 2 阶段首次运行 `.venv/bin/pytest tests/test_scheduler_service.py` 时收集阶段直接报 `No module named 'backend'`。
   - **处理**：新增根目录 [pytest.ini](../pytest.ini) 配置 `pythonpath = .` 与 `testpaths = tests`（随提交 `36defb7` 入库），确保全新 clone 环境下无需额外设置 `PYTHONPATH` 即可直接执行 `pytest`。

2. **Best Fit vs First Fit 变异验证（防止“假绿测试”）**
   - **现象与验证**：在独立临时副本 `/tmp/mini_gpu_bestfit_mutation` 中将 `backend/service.py` 的 Best Fit 选择改为 `chosen = candidates[0]`（按节点名取第一个可行节点）。
   - **实测结果**：`test_empty_cluster_2_gpus_prefers_node_b_best_fit` 与 `test_no_split_across_nodes_and_backfill_tie_break_node_a` 精确失败，报错均为 `AssertionError: assert (1, 'RUNNING', 'node-a') == (1, <TaskStatus.RUNNING: 'RUNNING'>, 'node-b')`（2 failed, 5 passed）；切回原实现后 7/7 通过，证实测试套件能有效拦截调度算法退化。

3. **系统代理导致本机 `127.0.0.1` 请求返回 400**
   - **现象**：第 1 阶段首次在受限环境用 `curl http://127.0.0.1:8000/api/health` 时收到 `400 Direct IP access is not allowed`（受代理环境变量影响）。
   - **处理**：在 [scripts/smoke.py](../scripts/smoke.py) 中显式构造 `urllib.request.build_opener(urllib.request.ProxyHandler({}))`，确保黑盒验收脚本在配置了公司或系统 HTTP 代理的机器上仍能稳定直连本机 `127.0.0.1`。

4. **Vite 开发代理在后端停服时的错误形态**
   - **现象**：第 4 阶段浏览器验收中停止 `uvicorn`（8000）而保留 Vite（5173）时，浏览器经 Vite 代理发起的 `/api/nodes`、`/api/tasks` 收到的是代理返回的 `HTTP 500` 空响应，而非 `fetch` 抛出浏览器网络异常。
   - **实测核对**：页面顶部正确弹出 `后端连接异常：请求失败（HTTP 500）（将每 5 秒自动重试，或点击“立即刷新”）`，提交表单显示 `提交失败：请求失败（HTTP 500）` 且保留了已输入的任务名；重启同库后端后，5 秒自动轮询无需手工刷新即自动清除连接异常横幅并恢复 3 条持久化任务。

5. **Pydantic v2 严格整数与布尔/浮点边界**
   - **设计防呆**：Python 中 `isinstance(True, int)` 为 `True`，且 JSON `2.0` 在部分宽松校验下会被隐式转换为整数 `2`。在 [backend/schemas.py](../backend/schemas.py) 中采用 `StrictInt` 叠加 `mode="before"` 显式拒绝 `bool` 与非 `int` 值，并由 [tests/test_api.py](../tests/test_api.py) 的 15 组参数化非法用例（含 `true`/`false`/`"2"`/`2.0`/`1.5`/`0`/`-1`/`5` 及畸形 JSON）逐一验证均返回 `422` 且数据库零新增。

6. **任务取消状态枚举拼写对齐（`CANCELLED` → `CANCELED`）**
   - **现象**：交付前对照原题文本复核时发现，原题规定状态名为美式单 L 拼写 `CANCELED`，而初期代码按英式习惯写成了双 L `CANCELLED`。
   - **处理**：统一将后端模型/数据库 CHECK 约束、服务层、前端标签与筛选、黑盒脚本、测试与文档全部对齐为 `CANCELED`，并重跑全量测试与干净 clone 复验。

7. **依赖告警观察（未掩盖）**
   - 运行 `TestClient` 相关测试时出现 1 条 `StarletteDeprecationWarning: Using httpx with starlette.testclient is deprecated; install httpx2 instead.`（由 `starlette 1.10.0` + `httpx 0.29.0` 组合触发，不影响任何断言与功能，已在 `requirements-lock.txt` 中锁定版本保证可复现）。

## 3. 开发者必须亲自掌握的核心代码与原理

即使借助 AI 加速编码，开发者与面试者仍需能脱离工具完整讲清并手改以下四处核心逻辑：

1. **锁与事务边界**（[backend/service.py](../backend/service.py) 中的 `submit_task` / `complete_task` / `cancel_task`）：为什么必须先拿非重入 `self._lock` 再开独立 Session，为什么内部 `_reschedule_queued_tasks(session)` 绝不能再次申请锁、必须复用外层事务并在失败时整笔回滚，以及为什么这把锁覆盖不了 `--workers 2`。
2. **Best Fit + 回填 + 用量推导**（[backend/service.py](../backend/service.py) 中的 `_reschedule_queued_tasks` 与 `_compute_used_gpus_by_node`）：为什么用量由 `RUNNING` 明细动态求和而不是单独维护 `nodes.used_gpus` 字段；如果题目现场要求“将允许回填改为严格 FIFO”，应如何修改循环中的 `continue` 为 `break` 以及哪些测试会立即变红。
3. **前端过期读响应防护**（[frontend/src/App.jsx](../frontend/src/App.jsx) 中的 `loadSnapshot`、`readSeqRef` 与 `AbortController`）：如何避免较早发出的慢查询在操作后的新查询之后返回，从而把已更新的 UI 状态覆盖回旧值。
4. **Kubernetes 控制面边界**（[docs/kubernetes.md](../docs/kubernetes.md) 与 [k8s/job-example.yaml](../k8s/job-example.yaml)）：创建超时为何按确定性 `job_name` 反查并记录 `UID`，以及为何真实集群模式下本地容量表不得再做第二次选节点。
