/** Browser requests always use the same origin; dev/nginx proxies reach api. */
export const API_PREFIX = '/api';

export class ApiError extends Error {
  readonly status?: number;
  readonly fields: { loc: (string | number)[]; msg: string }[];
  constructor(message: string, status?: number, fields: { loc: (string | number)[]; msg: string }[] = []) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.fields = fields;
  }
}

export async function apiRequest(path: string, init?: RequestInit): Promise<Response> {
  if (!path.startsWith('/')) throw new ApiError('API path must start with /');
  if (isMockMode()) return (await import('../mocks/server.ts')).mockRequest(path, init);
  const headers = new Headers(init?.headers);
  if (!headers.has('Accept')) headers.set('Accept', 'application/json');
  return fetch(`${API_PREFIX}${path}`, {
    ...init,
    headers,
  });
}

export const isMockMode = () => typeof window !== 'undefined' && new URLSearchParams(window.location.search).get('mock') === '1';
