import type { Role } from './types';

export async function apiFetch<T>(
  path: string,
  role: Role,
  options: RequestInit = {}
): Promise<T> {
  const headers = new Headers(options.headers);
  headers.set('X-Actor-Role', role);
  headers.set('X-Actor-Name', `${role}@acme-ops.com`);
  headers.set('X-Tenant-Id', 'acme-ops');
  if (options.body && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }

  const res = await fetch(path, { ...options, headers });
  if (!res.ok) {
    const body = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(body?.detail || `HTTP ${res.status}`);
  }
  return res.json() as Promise<T>;
}
