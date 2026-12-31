"""Messages between sessions: how they read. Waiting ones live in the store's `mail` table (they outlast an interrupt,
a stop and a daemon restart); Runner.post / _deliver move them."""
import datetime, re, time

HEAD = re.compile(r'^(?=\[\d+/\d+\] Message from the session ")', re.M)  # a batch's own separators: not to be faked by a message's text


class Undelivered(str):
    """What a waiting asker gets instead of a reply: why there won't be one."""


def clock(t):
    d = datetime.datetime.fromtimestamp(t)
    return f"{d:%H:%M}" if d.date() == datetime.date.today() else f"{d:%d %b %H:%M}"


def block(m):
    """One message with its header. m: a mail row plus `reply_to`, the address that reaches its sender."""
    late = f"; written before they had seen your {clock(m['late'])} message" if m.get("late") else ""
    answer = "" if m.get("bounce") else f'; to answer, use the switchboard message_session tool with session "{m["reply_to"]}"'
    return (f'Message from the session "{m["sender"]}" ({"on another machine, " if m["remote"] else ""}sent through Switchboard at '
            f'{clock(m["sent"])}{late}{answer}):\n\n{m["text"]}')


def numbered(ms):
    return "\n\n".join(f"[{i}/{len(ms)}] {block({**m, 'text': HEAD.sub('> ', m['text'])})}" for i, m in enumerate(ms, 1))


def prompt(ms):
    """Everything waiting for a session as one prompt, oldest first."""
    if len(ms) == 1:
        return block(ms[0])
    return f"{len(ms)} messages from other sessions (sent through Switchboard; oldest first, so read them all before answering any):\n\n{numbered(ms)}"


def held(name, ms, asks):
    """message_session's answer when the recipient had already written: what they said, instead of sending."""
    out = f'NOT SENT: "{name}" wrote to you first and you hadn\'t seen it yet.'
    if ms:
        out += f" Here it is (it won't be delivered again):\n\n{numbered(ms)}"
    if asks:
        out += ("\n\nIt is also waiting for your reply to this, which arrives as your next turn (answer it there, not now):\n\n"
                + "\n\n".join(asks))
    return out + ("\n\nYour message was not sent. If it still fits, call message_session again, changed if needed; otherwise drop it. "
                  "(anyway: true sends without this check.)")
