import type { Role } from './types';

function buildHeaders(role: Role, existing?: HeadersInit, hasBody?: boolean, actorName?: string): Headers {
  const headers = new Headers(existing);
  headers.set('X-Actor-Role', role);
  headers.set('X-Actor-Name', actorName || `${role}@acme-ops.com`);
  headers.set('X-Tenant-Id', 'acme-ops');
  if (hasBody && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }
  return headers;
}

export async function apiFetch<T>(
  path: string,
  role: Role,
  options: RequestInit = {},
  actorName?: string
): Promise<T> {
  const res = await fetch(path, {
    ...options,
    headers: buildHeaders(role, options.headers, Boolean(options.body), actorName),
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(body?.detail || `HTTP ${res.status}`);
  }
  return res.json() as Promise<T>;
}

export async function apiUploadFile<T>(
  path: string,
  role: Role,
  file: File
): Promise<T> {
  const form = new FormData();
  form.append('file', file);
  const res = await fetch(path, {
    method: 'POST',
    headers: buildHeaders(role),
    body: form,
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(body?.detail || `HTTP ${res.status}`);
  }
  return res.json() as Promise<T>;
}

export async function apiDownload(path: string, role: Role, filename: string): Promise<void> {
  const res = await fetch(path, { headers: buildHeaders(role) });
  if (!res.ok) {
    const body = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(body?.detail || `HTTP ${res.status}`);
  }
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}
