import { API_BASE } from '@/lib/api';

export type DouyinMessageType = 'live_comment' | 'live_like' | 'live_gift' | 'live_fansclub';

export type DouyinConnection = {
  id: string;
  openId: string;
  scopes: string[];
  status: string;
  accessTokenExpiresAt: string | null;
  refreshTokenExpiresAt: string | null;
  lastError: string | null;
  createdAt: string;
  updatedAt: string;
};

export type DouyinLiveBinding = {
  id: string;
  liveRoomId: string;
  roomid: string;
  appid: string;
  liveRunId: string | null;
  status: string;
  taskStatus: Partial<Record<DouyinMessageType, string>>;
  lastError: string | null;
  callbackUrl: string;
  createdAt: string;
  updatedAt: string;
};

export type DouyinBindingInput = {
  liveRoomId: string;
  roomid: string;
  appid: string;
  accessToken: string;
  callbackSecret: string;
};

type TaskResult = { ok: boolean; error?: string };
export type DouyinTaskResponse = {
  binding: DouyinLiveBinding;
  results: Partial<Record<DouyinMessageType, TaskResult>>;
};

async function douyinFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}/api/v1/douyin${path}`, {
    ...init,
    cache: 'no-store',
    headers: { 'Content-Type': 'application/json', ...init?.headers },
  });
  if (!response.ok) {
    let detail = `请求失败（HTTP ${response.status}）`;
    try {
      const body = await response.json() as { detail?: string | Array<{ msg?: string }> };
      if (typeof body.detail === 'string') detail = body.detail;
      else if (Array.isArray(body.detail)) detail = body.detail.map((item) => item.msg).filter(Boolean).join('；') || detail;
    } catch {
      // Keep the HTTP status for a non-JSON response.
    }
    throw new Error(detail);
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

export function startDouyinOauth(): Promise<{ authorizationUrl: string; state: string; expiresAt: string }> {
  return douyinFetch('/oauth/start');
}

export function listDouyinConnections(): Promise<DouyinConnection[]> {
  return douyinFetch('/oauth/connections');
}

export function refreshDouyinConnection(id: string): Promise<DouyinConnection> {
  return douyinFetch(`/oauth/connections/${encodeURIComponent(id)}/refresh`, { method: 'POST' });
}

export function disconnectDouyinConnection(id: string): Promise<void> {
  return douyinFetch(`/oauth/connections/${encodeURIComponent(id)}`, { method: 'DELETE' });
}

export function listDouyinBindings(): Promise<DouyinLiveBinding[]> {
  return douyinFetch('/live-bindings');
}

export function saveDouyinBinding(input: DouyinBindingInput): Promise<DouyinLiveBinding> {
  return douyinFetch('/live-bindings', { method: 'POST', body: JSON.stringify(input) });
}

export function runDouyinTask(bindingId: string, action: 'start' | 'stop', messageType: DouyinMessageType): Promise<DouyinTaskResponse> {
  return douyinFetch(`/live-bindings/${encodeURIComponent(bindingId)}/tasks/${action}`, {
    method: 'POST',
    body: JSON.stringify({ messageTypes: [messageType] }),
  });
}

export function getDouyinTasks(bindingId: string): Promise<DouyinTaskResponse> {
  return douyinFetch(`/live-bindings/${encodeURIComponent(bindingId)}/tasks`);
}
