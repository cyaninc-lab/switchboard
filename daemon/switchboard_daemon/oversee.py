"""Overseer sessions: a session the user marks as one can read the others, ask them and wait for the answer, answer
their permission requests and questions, interrupt or stop them, change their mode or model, and start new ones.

One tool (`oversee`), one function (`act`) that runs on the machine the target session is on: for "name@machine" the
overseer's daemon hands the same arguments to that machine's POST /v1/oversee. Only the overseer is gated (the tool
exists only in sessions marked overseer); any client of a daemon could already do all of this from the app.
"""
import asyncio, json, os, time, uuid

from . import mail
from .logs import log

READ_DEFAULT, READ_MAX = 20, 200  # messages read_session returns
CUT, CUT_FULL = 600, 20000  # characters kept of each text: a summary-sized read by default, everything when asked
ASK_WAIT = 600  # seconds an ask waits for the reply
ACTIONS = ("read", "ask", "answer", "interrupt", "stop", "remove", "restore", "mode", "model", "start")


def _lines(m, cut):
    """One transcript message as short lines: what was said, and tools as one line each (thinking left out)."""
    role = {"user": "User", "assistant": "Claude"}.get(m.get("type"), m.get("type"))
    c = (m.get("message") or {}).get("content")
    short = lambda s, n: s if len(s) <= n else s[:n] + f" … ({len(s) - n} more)"
    if isinstance(c, str):
        return [f"{role}: {short(c, cut)}"]
    out = []
    for b in c if isinstance(c, list) else []:
        t = b.get("type") if isinstance(b, dict) else None
        if t == "text" and b.get("text", "").strip():
            out.append(f"{role}: {short(b['text'], cut)}")
        elif t == "tool_use":
            out.append(f"  [{b.get('name')} {short(json.dumps(b.get('input'), ensure_ascii=False), 200)}]")
        elif t == "tool_result":
            r = b.get("content")
            r = r if isinstance(r, str) else " ".join(x.get("text", "") for x in r or [] if isinstance(x, dict))
            out.append(f"  [{'error' if b.get('is_error') else 'result'}: {short(r.strip(), 200)}]")
    return out


async def act(runner, args, by, me=None):
    """Do one overseer action on this machine. `by`: who asks ("name" or "name@machine"); `me`: the overseer's own
    entry id when it's on this machine (it may not answer its own requests). Returns (text, is_error)."""
    from .runner import pick, MODES
    op, store = str(args.get("action") or ""), runner.store
    if op not in ACTIONS:
        return f"action is one of {', '.join(ACTIONS)}.", True
    if op == "start":
        return await _start(runner, args, by)
    if op == "answer":
        rid = str(args.get("request_id") or "")
        lv = next((lv for lv in runner.live.values() if rid in lv.asks), None)
        if not lv:
            return "No open request with that id (read the session again: it may have been answered or ended).", True
        if lv.entry_id == me:
            return "That's your own request: only the user can answer it.", True
        ask, msg = lv.asks[rid], str(args.get("message") or "") or None
        name = (store.entry(lv.entry_id) or {}).get("name")
        if ask["kind"] == "question":  # AskUserQuestion: the answer goes back as the user's reply
            await runner.answer(rid, False, msg, by=by, response=msg if args.get("allow", True) and msg else None)
        else:
            await runner.answer(rid, bool(args.get("allow")), msg, by=by)
        log.info("overseer %s %s %s's %s request (%s)", by, "allowed" if args.get("allow") else "denied", name, ask["tool"], rid)
        return f'Answered "{name}"\'s {ask["tool"]} request.', False
    if op == "restore":  # back on the tree from Removed
        gone = [{**e, "group": e["grp"]} for e in store.removed_entries()]
        if not str(args.get("session") or "").strip():
            return "Removed sessions: " + (", ".join(f'"{e["name"]}"' for e in gone[:50]) or "none") + ".", False
        hit, why = pick(gone, str(args["session"]), " in Removed")
        if not hit:
            return why, True
        store.restore_entry(hit["id"])
        log.info("overseer %s restored %s to the tree", by, hit["name"])
        return f'"{hit["name"]}" is back on the tree (stopped; a message resumes it).', False
    hit, why = pick(await runner._local(None), str(args.get("session") or ""))
    if not hit:
        return why, True
    e = store.entry(hit["id"])
    if op == "read":
        return await _read(runner, e, args), False
    if e["id"] == me:
        return "That's this session.", True
    if op == "ask":
        text = str(args.get("text") or "")
        if not text.strip():
            return "The message is empty.", True
        if e["session_id"] in runner.elsewhere():
            return f'"{e["name"]}" is open in a terminal outside Switchboard, so Switchboard can\'t reach it.', True
        fut = asyncio.get_running_loop().create_future()
        ago = (runner._ask_marks(me, e["id"]) if me else args).get("unseen_ago")
        late = f"; written before they had seen your {mail.clock(time.time() - ago)} message" if isinstance(ago, (int, float)) else ""
        await runner.send(e, f'Message from the overseer session "{by}" (sent through Switchboard at {mail.clock(time.time())}{late}; it is waiting '
                             f'for your reply, which is what you say at the end of this turn):\n\n{text}',
                          origin={"from": by, "from_id": me or args.get("from_id"), "text": text, "reply": fut})
        try:
            reply = await asyncio.wait_for(asyncio.shield(fut), ASK_WAIT)
        except asyncio.TimeoutError:
            return f'"{e["name"]}" hasn\'t finished after {ASK_WAIT // 60} minutes; read it later to see its reply.', False
        if isinstance(reply, mail.Undelivered):
            return f'"{e["name"]}" didn\'t reply. {reply}', True
        return f'"{e["name"]}" replied:\n\n{reply or "(no reply text)"}', False
    if op == "interrupt":
        await runner.interrupt(e["id"])
        return f'Interrupted "{e["name"]}".', False
    if op == "stop":
        await runner.stop(e["id"], hold=True)
        return f'Stopped "{e["name"]}" (a message resumes it).', False
    if op == "remove":  # off the tree, as the app's Remove: the transcript stays, the Removed list restores it
        if runner.state(e["id"]) in ("working", "waiting"):
            return f'"{e["name"]}" is {runner.state(e["id"])}: stop it first (or let it finish).', True
        ws = [w["name"] for w in store.watches() if w.get("entry_id") == e["id"] and w.get("enabled")]
        if ws:
            return f'"{e["name"]}" has watches that wake it ({", ".join(ws)}): the user should remove or move them first.', True
        await runner.stop(e["id"], hold=True)
        store.remove_entry(e["id"])
        log.info("overseer %s removed %s from the tree", by, e["name"])
        return f'Removed "{e["name"]}" from the tree (its transcript is kept: the user can bring it back from Removed in the app).', False
    if op == "mode":
        if args.get("mode") not in MODES:
            return f"mode is one of {', '.join(sorted(MODES))}.", True
        await runner.set_mode(e["id"], args["mode"])
        await runner.broadcast({"type": "mode", "entry": e["id"], "mode": args["mode"]})
        return f'"{e["name"]}" is now in {args["mode"]} mode.', False
    model = str(args.get("model") or "") or None  # op == "model"
    await runner.set_model(e["id"], model)
    await runner.broadcast({"type": "model", "entry": e["id"], "model": model})
    return f'"{e["name"]}" now uses {model or "the default model"}.', False


