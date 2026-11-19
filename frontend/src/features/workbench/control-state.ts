import type { CommandReceipt, ControlType, DomainEvent, RunStatus } from '../../api/simulation.ts';
export const controlLabels: Record<ControlType, string> = { ValidateConfig: '校验配置', StartRun: '启动', PauseRun: '暂停', ResumeRun: '继续', StopRun: '停止' };
export const allowed: Record<RunStatus, ControlType[]> = { DRAFT: ['ValidateConfig'], READY: ['StartRun'], RUNNING: ['PauseRun', 'StopRun'], PAUSED: ['ResumeRun', 'StopRun'], FINISHED: [], FAILED: [] };
const eventTypes: Record<ControlType, string[]> = { ValidateConfig: ['ConfigValidated'], StartRun: ['RunStarted'], PauseRun: ['RunPaused'], ResumeRun: ['RunResumed', 'RunStarted'], StopRun: ['RunStopped'] };
const noopReasons: Partial<Record<ControlType, string>> = { ValidateConfig: 'already_ready', StartRun: 'already_running', ResumeRun: 'already_running', PauseRun: 'already_paused', StopRun: 'already_finished' };
export function controlOutcome(type: ControlType, receipt: CommandReceipt | undefined, events: DomainEvent[]) {
  if (!receipt) return 'waiting';
  if (receipt.status === 'rejected') return 'rejected';
  if (receipt.status === 'applied' && receipt.result_event_ids.length === 0 && receipt.reason === noopReasons[type]) return 'noop';
  return events.some(e => e.causation_id === receipt.command_id && eventTypes[type].includes(e.type)) ? 'applied' : 'waiting';
}
