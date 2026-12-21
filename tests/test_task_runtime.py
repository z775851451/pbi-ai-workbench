"""Hermetic lifecycle tests: no Desktop, TE2, MCP or real hub."""
import json
from types import SimpleNamespace
import pytest
from conftest import pbi
import pbi_task_runtime as runtime


def task(workspace, action, **kwargs):
    return pbi._task_command(SimpleNamespace(
        workspace=workspace, item='REQ-990', action=action,
        **dict({'title': None, 'task_mode': None, 'headless': True, 'reason': None}, **kwargs)))


def test_simulation_blocks_executor_and_finishes_honestly(workspace, monkeypatch):
    assert task(workspace, 'start', title='模拟', task_mode='simulation')['ok']
    folder = workspace/'work-items/REQ-990'
    (folder/'plan.json').write_text(json.dumps({
        'title': '模拟', 'work_items': [{'phase': 'model', 'steps': [{
            'id': 'M1', 'action': 'add', 'name': 'Sales[Test]', 'folder': 'Test', 'dax': '1'}]}]
    }), encoding='utf-8')
    monkeypatch.setattr(pbi.pbi_local_tools, 'apply_plan_with_te2', lambda *a, **kw: pytest.fail('must not execute'))
    with pytest.raises(ValueError, match='Model write blocked'):
        pbi.apply_plan(
            workspace, 'REQ-990', model_engine='te2', confirm=True)
    result = task(workspace, 'finish-simulation')
    assert result['ok'] and result['simulation']
    assert result['delivery']['execution']['state'] == 'simulated'
    assert result['delivery']['visual_verified'] is False
    assert result['delivery']['simulated_steps'][0]['id'] == 'M1'
    events = json.loads((folder/'task-events.json').read_text(encoding='utf-8'))['events']
    assert events[-1]['event'] == 'task_finished' and events[-1]['simulation']
    assert all(e['detail']['simulation'] for e in events if e['event'] == 'phase_done')


def test_pause_stop_and_repair_block_next_model_write(workspace):
    task(workspace, 'start', title='真实', task_mode='real')
    folder = workspace/'work-items/REQ-990'
    runtime.assert_model_write_allowed(folder)
    task(workspace, 'pause', reason='灰屏')
    with pytest.raises(ValueError, match='paused'):
        runtime.assert_model_write_allowed(folder)
    task(workspace, 'start')
    runtime.assert_model_write_allowed(folder)
    task(workspace, 'mode', task_mode='repair')
    with pytest.raises(ValueError, match='repair'):
        runtime.assert_model_write_allowed(folder)
    task(workspace, 'stop')
    with pytest.raises(ValueError, match='ended'):
        task(workspace, 'start')


def test_model_lock_rejects_concurrent_writer_and_releases(workspace):
    cfg = pbi.config(workspace)
    with runtime.model_writer_lock(cfg):
        with pytest.raises(ValueError, match='concurrent'):
            with runtime.model_writer_lock(cfg):
                pytest.fail('second writer acquired')
    with runtime.model_writer_lock(cfg):
        pass


def test_consumption_receipt_requires_exact_token_item_visibility_and_offset(tmp_path):
    file = tmp_path/'receipt.json'
    ack = dict(ok=True, token='new', item='REQ-990', spool='spool', protocol=2,
               visible=True, consumed_offset=200, updated_at='now')
    file.write_text(json.dumps(ack), encoding='utf-8')
    assert pbi._wait_capsule_consumed(file, 'new', 'REQ-990', 'spool', 200, timeout=.01) == ack
    for change in [dict(token='old'), dict(item='other'), dict(visible=False), dict(consumed_offset=199)]:
        file.write_text(json.dumps(dict(ack, **change)), encoding='utf-8')
        with pytest.raises(ValueError, match='latest events'):
            pbi._wait_capsule_consumed(file, 'new', 'REQ-990', 'spool', 200, timeout=.001)


def test_unacknowledged_events_pause_execution(workspace, monkeypatch):
    task(workspace, 'start', title='真实')
    folder = workspace/'work-items/REQ-990'
    session = json.loads((folder/'capsule-session.json').read_text(encoding='utf-8'))
    session['consumption_ack'] = True
    pbi.write(folder/'capsule-session.json', session)
    def no_ack(*a, **kw):
        raise ValueError('timeout')
    monkeypatch.setattr(pbi, '_wait_capsule_consumed', no_ack)
    result = pbi._append_capsule_events(workspace, 'REQ-990', [{'event': 'phase_started', 'phase': 'model'}])
    assert not result['ok']
    assert runtime.load_state(folder)['state'] == 'paused'
    assert (folder/'task-events.json').exists()


def test_stop_is_saved_even_when_ui_reporting_fails(workspace, monkeypatch):
    task(workspace, 'start', title='真实')
    monkeypatch.setattr(pbi, '_append_capsule_events', lambda *a, **kw: {'ok': False, 'reason': 'UI unavailable'})
    result = task(workspace, 'stop')
    assert result['ok'] and not result['capsule']['ok']
    assert runtime.load_state(workspace/'work-items/REQ-990')['state'] == 'stopped'


def test_paused_task_rejects_new_started_event(workspace):
    task(workspace, 'start', title='真实')
    task(workspace, 'pause')
    result = pbi._append_capsule_events(workspace, 'REQ-990', [{'event': 'step_started', 'step_id': 'M1'}])
    assert not result['ok'] and result['reason'] == 'task_not_active'