async def _read(runner, e, args):
    n = max(1, min(READ_MAX, int(args.get("last") or READ_DEFAULT)))
    cut = CUT_FULL if args.get("full") else CUT
    try:
        msgs = await asyncio.to_thread(runner.sdk.get_session_messages, e["session_id"])
    except Exception:
        msgs = []  # new, nothing said yet
    plain = [m if isinstance(m, dict) else vars(m) for m in msgs]
    lines = [x for m in plain[-n:] for x in _lines(m, cut)]
    state = runner.state(e["id"]) or ("open in a terminal outside Switchboard" if e["session_id"] in runner.elsewhere() else "stopped")
    head = [f'"{e["name"]}" ({e["grp"]}, {e.get("mode") or "default"} mode): {state}. Last {min(n, len(plain))} of {len(plain)} messages:']
    lv = runner.live.get(e["id"])
    asks = [f'- request_id {a["request_id"]}: {a["kind"]} {a["tool"]} {json.dumps(a["input"], ensure_ascii=False)[:1500]}'
            for a in (lv.asks.values() if lv else [])]
    tail = ["", "Waiting for an answer (answer with action answer and its request_id):", *asks] if asks else []
    return "\n".join(head + (lines or ["(nothing yet)"]) + tail)


async def _start(runner, args, by):
    from .app import _default_group, _fill
    cwd = os.path.abspath(os.path.expanduser(str(args.get("folder") or "~")))
    if not os.path.isdir(cwd):
        return f"No folder {cwd} on this machine.", True
    prompt = str(args.get("text") or "")
    if not prompt.strip():
        return "Give the new session its task in text.", True
    body = {k: args[k] for k in ("mode", "model") if args.get(k)}
    group = _default_group(cwd)
    _fill(body, runner.store, group)
    e = runner.store.add_entry(str(uuid.uuid4()), str(args.get("name") or "").strip()[:100] or "New session", group,
                               body.get("account"), body.get("mode"), cwd=cwd, model=body.get("model"))
    await runner.send(e, f'Task from the overseer session "{by}" (sent through Switchboard; to report back, use the switchboard '
                         f'message_session tool with session "{by}"):\n\n{prompt}', origin={"from": by})
    return f'Started "{e["name"]}" (id {e["id"]}) in {cwd}; it is working on the task. Read or ask it by name.', False
