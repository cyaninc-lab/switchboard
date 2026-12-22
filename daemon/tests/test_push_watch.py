"""Push watches: a local program posts events with the watch's secret; they're gathered into one wake (or inbox note)."""
import asyncio, os, re, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from test_live import setup, until
from switchboard_daemon import app as appmod, watches as wmod


def test_push_watch(tmp_path, monkeypatch):
    async def t():
        client, store, token, h, e, ws = await setup(tmp_path, monkeypatch)
        runner = client.server.app[appmod.RUNNER]
        r = await client.post("/v1/watches", headers=h, json={"name": "chat", "kind": "push", "config": {"batch_seconds": 1, "min_gap": 0},
                              "action": "wake", "entry_id": e["id"], "instructions": "Triage these Chat messages."})
        w = await r.json()
        assert r.status == 201 and w["secret"] and w["push_url"].endswith(f"/v1/watches/{w['id']}/event")
        listed = (await (await client.get("/v1/watches", headers=h)).json())["watches"]
        assert "secret" not in listed[0] and "push_url" not in listed[0]  # shown once, at creation
        url, key = f"/v1/watches/{w['id']}/event", {"Authorization": f"Bearer {w['secret']}"}
        post = lambda text, hd=key, **kw: client.post(url, headers=hd, data=text, **kw)

        # its own secret only: no secret, a wrong one, or a client token are refused; so is anything through the relay
        assert (await post("x", {})).status == 401
        assert (await post("x", {"Authorization": "Bearer nope"})).status == 401
        assert (await post("x", h)).status == 401
        assert (await post("x", {**key, "X-Switchboard-Relayed": "1"})).status == 403
        assert (await post("   ")).status == 400

        # three events close together: one wake with all of them, oldest first
        for i in (1, 2, 3):
            assert (await post(f"Steve: message {i}")).status == 202
        item, seen = await until(ws, lambda m: m["type"] == "inbox", timeout=10)
        prompt = runner.live[e["id"]].client.prompt
        assert "3 new events" in prompt and re.search(r"message 1.*message 2.*message 3", prompt, re.S) and "Triage these" in prompt
        assert sum(m["type"] == "message" and m["message"]["type"] == "user" and "Switchboard watch" in str(m) for m in seen) == 1
        assert store.watch(w["id"])["state"]["runs"] == 1

        # a busy session: events wait and join one wake that goes when it's free
        real = runner.state
        runner.state = lambda eid: "working"
        await post("during 1"); await post("during 2")
        await asyncio.sleep(2)
        assert "during" not in runner.live[e["id"]].client.prompt
        runner.state = real
        await until(ws, lambda m: m["type"] == "inbox", timeout=10)
        assert "2 new events" in runner.live[e["id"]].client.prompt and "during 1" in runner.live[e["id"]].client.prompt

        # min_gap: the next wake waits that long after the last
        assert (await client.patch(f"/v1/watches/{w['id']}", headers=h, json={"config": {"batch_seconds": 0, "min_gap": 2}})).status == 200
        watches = client.server.app[appmod.WATCHES]
        before = watches.last_push[w["id"]]
        await post("soon")
        await until(ws, lambda m: m["type"] == "inbox", timeout=10)
        assert watches.last_push[w["id"]] - before >= 2 and "soon" in runner.live[e["id"]].client.prompt  # two wakes, min_gap apart

        # over the limit: the oldest go, and the wake says so; JSON {text} works too
        monkeypatch.setattr(wmod, "PUSH_EVENTS", 3)
        await client.patch(f"/v1/watches/{w['id']}", headers=h, json={"config": {"batch_seconds": 1, "min_gap": 0}})
        for i in range(5):
            assert (await client.post(url, headers=key, json={"text": f"burst {i}"})).status == 202
        await until(ws, lambda m: m["type"] == "inbox", timeout=10)
        prompt = runner.live[e["id"]].client.prompt
        assert "2 older events were dropped" in prompt and "burst 4" in prompt and "burst 1" not in prompt

        # paused or outside its hours: refused; rotate: a new secret, the old one stops working
        await client.patch(f"/v1/watches/{w['id']}", headers=h, json={"enabled": False})
        assert (await post("x")).status == 409
        await client.patch(f"/v1/watches/{w['id']}", headers=h, json={"enabled": True, "config": {"active": {"from": "00:00", "to": "00:00"}}})  # never
        assert (await post("x")).status == 409
        new = await (await client.patch(f"/v1/watches/{w['id']}", headers=h, json={"rotate": True, "config": {}})).json()
        assert new["secret"] != w["secret"] and (await post("x")).status == 401
        assert (await post("x", {"Authorization": f"Bearer {new['secret']}"})).status == 202
        await client.post(f"/v1/watches/{w['id']}/test", headers=h)  # the Test button works for push too

        # wake: false only tells the user
        n = await (await client.post("/v1/watches", headers=h, json={"name": "build box", "kind": "push", "config": {"batch_seconds": 0, "min_gap": 0}})).json()
        await client.post(n["push_url"].split(":7878")[1], headers={"Authorization": f"Bearer {n['secret']}"}, data="disk 91% full")
        item, _ = await until(ws, lambda m: m["type"] == "inbox" and m["item"]["source"] == "build box", timeout=10)
        assert "disk 91% full" in item["item"]["body"] and not item["item"]["from_agent"]
        await client.close()
    asyncio.run(t())


def test_agent_sets_up_a_push_watch(tmp_path, monkeypatch):
    async def t():
        client, store, token, h, e, ws = await setup(tmp_path, monkeypatch)
        runner = client.server.app[appmod.RUNNER]
        tool = runner._tools(e["id"])["watch"]
        r = await tool({"action": "add", "name": "chat", "kind": "push", "instructions": "Answer Steve."})
        text = r["content"][0]["text"]
        assert not r.get("is_error"), text
        secret = re.search(r"Bearer ([\w-]+)", text).group(1)
        w = store.watches()[0]
        assert w["kind"] == "push" and "every_minutes" not in w["config"] and store.watch_secret_ok(w["id"], secret)
        assert "on each event" in (await tool({"action": "list"}))["content"][0]["text"]
        r = await tool({"action": "edit", "id": w["id"], "rotate": True})
        assert not r.get("is_error") and not store.watch_secret_ok(w["id"], secret)
        await client.close()
    asyncio.run(t())
