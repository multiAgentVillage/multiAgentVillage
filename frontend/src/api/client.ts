/** Browser requests always use the same origin; dev/nginx proxies reach api. */
export const API_PREFIX = '/api';

export interface FieldError {
  loc: (string | number)[];
  msg: string;
  type: string;
}

export class ApiError extends Error {
  constructor(message: string, readonly status?: number, readonly fields: FieldError[] = []) {
    super(message);
    this.name = 'ApiError';
  }
}

export async function apiRequest(path: string, init?: RequestInit): Promise<Response> {
  if (!path.startsWith('/')) throw new ApiError('API path must start with /');
  const headers = new Headers(init?.headers);
  if (!headers.has('Accept')) headers.set('Accept', 'application/json');
  if (init?.method && !['GET','HEAD'].includes(init.method.toUpperCase())) headers.set('X-Campus-Web', '1');
  const response = await fetch(`${API_PREFIX}${path}`, {
    ...init,
    headers,
  });
  if ((response.status === 401 || response.status === 403) && typeof window !== 'undefined') {
    window.dispatchEvent(new Event('campus:refresh-access'));
  }
  return response;
}
