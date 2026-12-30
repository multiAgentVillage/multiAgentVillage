import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  buildReplayShareUrl,
  parseAccessModePayload,
  resolveAccessPermissions,
} from '../src/api/access-mode.ts';

test('parseAccessModePayload recognizes read_only strictly and defaults safely', () => {
  assert.deepEqual(parseAccessModePayload({ read_only: true }), { readOnly: true });
  assert.deepEqual(parseAccessModePayload({ read_only: false }), { readOnly: false });
  for (const value of [{ read_only: 'true' }, null, {}, { read_only: false, auth_enabled: true }]) {
    assert.deepEqual(parseAccessModePayload(value), { readOnly: true, unavailable: true });
  }
});

test('authenticated access requires a role and a well-formed server policy', () => {
  const policy = {max_requests: 12, can_delete: false};
  const user = {read_only: false, auth_enabled: true, role: 'teacher', teacher_policy: policy};
  assert.deepEqual(parseAccessModePayload(user), {readOnly:false, loginEnabled:true, role:'teacher', policy});
  assert.equal(parseAccessModePayload({...user, teacher_policy: {...policy, can_delete:'true'}}).readOnly, true);
  assert.equal(resolveAccessPermissions(false, policy).canDeleteRun, false);
  assert.equal(resolveAccessPermissions(false, {...policy, can_delete:true}).canDeleteRun, true);
  assert.equal(resolveAccessPermissions(false, policy).canConfigurePersonalModel, false);
  assert.equal(resolveAccessPermissions(true, {...policy, can_delete:true}).canDeleteRun, false);
});

test('resolveAccessPermissions keeps config browsing and replay open while blocking all writes in read-only mode', () => {
  const ro = resolveAccessPermissions(true);
  assert.equal(ro.canBrowseConfig, true);
  assert.equal(ro.canWatchReplay, true);
  assert.equal(ro.canSaveExperiment, false);
  assert.equal(ro.canCreateRun, false);
  assert.equal(ro.canDeleteRun, false);
  assert.equal(ro.canControlRun, false);
  assert.equal(ro.canPublishNotice, false);
  assert.equal(ro.canConfigurePersonalModel, false);

  const rw = resolveAccessPermissions(false);
  assert.equal(rw.canBrowseConfig, true);
  assert.equal(rw.canWatchReplay, true);
  assert.equal(rw.canSaveExperiment, true);
  assert.equal(rw.canCreateRun, true);
  assert.equal(rw.canDeleteRun, true);
  assert.equal(rw.canControlRun, true);
  assert.equal(rw.canPublishNotice, true);
  assert.equal(rw.canConfigurePersonalModel, true);
});

test('buildReplayShareUrl produces clean direct #replay/<run_id> URLs', () => {
  assert.equal(
    buildReplayShareUrl('http://203.0.113.10:8080/', '/', 'run-demo-001'),
    'http://203.0.113.10:8080/#replay/run-demo-001',
  );
  assert.equal(
    buildReplayShareUrl('http://127.0.0.1:55173', '/app/', 'run with/slash'),
    'http://127.0.0.1:55173/app/#replay/run%20with%2Fslash',
  );
});
