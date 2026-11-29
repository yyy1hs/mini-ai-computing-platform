import { useCallback, useEffect, useRef, useState } from 'react';
import {
  ApiError,
  cancelTask,
  completeTask,
  createTask,
  fetchNodes,
  fetchTasks,
} from './api.js';

const POLL_INTERVAL_MS = 5000;

const STATUS_META = {
  RUNNING: { label: '运行中 (RUNNING)', className: 'badge badge-running' },
  QUEUED: { label: '排队中 (QUEUED)', className: 'badge badge-queued' },
  COMPLETED: { label: '已完成 (COMPLETED)', className: 'badge badge-completed' },
  CANCELLED: { label: '已取消 (CANCELLED)', className: 'badge badge-cancelled' },
};

const STATUS_FILTERS = [
  { value: '', label: '全部状态' },
  { value: 'RUNNING', label: '运行中' },
  { value: 'QUEUED', label: '排队中' },
  { value: 'COMPLETED', label: '已完成' },
  { value: 'CANCELLED', label: '已取消' },
];

function formatTime(isoString) {
  if (!isoString) return '—';
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return isoString;
  return date.toLocaleString('zh-CN', { hour12: false });
}

export default function App() {
  const [nodes, setNodes] = useState([]);
  const [tasks, setTasks] = useState([]);
  const [statusFilter, setStatusFilter] = useState('');

  const [initialLoading, setInitialLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [lastUpdated, setLastUpdated] = useState('');

  const [taskName, setTaskName] = useState('');
  const [requiredGpus, setRequiredGpus] = useState('1');
  const [submitting, setSubmitting] = useState(false);
  const [actionBusyId, setActionBusyId] = useState(null);

  // { type: 'success' | 'queued' | 'error' | 'warning', text: string } | null
  const [feedback, setFeedback] = useState(null);

  // Monotonically increasing request sequence number to drop stale/out-of-order read responses
  const readSeqRef = useRef(0);
  const abortRef = useRef(null);
  const mountedRef = useRef(true);

  const loadSnapshot = useCallback(
    async ({ silent = false, filterOverride } = {}) => {
      const effectiveFilter =
        filterOverride !== undefined ? filterOverride : statusFilter;

      const seq = ++readSeqRef.current;
      if (abortRef.current) {
        abortRef.current.abort();
      }
      const controller = new AbortController();
      abortRef.current = controller;

      if (!silent) {
        setRefreshing(true);
      }

      try {
        const [nodesData, tasksData] = await Promise.all([
          fetchNodes(controller.signal),
          fetchTasks(effectiveFilter, controller.signal),
        ]);

        if (!mountedRef.current || seq !== readSeqRef.current) {
          return;
        }

        setNodes(nodesData);
        setTasks(tasksData);
        setLoadError('');
        setLastUpdated(new Date().toLocaleTimeString('zh-CN', { hour12: false }));
      } catch (err) {
        if (err && err.name === 'AbortError') {
          return;
        }
        if (!mountedRef.current || seq !== readSeqRef.current) {
          return;
        }
        const message =
          err instanceof ApiError
            ? err.message
            : err?.message || '加载集群数据失败';
        setLoadError(message);
      } finally {
        if (mountedRef.current && seq === readSeqRef.current) {
          setInitialLoading(false);
          setRefreshing(false);
        }
      }
    },
    [statusFilter]
  );

  useEffect(() => {
    mountedRef.current = true;
    loadSnapshot({ silent: false });

    const timerId = window.setInterval(() => {
      loadSnapshot({ silent: true });
    }, POLL_INTERVAL_MS);

    return () => {
      mountedRef.current = false;
      window.clearInterval(timerId);
      if (abortRef.current) {
        abortRef.current.abort();
      }
    };
  }, [loadSnapshot]);

  async function handleSubmit(event) {
    event.preventDefault();
    if (submitting) return;

    const trimmed = taskName.trim();
    const gpusNumber = Number(requiredGpus);
    if (!trimmed) {
      setFeedback({ type: 'error', text: '请输入任务名称（去除首尾空白后 1～80 字）。' });
      return;
    }
    if (!Number.isInteger(gpusNumber) || gpusNumber < 1 || gpusNumber > 4) {
      setFeedback({ type: 'error', text: '申请 GPU 卡数必须为 1～4 的整数。' });
      return;
    }

    setSubmitting(true);
    setFeedback(null);

    try {
      const created = await createTask({
        name: trimmed,
        required_gpus: gpusNumber,
      });

      setTaskName('');
      if (created.status === 'QUEUED') {
        setFeedback({
          type: 'queued',
          text: `任务 #${created.id}「${created.name}」已提交，当前集群资源不足，已进入排队中（QUEUED）。`,
        });
      } else {
        setFeedback({
          type: 'success',
          text: `任务 #${created.id}「${created.name}」已调度至 ${created.node_name} 运行中（${created.required_gpus} 卡）。`,
        });
      }

      await loadSnapshot({ silent: false });
    } catch (err) {
      if (err instanceof ApiError && err.isNetworkError) {
        setFeedback({
          type: 'warning',
          text: '网络中断，无法确认任务是否已创建成功，请点击“立即刷新”核对任务列表，避免重复提交。',
        });
      } else {
        setFeedback({
          type: 'error',
          text: `提交失败：${err?.message || '未知错误'}`,
        });
      }
    } finally {
      setSubmitting(false);
    }
  }

  async function handleTaskAction(task, action) {
    if (actionBusyId !== null) return;
    setActionBusyId(task.id);
    setFeedback(null);

    try {
      const updated =
        action === 'complete'
          ? await completeTask(task.id)
          : await cancelTask(task.id);

      setFeedback({
        type: 'success',
        text:
          action === 'complete'
            ? `任务 #${updated.id}「${updated.name}」已标记完成，队列已同步重新调度。`
            : `任务 #${updated.id}「${updated.name}」已取消，队列与节点余量已同步刷新。`,
      });
      await loadSnapshot({ silent: false });
    } catch (err) {
      if (err instanceof ApiError && err.isNetworkError) {
        setFeedback({
          type: 'warning',
          text: '网络中断，无法确认操作结果，请刷新列表核对最新任务状态。',
        });
      } else {
        setFeedback({
          type: 'error',
          text: `操作失败：${err?.message || '未知错误'}`,
        });
      }
      await loadSnapshot({ silent: true });
    } finally {
      setActionBusyId(null);
    }
  }

  const totalGpus = nodes.reduce((sum, n) => sum + n.total_gpus, 0);
  const totalUsed = nodes.reduce((sum, n) => sum + n.used_gpus, 0);
  const totalAvailable = nodes.reduce((sum, n) => sum + n.available_gpus, 0);

  return (
    <div className="page-shell">
      <header className="top-bar">
        <div>
          <h1 className="page-title">迷你智算平台 · GPU 作业控制台</h1>
          <p className="page-subtitle">
            Best Fit 节点分配 · 允许队列回填 · 单任务单节点独占 · 每 5 秒自动同步
          </p>
        </div>
        <div className="top-bar-actions">
          <span className="sync-meta" aria-live="polite">
            {lastUpdated ? `最近同步：${lastUpdated}` : '尚未同步'}
          </span>
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => loadSnapshot({ silent: false })}
            disabled={refreshing}
          >
            {refreshing ? '刷新中...' : '立即刷新'}
          </button>
        </div>
      </header>

      {loadError && (
        <div className="alert alert-error" role="alert" data-testid="load-error-banner">
          <strong>后端连接异常：</strong>
          <span>{loadError}</span>
          <span>（将每 5 秒自动重试，或点击“立即刷新”）</span>
        </div>
      )}

      {feedback && (
        <div
          className={`alert alert-${feedback.type}`}
          role={feedback.type === 'error' || feedback.type === 'warning' ? 'alert' : 'status'}
          data-testid="feedback-banner"
        >
          {feedback.text}
        </div>
      )}

      <section className="section-block" aria-labelledby="nodes-heading">
        <div className="section-header">
          <h2 id="nodes-heading">计算节点资源</h2>
          <span className="cluster-summary">
            集群总计：已用 {totalUsed} / {totalGpus} 卡 · 可用 {totalAvailable} 卡
          </span>
        </div>

        {initialLoading && nodes.length === 0 ? (
          <div className="panel muted-box">正在加载节点状态...</div>
        ) : (
          <div className="nodes-grid">
            {nodes.map((node) => {
              const usagePct =
                node.total_gpus > 0
                  ? Math.round((node.used_gpus / node.total_gpus) * 100)
                  : 0;
              return (
                <article
                  key={node.id}
                  className="panel node-card"
                  data-testid={`node-card-${node.name}`}
                >
                  <div className="node-card-header">
                    <span className="node-name">{node.name}</span>
                    <span className={node.available_gpus === 0 ? 'pill pill-full' : 'pill pill-ok'}>
                      {node.available_gpus === 0 ? '已满载' : `可用 ${node.available_gpus} 卡`}
                    </span>
                  </div>

                  <div className="node-metrics">
                    <div>
                      <span className="metric-label">已用 / 总量</span>
                      <strong className="metric-value" data-testid={`node-used-${node.name}`}>
                        {node.used_gpus} / {node.total_gpus}
                      </strong>
                    </div>
                    <div>
                      <span className="metric-label">当前可用</span>
                      <strong className="metric-value accent" data-testid={`node-avail-${node.name}`}>
                        {node.available_gpus}
                      </strong>
                    </div>
                  </div>

                  <div
                    className="progress-track"
                    role="progressbar"
                    aria-label={`${node.name} GPU 使用率`}
                    aria-valuenow={usagePct}
                    aria-valuemin={0}
                    aria-valuemax={100}
                  >
                    <div
                      className={`progress-fill ${usagePct === 100 ? 'is-full' : ''}`}
                      style={{ width: `${usagePct}%` }}
                    />
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </section>

      <section className="section-block" aria-labelledby="submit-heading">
        <div className="panel">
          <h2 id="submit-heading" className="panel-title">
            提交 GPU 任务
          </h2>
          <form className="task-form" onSubmit={handleSubmit} noValidate>
            <div className="form-field form-field-grow">
              <label htmlFor="task-name-input">任务名称（1～80 字符）</label>
              <input
                id="task-name-input"
                name="name"
                type="text"
                maxLength={80}
                placeholder="例如：llama3-lora-train"
                value={taskName}
                onChange={(e) => setTaskName(e.target.value)}
                disabled={submitting}
                autoComplete="off"
              />
            </div>

            <div className="form-field form-field-gpu">
              <label htmlFor="task-gpus-select">申请 GPU 卡数（1～4）</label>
              <select
                id="task-gpus-select"
                name="required_gpus"
                value={requiredGpus}
                onChange={(e) => setRequiredGpus(e.target.value)}
                disabled={submitting}
              >
                <option value="1">1 卡</option>
                <option value="2">2 卡</option>
                <option value="3">3 卡</option>
                <option value="4">4 卡</option>
              </select>
            </div>

            <div className="form-submit-wrap">
              <button
                type="submit"
                className="btn btn-primary"
                disabled={submitting}
              >
                {submitting ? '提交中...' : '提交任务'}
              </button>
            </div>
          </form>
        </div>
      </section>

      <section className="section-block" aria-labelledby="tasks-heading">
        <div className="panel">
          <div className="section-header tasks-header">
            <h2 id="tasks-heading" className="panel-title">
              任务列表（按 ID 降序）
            </h2>
            <div className="filter-group">
              <label htmlFor="status-filter-select" className="sr-only">
                按状态筛选
              </label>
              <select
                id="status-filter-select"
                value={statusFilter}
                onChange={(e) => setStatusFilter(e.target.value)}
              >
                {STATUS_FILTERS.map((opt) => (
                  <option key={opt.value || 'ALL'} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>
          </div>

          {initialLoading ? (
            <div className="muted-box">正在加载任务列表...</div>
          ) : tasks.length === 0 ? (
            <div className="muted-box" data-testid="empty-tasks-state">
              {statusFilter
                ? '当前筛选条件下暂无任务。'
                : '暂无 GPU 任务，请在上方表单提交首个任务。'}
            </div>
          ) : (
            <div className="table-wrap">
              <table className="task-table">
                <thead>
                  <tr>
                    <th>ID</th>
                    <th>任务名称</th>
                    <th>卡数</th>
                    <th>状态</th>
                    <th>运行节点</th>
                    <th>创建时间</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {tasks.map((task) => {
                    const meta = STATUS_META[task.status] || {
                      label: task.status,
                      className: 'badge',
                    };
                    const isBusy = actionBusyId === task.id;
                    const canComplete = task.status === 'RUNNING';
                    const canCancel =
                      task.status === 'RUNNING' || task.status === 'QUEUED';

                    return (
                      <tr key={task.id} data-testid={`task-row-${task.id}`}>
                        <td className="mono">#{task.id}</td>
                        <td className="task-name-cell">{task.name}</td>
                        <td className="mono">{task.required_gpus} 卡</td>
                        <td>
                          <span className={meta.className}>{meta.label}</span>
                        </td>
                        <td className="mono" data-testid={`task-node-${task.id}`}>
                          {task.node_name ?? ''}
                        </td>
                        <td className="time-cell">{formatTime(task.created_at)}</td>
                        <td className="actions-cell">
                          {canComplete && (
                            <button
                              type="button"
                              className="btn btn-sm btn-success"
                              disabled={isBusy || actionBusyId !== null}
                              onClick={() => handleTaskAction(task, 'complete')}
                            >
                              {isBusy ? '处理中...' : '完成'}
                            </button>
                          )}
                          {canCancel && (
                            <button
                              type="button"
                              className="btn btn-sm btn-danger"
                              disabled={isBusy || actionBusyId !== null}
                              onClick={() => handleTaskAction(task, 'cancel')}
                            >
                              {isBusy ? '处理中...' : '取消'}
                            </button>
                          )}
                          {!canComplete && !canCancel && (
                            <span className="terminal-hint">终态</span>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </section>
    </div>
  );
}
