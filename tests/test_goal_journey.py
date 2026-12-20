import pytest

from yoai.goals import GoalManager


def test_journey(tmp_path):
    file = tmp_path / "goals.json"
    mgr = GoalManager(file)
    gid = mgr.save_plan(dict(title="行山", steps=["甲", "乙"], checked=[True, False],
                             status="active", due="2027-02-12", project_id="p"))
    first = mgr.get_goal(gid).copy()
    assert mgr.update_steps(gid, ["乙", "甲"])
    assert mgr.get_goal(gid)["checked"] == [False, True]
    with pytest.raises(ValueError):
        mgr.save_plan(first)
    mgr.update_steps(gid, ["[x] 乙", "甲", "[ ] 丙"])
    saved = GoalManager(file).get_goal(gid)
    assert saved["checked"] == [True, True, False]
    assert saved["project_id"] == "p"
    mgr.save_plan({**saved, "status": "done"})
    assert GoalManager(file).get_goal(gid)["checked"] == [True]*3


def test_invalid_stage(tmp_path):
    mgr = GoalManager(tmp_path / "goals.json")
    with pytest.raises(ValueError):
        mgr.save_plan(dict(title="test", steps=["a"], checked=[]))
    assert not mgr.list_goals()


def test_log_reorder_and_provenance(tmp_path):
    p = tmp_path / "g.json"
    mgr = GoalManager(p)
    gid = mgr.create_goal("行山", ["读", "读"])
    mgr.save_plan({**mgr.get_goal(gid), "status":"active", "checked":[False, True],
                   "evidence":{"station":"old-1", "note":"已读完", "session":"one", "run":"r"}})
    first = mgr.get_goal(gid)
    mgr.save_plan({**first, "station_ids":["old-1", "old-0"], "checked":[True, False]})
    assert "journey" not in mgr.list_goals()[0]
    log = GoalManager(p).list_goals(journey=True)[0]["journey"]
    assert len(log) == 1 and log[0]["station"] == "old-1" and log[0]["run"] == "r"
    mgr.set_status(gid, "done")
    assert mgr.get_goal(gid)["journey"][-1]["kind"] == "finish"
    mgr.set_status(gid, "active")
    assert any(e["kind"] == "finish" for e in mgr.get_goal(gid)["journey"])


def test_note_and_rest(tmp_path):
    mgr = GoalManager(tmp_path / "journey.json")
    gid = mgr.save_plan(dict(title="山", steps=["一"], checked=[False], status="active",
                             station_ids=["s"], evidence=dict(station="s", note="部分")))
    g = mgr.get_goal(gid)
    assert g["checked"] == [False] and g["journey"][0]["kind"] == "note"
    with pytest.raises(ValueError):
        mgr.save_plan({**g, "evidence":{"station":"missing", "note":"x"}})
    mgr.save_plan({**g, "paused":True})
    assert mgr.get_goal(gid)["journey"][-1]["kind"] == "pause"


def test_branch_history_preserves_progress(tmp_path):
    from yoai.goals import _route_marks
    m = GoalManager(tmp_path/"g.json")
    gid = m.save_plan(dict(title="原型", status="active", steps=["甲","乙","丙"],
                          checked=[True,False,False], station_ids=["a","b","c"]))
    first = m.get_goal(gid)
    req = dict(name="改道", reason="时间有限", lane=-1, steps=["丁","乙","戊","己"])
    m.save_plan({**first, "reroute":req})
    g = m.get_goal(gid)
    assert g["station_ids"][0] == "a" and g["station_ids"][2] == "b"
    assert _route_marks(g)[1] == .25
    assert g["journey"] == first["journey"]
    assert g["routes"][0]["steps"] == first["steps"]
    with pytest.raises(ValueError):
        m.save_plan({**first,"reroute":req})
    m.save_plan({**g, "checked":[True,True,False,False,False]})
    g = m.get_goal(gid)
    m.save_plan({**g, "reroute":dict(req, name="返回", lane=1, steps=["乙","丙"])})
    after = GoalManager(tmp_path/"g.json").get_goal(gid)
    assert len(after["routes"]) == 3
    assert after["steps"] == ["甲","丁","乙","丙"]
    assert after["station_ids"][-2:] == ["b","c"]
    assert _route_marks(after)[:3] == _route_marks(g)[:3]
    assert after["checked"] == [True,True,False,False]
    assert "routes" not in m.list_goals()[0]


def test_proposal_no_write(tmp_path):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from yoai.goals import propose_routes
    m = GoalManager(tmp_path/"g.json")
    gid = m.create_goal("出门", ["收拾"])
    goal = m.get_goal(gid)
    model = SimpleNamespace(achat=AsyncMock(return_value=SimpleNamespace(
        content='[{"name":"A","steps":["整理"]},{"name":"B","steps":["轻装"]}]')))
    options = asyncio.run(propose_routes(model,goal,"时间很少",[]))
    assert len(options) == 2 and options[0]["estimate"] == "未知"
    assert model.achat.await_args.kwargs["tools"] is None
    assert m.get_goal(gid) == goal
    model.achat.return_value.content = "invalid"
    with pytest.raises(ValueError):
        asyncio.run(propose_routes(model,goal,"时间很少",[]))
