import type { CommandReceipt, ControlKind, DomainEvent } from '../../api/simulation.ts';

const eventsByControl: Record<ControlKind, string[]> = {
  ValidateConfig: ['ConfigValidated'], StartRun: ['RunStarted'], PauseRun: ['RunPaused'],
  ResumeRun: ['RunResumed', 'RunStarted'], StopRun: ['RunStopped'],
};

const unchangedReasons: Record<ControlKind, string> = {
  ValidateConfig: 'already_ready', StartRun: 'already_running', PauseRun: 'already_paused',
  ResumeRun: 'already_running', StopRun: 'already_finished',
};

export function findAppliedControl(events: DomainEvent[], kind: ControlKind, commandId?: string) {
  return commandId ? events.find((event) => event.causation_id === commandId && eventsByControl[kind].includes(event.type)) : undefined;
}

export function isUnchangedControl(kind: ControlKind, receipt?: CommandReceipt) {
  return receipt?.status === 'applied' && receipt.result_event_ids.length === 0 && receipt.reason === unchangedReasons[kind];
}
