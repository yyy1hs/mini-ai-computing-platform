export class ApiError extends Error {
  constructor(message, { status = 0, isNetworkError = false, rawDetail = null } = {}) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.isNetworkError = isNetworkError;
    this.rawDetail = rawDetail;
  }
}

export function formatFastApiDetail(detail, fallbackMessage) {
  if (!detail) {
    return fallbackMessage;
  }
  if (typeof detail === 'string') {
    return detail;
  }
  if (Array.isArray(detail)) {
    const messages = detail
      .map((item) => {
        if (typeof item === 'string') {
          return item;
        }
        if (item && typeof item === 'object') {
          const loc = Array.isArray(item.loc)
            ? item.loc.filter((part) => part !== 'body').join('.')
            : '';
          const msg = item.msg || JSON.stringify(item);
          return loc ? `${loc}: ${msg}` : msg;
        }
        return String(item);
      })
      .filter(Boolean);
    return messages.length > 0 ? messages.join('；') : fallbackMessage;
  }
  if (typeof detail === 'object') {
    return JSON.stringify(detail);
  }
  return String(detail);
}

async function requestJson(path, options = {}) {
  let response;
  try {
    response = await fetch(path, {
      ...options,
      headers: {
        Accept: 'application/json',
        ...(options.body ? { 'Content-Type': 'application/json' } : {}),
        ...(options.headers || {}),
      },
    });
  } catch (err) {
    if (err && err.name === 'AbortError') {
      throw err;
    }
    throw new ApiError('无法连接后端服务，请检查服务状态或网络连通性。', {
      status: 0,
      isNetworkError: true,
    });
  }

  let body = null;
  const text = await response.text();
  if (text) {
    try {
      body = JSON.parse(text);
    } catch {
      body = { detail: text };
    }
  }

  if (!response.ok) {
    const message = formatFastApiDetail(
      body?.detail,
      `请求失败（HTTP ${response.status}）`
    );
    throw new ApiError(message, {
      status: response.status,
      isNetworkError: false,
      rawDetail: body?.detail ?? null,
    });
  }

  return body;
}

export function fetchHealth(signal) {
  return requestJson('/api/health', { method: 'GET', signal });
}

export function fetchNodes(signal) {
  return requestJson('/api/nodes', { method: 'GET', signal });
}

export function fetchTasks(statusFilter = '', signal) {
  const query = statusFilter ? `?status=${encodeURIComponent(statusFilter)}` : '';
  return requestJson(`/api/tasks${query}`, { method: 'GET', signal });
}

export function createTask(payload) {
  return requestJson('/api/tasks', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function completeTask(taskId) {
  return requestJson(`/api/tasks/${taskId}/complete`, {
    method: 'POST',
  });
}

export function cancelTask(taskId) {
  return requestJson(`/api/tasks/${taskId}/cancel`, {
    method: 'POST',
  });
}
