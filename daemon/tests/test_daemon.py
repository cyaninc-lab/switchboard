"""Daemon API tests with the SDK's session readers faked (no Claude calls, no real ~/.claude)."""
import asyncio, dataclasses, json, os, sys
import pytest
from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from switchboard_daemon import app as appmod
from switchboard_daemon.store import Store


@dataclasses.dataclass
class Info:
    session_id: str
    summary: str
    last_modified: int
    cwd: str
    custom_title: str = None
    git_branch: str = None


SESSIONS = [Info("s1", "Deploy rolled back", 3, "/w/shorts-app", git_branch="fix"),
            Info("s2", "Bump Glance", 2, "/w/glance"),
            Info("s3", "Untitled", 1, "/home/u")]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(appmod.sdk, "list_sessions", lambda: list(SESSIONS))
    monkeypatch.setattr(appmod.sdk, "get_session_info", lambda sid: next((s for s in SESSIONS if s.session_id == sid), None))
    monkeypatch.setattr(appmod.sdk, "get_session_messages", lambda sid, limit=None, offset=0: [{"type": "user", "uuid": "u1", "message": "hi"}])
    monkeypatch.setattr(appmod, "CLAUDE_DIR", tmp_path / "claude")
    store = Store(str(tmp_path / "sb.db"))
    return store, tmp_path


def run(store, fn):
    async def go():
        client = TestClient(TestServer(appmod.make_app(store, "testbox")))
        await client.start_server()
        try:
            return await fn(client)
        finally:
            await client.close()
    return asyncio.run(go())


async def paired(client, store):
    code = store.new_pair_code()
    r = await client.post("/v1/pair", json={"code": code.lower(), "client_name": "laptop"})  # codes are case-insensitive
    assert r.status == 200
    return {"Authorization": "Bearer " + (await r.json())["token"]}


def test_auth_and_pairing(env):
    store, _ = env

    async def t(c):
        r = await c.get("/v1/machine")
        assert r.status == 401 and r.headers["Access-Control-Allow-Origin"] == "*"
        assert (await c.options("/v1/entries")).status == 204  # CORS preflight needs no token
        code = store.new_pair_code()
        ok = await c.post("/v1/pair", json={"code": code, "client_name": "laptop"})
        assert ok.status == 200
        again = await c.post("/v1/pair", json={"code": code})  # single use
        assert again.status == 403
        h = {"Authorization": "Bearer " + (await ok.json())["token"]}
        m = await (await c.get("/v1/machine", headers=h)).json()
        assert m["name"] == "testbox" and m["sdk"]
        assert (await c.get("/v1/machine", headers={"Authorization": "Bearer nope"})).status == 401
    run(store, t)
    assert store.clients()[0]["name"] == "laptop"
    assert store.revoke(store.clients()[0]["token_hash"][:10]) == 1


def test_expired_code_rejected(env):
    store, _ = env
    code = store.new_pair_code()
    store.db.execute("UPDATE pair_codes SET expires = 0")
    assert store.redeem(code, "x") is None


def test_tree_flow(env):
    store, tmp = env

    async def t(c):
        h = await paired(c, store)
        s = await (await c.get("/v1/sessions?q=glance", headers=h)).json()
        assert s["total"] == 1 and s["sessions"][0]["entry_id"] is None
        for q in ("s2", "claude --resume s2", "claude -r s2"):  # a resume code finds it too
            s = await (await c.get(f"/v1/sessions?q={q}", headers=h)).json()
            assert [x["session_id"] for x in s["sessions"]] == ["s2"], q

        r = await c.post("/v1/entries", headers=h, json={"session_id": "s2"})
        assert r.status == 201
        e = await r.json()
        assert e["name"] == "Bump Glance" and e["group"] == "glance" and e["state"] == "stopped"

        assert (await c.post("/v1/entries", headers=h, json={"session_id": "s2"})).status == 409
        assert appmod._default_group(os.path.expanduser("~")) == "home"
        assert (await c.post("/v1/entries", headers=h, json={"session_id": "nope"})).status == 404
        assert (await c.post("/v1/entries", headers=h, json={"new": {"cwd": "/no/such/dir"}})).status == 400

        s = await (await c.get("/v1/sessions", headers=h)).json()
        assert [x["entry_id"] is not None for x in s["sessions"]] == [False, True, False]

        p = await (await c.patch(f"/v1/entries/{e['id']}", headers=h, json={"name": "Glance updates", "group": "infra", "pinned": True, "id": "hack"})).json()
        assert p["name"] == "Glance updates" and p["group"] == "infra" and p["pinned"] and p["id"] == e["id"]

        m = await (await c.get(f"/v1/entries/{e['id']}/messages", headers=h)).json()
        assert m["messages"][0]["uuid"] == "u1"

        # a live Claude Code process holding the session -> "terminal"
        (tmp / "claude" / "sessions").mkdir(parents=True)
        from switchboard_daemon.procs import start_time
        start = start_time(os.getpid())
        (tmp / "claude" / "sessions" / "1.json").write_text(json.dumps({"pid": os.getpid(), "procStart": start, "sessionId": "s2"}))
        (tmp / "claude" / "sessions" / "2.json").write_text(json.dumps({"pid": os.getpid(), "procStart": "1", "sessionId": "s1"}))  # stale pid reuse
        es = (await (await c.get("/v1/entries", headers=h)).json())["entries"]
        assert es[0]["state"] == "terminal"

        assert (await c.delete(f"/v1/entries/{e['id']}", headers=h)).status == 204
        assert (await (await c.get("/v1/entries", headers=h)).json())["entries"] == []
        assert (await c.delete(f"/v1/entries/{e['id']}", headers=h)).status == 404
    run(store, t)


