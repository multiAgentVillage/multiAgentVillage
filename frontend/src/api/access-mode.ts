export interface TeacherPolicy {
  max_requests: number;
  can_delete: boolean;
}

export interface AccessMode {
  readOnly: boolean;
  loginEnabled?: boolean;
  role?: 'admin' | 'teacher';
  policy?: TeacherPolicy;
  unavailable?: boolean;
  wrongOrigin?: boolean;
}

export const READ_ONLY_REASON = '当前为只读演示入口，不支持保存、修改、删除或运行实验。';

export function parseAccessModePayload(raw: unknown): AccessMode {
  const blocked = { readOnly: true, unavailable: true };
  if (!raw || typeof raw !== 'object') return blocked;
  const data = raw as Record<string, unknown>;
  if (data.wrong_origin === true) return { readOnly: true, wrongOrigin: true };
  if (typeof data.read_only !== 'boolean') return blocked;
  if (!('auth_enabled' in data)) return { readOnly: data.read_only };
  if (data.auth_enabled !== true) return blocked;
  if (data.read_only) return { readOnly: true, loginEnabled: true };
  if (data.role !== 'admin' && data.role !== 'teacher') return blocked;
  const policy = data.teacher_policy as TeacherPolicy | undefined;
  if (!policy || !Number.isInteger(policy.max_requests) || policy.max_requests < 0 ||
      policy.max_requests > 100000 || typeof policy.can_delete !== 'boolean') return blocked;
  return { readOnly: false, loginEnabled: true, role: data.role, policy };
}

export interface AccessPermissions {
  canBrowseConfig: boolean;
  canWatchReplay: boolean;
  canSaveExperiment: boolean;
  canCreateRun: boolean;
  canDeleteRun: boolean;
  canControlRun: boolean;
  canPublishNotice: boolean;
  canConfigurePersonalModel: boolean;
}

export function resolveAccessPermissions(readOnly: boolean, teacher?: TeacherPolicy): AccessPermissions {
  return {
    canBrowseConfig: true,
    canWatchReplay: true,
    canSaveExperiment: !readOnly,
    canCreateRun: !readOnly,
    canDeleteRun: !readOnly && (!teacher || teacher.can_delete),
    canControlRun: !readOnly,
    canPublishNotice: !readOnly,
    canConfigurePersonalModel: !readOnly && !teacher,
  };
}

export function buildReplayShareUrl(origin: string, pathname: string, runId: string): string {
  const cleanOrigin = origin.replace(/\/+$/, '');
  const cleanPath = pathname.startsWith('/') ? pathname : `/${pathname}`;
  return `${cleanOrigin}${cleanPath}#replay/${encodeURIComponent(runId)}`;
}

export async function fetchAccessMode(signal?: AbortSignal): Promise<AccessMode> {
  try {
    const response = await fetch('/access-mode.json', {
      method: 'GET',
      cache: 'no-store',
      headers: { Accept: 'application/json' },
      signal,
    });
    if (!response.ok) return { readOnly: true, unavailable: true };
    const body: unknown = await response.json();
    return parseAccessModePayload(body);
  } catch {
    return { readOnly: true, unavailable: true };
  }
}

export async function copyTextToClipboard(text: string): Promise<boolean> {
  try {
    if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Fall back to execCommand when Clipboard API is restricted on plain HTTP origins.
  }
  if (typeof document === 'undefined') return false;
  try {
    const textarea = document.createElement('textarea');
    textarea.value = text;
    textarea.setAttribute('readonly', '');
    textarea.style.position = 'fixed';
    textarea.style.top = '-9999px';
    textarea.style.opacity = '0';
    document.body.appendChild(textarea);
    textarea.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(textarea);
    return ok;
  } catch {
    return false;
  }
}
