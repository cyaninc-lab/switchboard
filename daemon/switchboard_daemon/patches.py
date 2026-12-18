"""Line numbers for Edit/Write diffs: Claude Code records each edit's hunks (structuredPatch) in the tool result it
writes to the transcript. get_session_messages() drops that part, so history reads it from the file itself."""
import glob, json, os


_where = {}  # session id -> its transcript: finding one lists every project folder (hundreds on a busy machine)


def _transcript(session_id):
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    if (p := _where.get((base, session_id))) and os.path.exists(p):
        return p
    found = glob.glob(os.path.join(base, "projects", "*", f"{glob.escape(session_id)}.jsonl"))
    if found:
        _where[(base, session_id)] = found[0]
    return found[0] if found else None


def stamp(path):
    """(mtime, size) of a file, to tell whether it changed; None if it isn't there."""
    try:
        st = os.stat(path) if path else None
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size) if st else None


def from_result(tool_use_id, result):
    """{tool_use_id: hunks} from one tool result (live: the SDK's tool_use_result), or {}."""
    hunks = result.get("structuredPatch") if isinstance(result, dict) else None
    return {tool_use_id: hunks} if tool_use_id and isinstance(hunks, list) and hunks else {}


def for_session(session_id, wanted=None):
    """{tool_use_id: [{oldStart, oldLines, newStart, newLines, lines}]} for the session's edits (only `wanted` ids if given)."""
    path, out = _transcript(session_id), {}
    if not path:
        return out
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if '"structuredPatch"' not in line:  # cheap skip: most lines aren't edit results
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            content = (d.get("message") or {}).get("content")
            tid = content[0].get("tool_use_id") if isinstance(content, list) and content and isinstance(content[0], dict) else None
            if wanted is None or tid in wanted:
                out |= from_result(tid, d.get("toolUseResult"))
    return out


PEER = "<cross-session-message"


def peer_message(d):
    """A message another Claude session sent this one with Claude Code's own SendMessage (a user line flagged isMeta)."""
    c = (d.get("message") or {}).get("content") if d.get("type") == "user" and d.get("isMeta") and d.get("uuid") else None
    return isinstance(c, str) and PEER in c


def with_mid_turn(session_id, msgs):
    """Put back the messages the user sent while Claude was working. Claude Code reads those between steps and stores
    them as `queued_command` attachments, which get_session_messages() drops, so history read without this lost them.
    Each goes in after the message it followed in the conversation (attachments chain to it through parentUuid)."""
    path = _transcript(session_id)
    if not path:
        return msgs
    parent, queued, seen = {}, [], set()
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if '"attachment"' not in line and PEER not in line:  # cheap skip: only these sit between the messages the SDK returns
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if peer_message(d) and d["uuid"] not in seen:  # another session's SendMessage: a meta line the SDK skips
                seen.add(d["uuid"]); queued.append((d["uuid"], d["message"]["content"]))
            if d.get("type") not in ("attachment", "user") or not d.get("uuid"):
                continue
            parent[d["uuid"]] = d.get("parentUuid")
            a = d.get("attachment") or {}
            if a.get("type") == "queued_command" and a.get("prompt") and d["uuid"] not in seen:  # Claude Code can write a line twice
                seen.add(d["uuid"]); queued.append((d["uuid"], a["prompt"]))
    if not queued:
        return msgs
    known = {m.get("uuid") for m in msgs if isinstance(m, dict)}
    after = {}  # message uuid -> the user's messages that came right after it
    for uid, prompt in queued:
        anchor, seen = parent.get(uid), set()
        while anchor and anchor not in known and anchor in parent and anchor not in seen:
            seen.add(anchor); anchor = parent[anchor]
        if anchor in known:
            after.setdefault(anchor, []).append({"type": "user", "uuid": uid, "session_id": session_id, "parent_tool_use_id": None,
                                                 "message": {"role": "user", "content": prompt}})
    out = []
    for m in msgs:
        out.append(m)
        out.extend(after.get(m.get("uuid") if isinstance(m, dict) else None, []))
    return out


def _through_compactions(parse):
    """get_session_messages() stops at a compaction (its boundary has no parent), so the conversation from before it
    vanished from history. Linking each boundary to what it followed (logicalParentUuid) shows the whole thing. A
    /compact straight after another one names a parent that was never written: then it follows the line before it."""
    def wrapped(content):
        entries = parse(content)
        seen, last = set(), None
        for d in entries:
            if d.get("subtype") == "compact_boundary" and not d.get("parentUuid") and d.get("logicalParentUuid"):
                d["parentUuid"] = d["logicalParentUuid"] if d["logicalParentUuid"] in seen else last
            if d.get("uuid") and not d.get("isSidechain"):
                seen.add(d["uuid"])
                last = d["uuid"]
        return entries
    return wrapped


try:  # ponytail: a private SDK function; if a new SDK renames it, history just starts at the last compaction again
    from claude_agent_sdk._internal import sessions as _sessions
    _sessions._parse_transcript_entries = _through_compactions(_sessions._parse_transcript_entries)
except (ImportError, AttributeError):
    pass
