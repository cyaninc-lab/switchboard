import json, uuid
import claude_agent_sdk as sdk
from switchboard_daemon import patches  # noqa: F401  (installs the compaction link)


def test_history_reads_through_a_compaction(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    sid = str(uuid.uuid4())
    d = tmp_path / "projects" / "-tmp"; d.mkdir(parents=True)
    u = lambda i, p, role, text, **kw: {"type": role, "uuid": i, "parentUuid": p, "sessionId": sid,
                                        "message": {"role": role, "content": text if role == "user" else [{"type": "text", "text": text}]}, **kw}
    lines = [u("a", None, "user", "before"), u("b", "a", "assistant", "old reply"),
             {"type": "system", "subtype": "compact_boundary", "uuid": "c", "parentUuid": None, "logicalParentUuid": "b", "sessionId": sid},
             u("d", "c", "user", "This session is being continued from a previous conversation…", isCompactSummary=True),
             u("e", "d", "user", "after"), u("f", "e", "assistant", "new reply")]
    (d / f"{sid}.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    texts = [m.message["content"] if isinstance(m.message["content"], str) else m.message["content"][0]["text"]
             for m in sdk.get_session_messages(sid)]
    assert texts[0] == "before" and texts[1] == "old reply" and texts[-1] == "new reply"


def test_a_compaction_whose_parent_was_never_written_follows_the_line_before(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))  # /compact right after another: logicalParentUuid isn't in the file
    sid = str(uuid.uuid4())
    d = tmp_path / "projects" / "-tmp"; d.mkdir(parents=True)
    u = lambda i, p, role, text: {"type": role, "uuid": i, "parentUuid": p, "sessionId": sid,
                                  "message": {"role": role, "content": text if role == "user" else [{"type": "text", "text": text}]}}
    lines = [u("a", None, "user", "before"), u("b", "a", "assistant", "old reply"),
             {"type": "system", "subtype": "compact_boundary", "uuid": "c", "parentUuid": None, "logicalParentUuid": "nowhere", "sessionId": sid},
             u("d", "c", "user", "after")]
    (d / f"{sid}.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    texts = [m.message["content"] if isinstance(m.message["content"], str) else m.message["content"][0]["text"]
             for m in sdk.get_session_messages(sid)]
    assert texts == ["before", "old reply", "after"]
