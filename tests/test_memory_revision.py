from types import SimpleNamespace

import pytest

from yoai.knowledge import KnowledgeStore, KnowledgeError


def cmd(store, action, *ids, **kw):
    stamps = {e["id"]: e["stamp"] for e in store.snapshot()["entries"]}
    return dict(action=action, ids=list(ids), stamps=stamps, **kw)


def undo(store, i):
    v = next(v for v in store.snapshot()["versions"] if i in v["ids"])
    store.revise(cmd(store, "undo", i, version=v["id"]))


def test_correction_restart_and_forget(tmp_path):
    s = KnowledgeStore(tmp_path)
    a = s.add("偏好", "旧答案")["id"]
    s.revise(cmd(s, "correct", a, reason="偏好变化", title="现在的偏好", content="新答案"))
    s = KnowledgeStore(tmp_path)
    assert "旧答案" not in s.render_context(query="旧答案")
    assert "旧答案" not in str(s.search("旧答案"))
    assert s.get(a)["content"] == "新答案"
    undo(s, a)
    assert s.get(a)["content"] == "旧答案"
    s.update(a, content="新答案")
    s.delete(a)
    assert "旧答案" not in s.path.read_text(encoding="utf8")
    assert not KnowledgeStore(tmp_path).snapshot()["versions"]


def test_conflict_excluded_and_separated(tmp_path):
    s = KnowledgeStore(tmp_path)
    a,b = [s.add("配色", name)["id"] for name in ["深色","浅色"]]
    s.link(a,b,"source")
    s.revise(cmd(s, "pause", a,b))
    assert not s.search("配色") and not s.render_context()
    assert all(e["paused"] for e in s.snapshot()["entries"])
    s.revise(cmd(s,"separate",a,b,conditions={a:"晚上",b:"白天"}))
    assert "晚上：深色" in s.render_context() and "白天：浅色" in s.render_context()
    assert s.neighbors(a)[0]["relation"] == "source"
    undo(s,a)
    assert not s.render_context()
    undo(s,b)
    assert len(s.search("配色")) == 2


def test_merge_conserves_and_restores(tmp_path):
    s=KnowledgeStore(tmp_path)
    a,b,c=[s.add(name, name, tags=[name], scope="p")["id"] for name in ["甲","乙","丙"]]
    s.link(c,b,"depends_on")
    s.revise(cmd(s,"merge",a,b,title="新",content="新内容"))
    s=KnowledgeStore(tmp_path)
    assert s.get(a)["tags"]==["甲","乙"] and not s.get(b)
    assert s.get(a)["origins"]==[a,b]
    assert s.neighbors(c)[0]["id"]==a
    s.update(c,content="无关更新")
    undo(s,a)
    assert s.get(c)["content"]=="无关更新"
    assert s.neighbors(c)[0]["id"]==b and s.get(b)["content"]=="乙"


def test_reject_stale_cross_scope_and_invalid(tmp_path):
    s=KnowledgeStore(tmp_path)
    a,b,c=[s.add(name,name,scope=scope)["id"] for name,scope in zip("甲乙丙",["p","p","global"])]
    stale=cmd(s,"keep",a,b)
    s.update(b,content="新的")
    for request in (stale,cmd(s,"merge",a,c,title="X",content="Y"),cmd(s,"merge",a,b,title="X",content="")):
        with pytest.raises(KnowledgeError):
            s.revise(request)
        assert len(s.list_entries())==3 and s.get(b)["content"]=="新的"


@pytest.mark.asyncio
async def test_desktop_review_receipt(tmp_path):
    import sys
    from pathlib import Path
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"apps/desktop-tauri/runtime"))
    from yoai_runtime import Runtime
    s=KnowledgeStore(tmp_path)
    a=s.add("A","B")["id"]
    out=[]
    async def send(msg):
        out.append(msg)
    rt=SimpleNamespace(knowledge=s,send=send,projects=None)
    rt._ensure_agent=lambda: None
    rt._handle_knowledge=lambda typ, command:Runtime._handle_knowledge(rt,typ,command)
    rt._push_knowledge_state=lambda scope:Runtime._push_knowledge_state(rt,scope)
    request=cmd(s,"correct",a,reason="理解有误",title="C",content="D")
    await Runtime.handle(rt,dict(request,type="knowledge.revise",v=1))
    assert out[0]["command"]=="knowledge.revise" and out[0]["ok"]
    assert out[1]["versions"][0]["items"][0]["content"]=="B"