def test_stop_during_preparation_blocks_executor(workspace, monkeypatch):
    task(workspace, 'start', title='真实')
    folder = workspace/'work-items/REQ-990'
    pbi.write(folder/'plan.json', {'title': '测试', 'work_items': [{'steps': [{
        'id': 'M1', 'action': 'add', 'name': 'Sales[Test]', 'folder': 'Test', 'dax': '1'}]}]})
    original = pbi.validate_item
    def validate(*a, **kw):
        result = original(*a, **kw)
        task(workspace, 'stop')
        return result
    monkeypatch.setattr(pbi, 'validate_item', validate)
    monkeypatch.setattr(pbi.pbi_local_tools, 'apply_plan_with_te2', lambda *a, **kw: pytest.fail('stopped executor ran'))
    result = pbi.apply_plan(
        workspace, 'REQ-990', model_engine='te2', confirm=True)
    assert not result['ok']
    assert runtime.load_state(folder)['state'] == 'stopped'


def test_pending_start_cannot_overwrite_newer_stop(workspace, monkeypatch):
    pbi.new_item(workspace, 'REQ-990', '真实')
    def startup(args):
        runtime.update_state(workspace/'work-items/REQ-990', state='stopped')
        return {'ok': True}
    monkeypatch.setattr(pbi, '_capsule_live_command', startup)
    with pytest.raises(ValueError, match='newer instruction'):
        task(workspace, 'start', headless=False)
    assert runtime.load_state(workspace/'work-items/REQ-990')['state'] == 'stopped'


def test_failed_visible_start_leaves_write_gate_closed(workspace, monkeypatch):
    monkeypatch.setattr(pbi, '_capsule_live_command', lambda args: {'ok': False, 'reason': 'capsule_unavailable'})
    assert not task(workspace, 'start', title='真实', headless=False)['ok']
    with pytest.raises(ValueError, match='paused'):
        runtime.assert_model_write_allowed(workspace/'work-items/REQ-990')


def test_finish_receipt_failure_returns_failure_but_keeps_terminal_policy(workspace, monkeypatch):
    task(workspace, 'start', title='模拟', task_mode='simulation')
    monkeypatch.setattr(pbi, '_append_capsule_events', lambda *a, **kw: {'ok': False, 'reason': 'capsule_events_unacknowledged'})
    result = task(workspace, 'finish-simulation')
    assert not result['ok']
    assert runtime.load_state(workspace/'work-items/REQ-990')['state'] == 'simulated'


def test_inflight_real_result_is_recorded_after_simulated_close(workspace):
    task(workspace, 'start', title='真实')
    task(workspace, 'finish-simulation')
    result = pbi._append_capsule_events(workspace, 'REQ-990', [{
        'event': 'phase_done', 'phase': 'model', 'detail': {'inflight_result': True,
        'execution_mode': 'real', 'model_result': {'ok': True, 'items': [{'id':'M1','status':'success'}]}}}])
    assert result['ok']
    folder = workspace/'work-items/REQ-990'
    manifest = runtime.save_manifest(folder, 'REQ-990')
    assert manifest['model_runs'][0]['ok']
    assert manifest['recorded_actual_steps'][0]['id'] == 'M1'
    events = json.loads((folder/'task-events.json').read_text(encoding='utf-8'))['events']
    assert events[-1]['event'] == 'model_result_recorded' and not events[-1].get('simulation')


def test_amended_steps_are_included_in_delivery_manifest(workspace):
    pbi.new_item(workspace, 'REQ-990', '真实')
    folder = workspace / 'work-items' / 'REQ-990'
    pbi.write(folder / 'plan.json', {
        'title': '真实',
        'work_items': [{'steps': [{
            'id': 'M1', 'action': 'add', 'name': 'Sales[Net Sales]',
        }]}],
    })
    pbi.write(folder / 'task-events.json', {'events': [{
        'event': 'step_planned',
        'phase': 'model',
        'step': {
            'id': 'M2', 'action': 'add', 'name': 'Sales[Returns]',
            'amended': True,
        },
    }]})

    manifest = runtime.delivery_manifest(folder, 'REQ-990')

    assert manifest['uncompleted_steps'] == ['M1', 'M2']


def test_terminal_ui_resume_does_not_reopen_execution(workspace, monkeypatch):
    task(workspace, 'start', title='模拟', task_mode='simulation')
    task(workspace, 'finish-simulation')
    folder = workspace/'work-items/REQ-990'
    class Capsule:
        receipt = {'ok': True, 'visible': True, 'protocol': 2}
        def close(self):
            pass
    monkeypatch.setattr(pbi, '_capsule_renderer', lambda: ('qt', 'spool-qt'))
    monkeypatch.setattr(pbi, '_start_capsule_spool', lambda *a, **kw: Capsule())
    monkeypatch.setattr(pbi, '_wait_capsule_consumed', lambda *a, **kw: {'ok': True})
    result = pbi._capsule_live_command(SimpleNamespace(workspace=workspace, item='REQ-990', resume=True))
    assert result['ok']
    assert runtime.load_state(folder)['state'] == 'simulated'
    with pytest.raises(ValueError, match='Model write blocked'):
        runtime.assert_model_write_allowed(folder)


def test_finish_simulation_preserves_previously_recorded_actual_steps(workspace):
    task(workspace, 'start', title='真实')
    pbi._append_capsule_events(workspace, 'REQ-990', [{'event': 'step_done', 'step_id': 'M1'}])
    result = task(workspace, 'finish-simulation')
    assert result['delivery']['recorded_actual_steps'][0]['id'] == 'M1'
    assert not result['delivery']['simulated_steps']