def test_exit_with_alive_check():
    import subprocess
    from switchboard_daemon.__main__ import _alive
    assert _alive(os.getpid())
    p = subprocess.Popen([sys.executable, "-c", "pass"]); p.wait()
    assert not _alive(p.pid)


def test_log_scrub_and_tail(tmp_path):
    from switchboard_daemon import logs
    assert "sk-ant-[redacted]" in logs.scrub("token sk-ant-oat01-abcdefghijklmnop leaked")
    assert "abcdefghijklmnopqrstuv" not in logs.scrub("Authorization: Bearer abcdefghijklmnopqrstuv")
    assert "hunter2pass" not in logs.scrub('{"password": "hunter2pass"}')
    logs.setup(tmp_path)
    logs.log.info("hello with sk-ant-api03-SECRETSECRET1234")
    t = logs.tail()
    assert "hello with sk-ant-[redacted]" in t and "SECRETSECRET" not in t


def test_history_is_the_latest_messages(env, monkeypatch):
    """A long session opens at its end, not its beginning (the "rolled back" view after a restart)."""
    store, _ = env
    many = [{"type": "user", "uuid": f"u{i}", "message": str(i)} for i in range(1000)]
    monkeypatch.setattr(appmod.sdk, "get_session_messages", lambda sid, limit=None, offset=0: many)
    e = store.add_entry("s2", "long", "g")

    async def t(c):
        h = await paired(c, store)
        d = await (await c.get(f"/v1/entries/{e['id']}/messages?limit=400", headers=h)).json()
        assert d["total"] == 1000 and len(d["messages"]) == 400
        assert d["messages"][0]["uuid"] == "u600" and d["messages"][-1]["uuid"] == "u999"
    run(store, t)


def test_delete_inbox_item(env):
    store, _ = env
    keep, gone = store.add_inbox("watch", "keep", "a"), store.add_inbox("watch", "gone", "b")

    async def t(client):
        h = await paired(client, store)
        assert (await client.delete(f"/v1/inbox/{gone['id']}", headers=h)).status == 204
        items = (await (await client.get("/v1/inbox", headers=h)).json())["items"]
        assert [i["title"] for i in items] == ["keep"]
        assert (await client.delete(f"/v1/inbox/{gone['id']}", headers=h)).status == 404
        assert (await client.delete(f"/v1/inbox/{keep['id']}")).status == 401  # needs pairing like everything else
    run(store, t)


def test_edit_hunks_from_the_transcript(tmp_path, monkeypatch):
    """Line numbers for diffs: the structuredPatch Claude Code writes into an Edit's tool result, read back by tool_use id."""
    import json
    from switchboard_daemon import patches
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    d = tmp_path / "projects" / "-home-u-proj"; d.mkdir(parents=True)
    hunk = {"oldStart": 210, "oldLines": 3, "newStart": 210, "newLines": 3, "lines": [" def feed(v):", "-    dash = v['dash_url']", "+    dash = v.get('dash_url')"]}
    rows = [{"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t1", "name": "Edit", "input": {}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]}, "toolUseResult": {"structuredPatch": [hunk]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t2", "content": "ok"}]}, "toolUseResult": {"stdout": "x"}}]
    (d / "s1.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n")
    assert patches.for_session("s1") == {"t1": [hunk]}
    assert patches.for_session("s1", wanted={"t2"}) == {}
    assert patches.for_session("nope") == {}
    assert patches.from_result("t9", {"structuredPatch": [hunk]}) == {"t9": [hunk]}
    assert patches.from_result("t9", {"structuredPatch": []}) == {} and patches.from_result("t9", "text") == {}


def test_listing_is_shared_and_unchanged_sessions_arent_read_again(env, monkeypatch):
    """A slow machine: clients ask again before a listing ends. Those share it, and a session whose transcript hasn't
    changed isn't looked up again (finding one lists every project folder)."""
    store, tmp = env
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp / "claude"))
    (tmp / "claude" / "projects" / "-w").mkdir(parents=True)
    for s in SESSIONS:
        (tmp / "claude" / "projects" / "-w" / f"{s.session_id}.jsonl").write_text("{}\n")
        store.add_entry(s.session_id, s.summary, "g", None, None)
    calls = []
    def info(sid):
        calls.append(sid); import time; time.sleep(0.2)
        return next((s for s in SESSIONS if s.session_id == sid), None)
    monkeypatch.setattr(appmod.sdk, "get_session_info", info)
    appmod._infos.clear()

    async def go(c):
        h = await paired(c, store)
        rs = await asyncio.gather(*[c.get("/v1/entries", headers=h) for _ in range(5)])
        assert all(r.status == 200 for r in rs) and len((await rs[0].json())["entries"]) == 3
        assert sorted(calls) == ["s1", "s2", "s3"]  # five requests, one listing
        await c.get("/v1/entries", headers=h)
        assert len(calls) == 3  # nothing changed: nothing read again
        (tmp / "claude" / "projects" / "-w" / "s2.jsonl").write_text("{}\n{}\n")
        await c.get("/v1/entries", headers=h)
        assert calls[3:] == ["s2"]
    run(store, go)
