"""Claude Code can withdraw a question it asked (you sent a message while it was open): the card has to go too."""
import asyncio, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import claude_agent_sdk as sdk
from switchboard_daemon.runner import Runner, Live
from switchboard_daemon.store import Store


def test_withdrawn_question_clears_its_card(tmp_path):
    events = []
    async def broadcast(ev): events.append(ev)
    runner = Runner(Store(str(tmp_path / "s.db")), sdk, broadcast)
    lv = Live("e1", None); runner.live["e1"] = lv

    async def t():
        ask = asyncio.create_task(runner._ask(lv, "AskUserQuestion", {"questions": [{"question": "Which two?"}]}))
        while not lv.pending:
            await asyncio.sleep(0)
        rid = next(iter(lv.pending))
        ask.cancel()  # what the SDK does on Claude Code's control_cancel_request
        try:
            await ask
        except asyncio.CancelledError:
            pass
        await asyncio.sleep(0.05)
        assert not lv.pending and not lv.asks
        assert {"type": "permission_resolved", "entry": "e1", "request_id": rid, "allow": False, "by": "cancelled"} in events
    asyncio.run(t())


def test_answering_a_question_that_is_gone_clears_its_card(tmp_path):
    events = []
    async def broadcast(ev): events.append(ev)
    runner = Runner(Store(str(tmp_path / "s.db")), sdk, broadcast)
    assert asyncio.run(runner.answer("old-id", True, answers={"Which two?": "F5"})) is False  # e.g. asked before a restart
    assert events == [{"type": "permission_resolved", "entry": None, "request_id": "old-id", "allow": False, "by": "gone"}]


def test_stopping_clears_an_open_question(tmp_path):
    events = []
    async def broadcast(ev): events.append(ev)
    runner = Runner(Store(str(tmp_path / "s.db")), sdk, broadcast)
    class Client:
        async def interrupt(self): pass
    lv = Live("e1", Client()); lv.working = True; runner.live["e1"] = lv

    async def t():
        ask = asyncio.create_task(runner._ask(lv, "AskUserQuestion", {"questions": [{"question": "Which two?"}]}))
        while not lv.pending:
            await asyncio.sleep(0)
        rid = next(iter(lv.pending))
        await runner.interrupt("e1")
        await ask
        assert any(e["type"] == "permission_resolved" and e["request_id"] == rid and e["by"] == "interrupt" for e in events)
    asyncio.run(t())
