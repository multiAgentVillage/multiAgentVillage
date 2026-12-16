"""Export a local rule-only replay using the project's town25 schedule and movement engine.

Run from a checkout with backend dependencies. No model, database or network calls.
The frontend does not create actions or calculate routes.
"""
import json
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

FRONTEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FRONTEND.parent / 'backend'))

from app.application.replay_service import project_state_to_run_view
from app.application.workbench import ReplayMetaView
from app.domain.campus_world import CampusWorld
from app.domain.commands import (
    CompleteActionCommand, ProposeActionCommand, StartRunCommand, StopRunCommand,
    ValidateConfigCommand,
)
from app.domain.configuration import default_v3_config
from app.domain.decisions import ActionProposal, ActionType
from app.domain.events import DomainEvent
from app.domain.maps import load_map_manifest
from app.domain.replay_projector import ReplayWorldState
from app.domain.run_states import RunStatus
from app.domain.world import ExecutionContext


def export():
    config = default_v3_config('town25')
    manifest = load_map_manifest(config['map_id'])
    run_id = 'town25-schedule'
    initial = ReplayWorldState.from_config_snapshot(run_id, config)
    header = SimpleNamespace(
        config_snapshot=config, run_id=run_id, experiment_id='campus-preview',
        name=config['name'], model_requests_used=0, model_requests_reserved=0,
        max_model_requests=config['budget']['max_model_requests'], created_at=None, updated_at=None,
    )
    view = project_state_to_run_view(header, initial, target_sim_time_ms=0)
    world = CampusWorld(
        run_id=run_id, status=RunStatus.DRAFT, sim_time_ms=0, run_epoch=0, last_seq=0,
        agent_ids=tuple(sorted(initial.agents)), config_snapshot=config, agents=deepcopy(initial.agents),
        locations=deepcopy(initial.locations), activities=deepcopy(initial.activities),
    )
    events = []

    def record(drafts):
        for draft in drafts:
            world.last_seq += 1
            events.append(DomainEvent(**draft.model_dump(), event_id=f'event-{world.last_seq}', seq=world.last_seq))

    def issue(method, command_class, **kwargs):
        cmd = f'cmd-{world.last_seq + 1}'
        world.set_execution_context(ExecutionContext(cmd, cmd))
        record(method(command_class(command_id=cmd, run_id=run_id, **kwargs)))

    issue(world.validate_config, ValidateConfigCommand)
    issue(world.start_run, StartRunCommand)
    pending = {a['agent_id']: list(a['schedule']) for a in config['agents']}
    # Execute only the predefined rule schedule. Every leg is validated and routed by CampusWorld.
    while True:
        deadlines = [
            agent.action_ends_at_ms if agent.action_id else pending[aid][0]['at_sim_time_ms']
            for aid, agent in world.agents.items() if agent.action_id or pending[aid]
        ]
        if not deadlines:
            break
        now = min(deadlines)
        if now > world.sim_time_ms:
            world.advance_time(now - world.sim_time_ms)
            record(world.consume_clock_events())
        for aid, agent in world.agents.items():
            if agent.action_id and agent.action_ends_at_ms <= now:
                issue(world.complete_action, CompleteActionCommand, agent_id=aid, run_epoch=world.run_epoch,
                      agent_plan_version=agent.plan_version, action_id=agent.action_id,
                      due_sim_time_ms=agent.action_ends_at_ms)
            if agent.action_id or not pending[aid] or pending[aid][0]['at_sim_time_ms'] > now:
                continue
            item = pending[aid].pop(0)
            target = item['target_location_id']
            moving = target != agent.location_id
            proposal = ActionProposal(
                agent_id=aid, action=ActionType.MOVE if moving else ActionType.WAIT, source='rule',
                target=target if moving else None, summary=manifest.spot(target).name,
            )
            issue(world.propose_action, ProposeActionCommand, run_epoch=world.run_epoch,
                  agent_plan_version=agent.plan_version, proposal=proposal, schedule_id=item['schedule_id'],
                  expires_at_sim_time_ms=now + 5000,
                  resource_revisions=((target, world.locations[target].resource_version),) if moving else ())
    issue(world.stop_run, StopRunCommand)
    meta = ReplayMetaView(
        run_id=run_id, experiment_id=header.experiment_id, name=header.name, status=world.status,
        schema_version=config['schema_version'], map_id=manifest.map_id,
        simulation_mode=config['simulation_mode'], duration_ms=world.sim_time_ms, total_seq=len(events),
        event_count=len(events), initial_state=view,
    )
    output = FRONTEND / 'dist' / 'campus-replay.json'
    output.parent.mkdir(exist_ok=True)
    data = {'map': manifest.public_view().model_dump(mode='json'), 'meta': meta.model_dump(mode='json'),
            'events': [event.model_dump(mode='json') for event in events]}
    output.write_text(json.dumps(data, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    print(f'{len(view.agents)} agents, {len(view.locations)} locations, {len(events)} events, {world.sim_time_ms} ms')


if __name__ == '__main__':
    export()
