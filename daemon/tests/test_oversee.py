"""Overseer sessions: only one marked as such gets the oversee tool; it reads, answers for, asks, steers and starts others."""
import asyncio, json, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from test_live import setup, until
from switchboard_daemon import app as appmod


def test_overseer(tmp_path, monkeypatch):
    async def t():
        client, store, token, h, boss, ws = await setup(tmp_path, monkeypatch)
        runner = client.server.app[appmod.RUNNER]
        worker = await (await client.post("/v1/entries", headers=h, json={"session_id": "demo-2", "name": "glance"})).json()
        assert "oversee" not in runner._tools(boss["id"]) and boss["overseer"] is False  # not without the user's say-so
        r = await client.patch(f"/v1/entries/{boss['id']}", headers=h, json={"overseer": True})
        assert (await r.json())["overseer"] is True
        tool = runner._tools(boss["id"])["oversee"]
        run = lambda **a: tool(a)
        text = lambda r: r["content"][0]["text"]

        # the worker waits on a permission: the overseer reads it, sees the request, allows it
        await ws.send_json({"type": "send", "entry": worker["id"], "text": "please run the checks"})
        req, _ = await until(ws, lambda m: m["type"] == "permission_request")
        r = await run(action="read", session="glance")
        assert not r.get("is_error") and "waiting" in text(r) and req["request_id"] in text(r) and "git status" in text(r), text(r)
        r = await run(action="answer", request_id=req["request_id"], allow=True)
        assert not r.get("is_error"), text(r)
        m, seen = await until(ws, lambda m: m["type"] == "state" and m["entry"] == worker["id"] and m["state"] == "ready")
        assert any(x["type"] == "permission_resolved" and x["allow"] and x["by"] == boss["name"] for x in seen)
        assert "Claude: Done: please run the checks" in text(await run(action="read", session="glance", last=5))
        assert (await run(action="answer", request_id="nope", allow=True)).get("is_error")

        # a worker's question wakes the overseer with it; a permission request doesn't
        await ws.send_json({"type": "send", "entry": worker["id"], "text": "ask me"})
        q, _ = await until(ws, lambda m: m["type"] == "permission_request" and m["kind"] == "question")
        told, _ = await until(ws, lambda m: m["type"] == "message" and m["entry"] == boss["id"] and m["message"]["type"] == "user")
        body = told["message"]["message"]["content"]
        assert q["request_id"] in body and "Which database should I use?" in body and "SQLite" in body, body
        await until(ws, lambda m: m["type"] == "state" and m["entry"] == boss["id"] and m["state"] == "ready")
        await ws.send_json({"type": "permission_reply", "request_id": q["request_id"], "answers": {"Which database should I use?": "SQLite"}})
        await until(ws, lambda m: m["type"] == "state" and m["entry"] == worker["id"] and m["state"] == "ready")

        # only the overseer notifies: the others' notices stay off the phone, and it hears of permission requests too
        from switchboard_daemon import push
        desk = client.server.app[appmod.DESK]
        note = lambda eid: {"kind": "finished", "entry": eid}
        assert desk.filter(note(worker["id"])) is not None or desk.present()  # off by default
        r = await client.put("/v1/push", headers=h, json={"overseer_only": True})
        assert (await r.json())["overseer_only"] is True
        assert push.silenced(store, worker["id"]) and not push.silenced(store, boss["id"])
        assert desk.filter(note(worker["id"])) is None and desk.filter({"kind": "call", "entry": worker["id"]}) is None
        assert desk.filter({"kind": "resolved", "entry": worker["id"], "request_id": "x"})  # taking one away still works
        await ws.send_json({"type": "send", "entry": worker["id"], "text": "please run the checks"})
        p, _ = await until(ws, lambda m: m["type"] == "permission_request" and m["entry"] == worker["id"])
        told, _ = await until(ws, lambda m: m["type"] == "message" and m["entry"] == boss["id"] and m["message"]["type"] == "user")
        body = told["message"]["message"]["content"]
        assert p["request_id"] in body and "permission to use Bash" in body and "Only you notify" in body, body
        await until(ws, lambda m: m["type"] == "state" and m["entry"] == boss["id"] and m["state"] == "ready")
        await ws.send_json({"type": "permission_reply", "request_id": p["request_id"], "allow": True})
        await until(ws, lambda m: m["type"] == "state" and m["entry"] == worker["id"] and m["state"] == "ready")
        await client.put("/v1/push", headers=h, json={"overseer_only": False})
        assert not push.silenced(store, worker["id"])

        # it can't approve its own requests
        await ws.send_json({"type": "send", "entry": boss["id"], "text": "please run the checks"})
        own, _ = await until(ws, lambda m: m["type"] == "permission_request" and m["entry"] == boss["id"])
        r = await run(action="answer", request_id=own["request_id"], allow=True)
        assert r.get("is_error") and "only the user" in text(r)
        await ws.send_json({"type": "permission_reply", "request_id": own["request_id"], "allow": False})

        # ask waits for the reply; mode and model change it like the app would
        r = await run(action="ask", session="glance", text="how is it going?")
        assert not r.get("is_error") and "replied" in text(r) and len(text(r)) > 20, text(r)
        assert not (await run(action="mode", session="glance", mode="plan")).get("is_error") and store.entry(worker["id"])["mode"] == "plan"
        assert (await run(action="mode", session="glance", mode="yolo")).get("is_error")
        assert not (await run(action="stop", session="glance")).get("is_error") and runner.state(worker["id"]) is None
        assert (await run(action="interrupt", session="nobody")).get("is_error")

        # remove: off the tree (restorable), not while it has a watch that wakes it, never itself
        w = store.add_watch("Nightly", "schedule", {}, "wake", worker["id"])
        r = await run(action="remove", session="glance")
        assert r.get("is_error") and "Nightly" in text(r) and not store.entry(worker["id"])["removed"]
        store.remove_watch(w["id"])
        assert (await run(action="remove", session=boss["name"])).get("is_error")
        r = await run(action="remove", session="glance, nobody")
        assert r.get("is_error") and "Removed \"glance\"" in text(r) and store.entry(worker["id"])["removed"], text(r)
        r = await run(action="restore")
        assert '"glance"' in text(r), text(r)
        r = await run(action="restore", session="glance")
        assert not r.get("is_error") and "back on the tree" in text(r) and not store.entry(worker["id"])["removed"], text(r)
        assert (await run(action="restore", session="glance")).get("is_error")  # already back

        # start: a new session in a folder, working on its task
        r = await run(action="start", folder=str(tmp_path), text="say hello", name="helper")
        assert not r.get("is_error"), text(r)
        new = next(e for e in store.entries() if e["name"] == "helper")
        assert new["cwd"] == str(tmp_path)
        assert (await run(action="start", folder=str(tmp_path / "missing"), text="x")).get("is_error")

        # another machine's overseer acts here through the API
        r = await client.post("/v1/oversee", headers=h, json={"args": {"action": "read", "session": "helper"}, "by": "boss@fantome"})
        d = await r.json()
        assert r.status == 200 and not d["error"] and '"helper"' in d["text"], d
        await client.close()
    asyncio.run(t())
