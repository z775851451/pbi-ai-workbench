import json
from types import SimpleNamespace
import pytest
from conftest import pbi


def test_ready_requires_matching_visible_receipt(tmp_path):
    path = tmp_path/'ready.json'
    ack = dict(ok=True, token='t',item='REQ-1',spool='spool',visible=True,protocol=2)
    path.write_text(json.dumps(ack),encoding='utf-8')
    assert pbi._wait_capsule_ready(path,'t','REQ-1','spool',timeout=.1)==ack
    for update in [dict(token='old'),dict(item='other'),dict(visible=False),dict(protocol=1)]:
        path.write_text(json.dumps(dict(ack,**update)),encoding='utf-8')
        with pytest.raises(ValueError,match='did not acknowledge'):
            pbi._wait_capsule_ready(path,'t','REQ-1','spool',timeout=.01)


def test_new_starts_capsule_before_returning(workspace,monkeypatch):
    seen=[]
    def capsule(args):
        assert (workspace/'work-items/REQ-002/item.json').is_file()
        seen.append(args.item)
        return dict(ok=True,receipt=dict(visible=True,item=args.item,protocol=2))
    monkeypatch.setattr(pbi,'_capsule_live_command',capsule)
    result=pbi._execute_command(SimpleNamespace(command='new',workspace=workspace,item='REQ-002',title='任务',start_capsule=True))
    assert result['ok'] and seen==['REQ-002']


def test_sync_plan_keeps_existing_events(workspace):
    pbi.new_item(workspace,'REQ-003','任务')
    folder=workspace/'work-items/REQ-003'
    spool=workspace/'spool.jsonl';spool.write_text('',encoding='utf-8')
    (folder/'capsule-session.json').write_text(json.dumps({'spool':str(spool)}),encoding='utf-8')
    first={'event':'phase_started','phase':'init'}
    (folder/'capsule-live.jsonl').write_text(json.dumps(first)+'\n',encoding='utf-8')
    (folder/'plan.json').write_text(json.dumps({'work_items':[{'id':'WI','phase':'model','steps':[{'id':'S','name':'M'}]}]}),encoding='utf-8')
    result=pbi._capsule_live_command(SimpleNamespace(workspace=workspace,item='REQ-003',sync_plan=True))
    events=[json.loads(x) for x in (folder/'capsule-live.jsonl').read_text(encoding='utf-8').splitlines()]
    assert result['ok'] and events[0]==first
    assert any(x['event']=='step_planned' for x in events)


def test_hub_command_respects_no_ui_and_forwards_standby_ready(monkeypatch):
    monkeypatch.setenv("PBI_WORKBENCH_NO_UI", "1")
    res = pbi._hub_command(SimpleNamespace(wait_ready=1.0))
    assert res == {"ok": False, "reason": "ui_disabled"}

    monkeypatch.delenv("PBI_WORKBENCH_NO_UI", raising=False)
    monkeypatch.setattr(pbi.sys, "platform", "linux")
    assert pbi._hub_command(SimpleNamespace(wait_ready=1.0)) == {"ok": False, "reason": "windows_only"}

    monkeypatch.setattr(pbi.sys, "platform", "win32")
    monkeypatch.setattr(pbi, "_capsule_renderer", lambda: (pbi.Path("pbi_capsule_qt.py"), "spool-qt"))

    class FakeProc:
        pid = 43210

        def poll(self):
            return None

        def wait(self):
            return 0

    def fake_popen(argv, **_kwargs):
        assert "--standby" in argv
        ready_path = pbi.Path(argv[argv.index("--ready-file") + 1])
        token = argv[argv.index("--ready-token") + 1]
        ready_path.write_text(json.dumps({
            "ok": True, "standby": True, "protocol": 2, "token": token,
        }), encoding="utf-8")
        return FakeProc()

    monkeypatch.setattr(pbi.subprocess, "Popen", fake_popen)
    res = pbi._hub_command(SimpleNamespace(wait_ready=1.0))
    assert res == {"ok": True, "exit_code": 0}
