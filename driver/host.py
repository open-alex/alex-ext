"""One serial pass over a synthetic inbox. Only this process owns policy and state."""
import datetime
import json
import os
from pathlib import Path
import select
import sqlite3
import subprocess
import sys
import tempfile
import time

PROTOCOL = "0.1"
MCP = "2025-06-18"
MANIFEST = dict(protocol=PROTOCOL, name="sample", version="1.0.0", source="sample",
                capabilities=["events.read", "message.send", "request.apply", "receipt.read"])
TOOLS = {"manifest", "events_next", "action_apply", "action_lookup"}


def require(condition):
    if not condition:
        raise ValueError("invalid peer response")


def rpc(binary, tool, args, grant="", fault=""):
    """A fresh local stdio session for one tool. No inherited credentials."""
    command = [binary]
    env = {}
    if grant:
        command.extend(["--data-root", str(Path("provider").resolve(strict=True))])
        env["LAB_GRANT"] = grant
    if fault:
        env["LAB_FAULT"] = fault
    with tempfile.TemporaryDirectory(prefix="session-") as work:
        env.update(HOME=work, TMPDIR=work)
        return session(command, work, env, tool, args)


def session(command, work, env, tool, args):
    deadline = time.monotonic() + 5
    with subprocess.Popen(command, cwd=work, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, bufsize=0) as process:
        def exchange(method, params, number=None):
            request = dict(jsonrpc="2.0", method=method, params=params)
            if number is not None:
                request["id"] = number
            line = json.dumps(request).encode() + b"\n"
            require(len(line) <= 4096 and process.stdin.write(line) == len(line))
            if number is None:
                return
            raw = bytearray()
            while not raw.endswith(b"\n"):
                if not select.select([process.stdout], [], [], max(0, deadline-time.monotonic()))[0]:
                    raise TimeoutError
                chunk = os.read(process.stdout.fileno(), 8192)
                if not chunk:
                    raise EOFError
                raw.extend(chunk)
                require(len(raw) <= 131072)
            response = json.loads(raw)
            require(response.get("id") == number and response.get("jsonrpc") == "2.0"
                    and "result" in response and "error" not in response)
            return response["result"]

        try:
            hello = exchange("initialize", dict(protocolVersion=MCP, capabilities={},
                                                 clientInfo=dict(name="lab", version="1")), 1)
            require(hello["protocolVersion"] == MCP and "tools" in hello["capabilities"])
            exchange("notifications/initialized", {})
            listed = exchange("tools/list", {}, 2)["tools"]
            require(len(listed) == len(TOOLS) and {t["name"] for t in listed} == TOOLS)
            result = exchange("tools/call", dict(name=tool, arguments=args), 3)
            require(not result.get("isError") and len(result["content"]) == 1)
            block = result["content"][0]
            require(block["type"] == "text")
            value = json.loads(block["text"])
            require(isinstance(value, dict) and value.get("protocol") == PROTOCOL)
            return value
        finally:
            process.stdin.close()
            if process.poll() is None:
                process.kill()


SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(cursor TEXT NOT NULL);
INSERT INTO meta SELECT '' WHERE NOT EXISTS (SELECT 1 FROM meta);
CREATE TABLE IF NOT EXISTS events(source TEXT,id TEXT,body TEXT,PRIMARY KEY(source,id));
CREATE TABLE IF NOT EXISTS jobs(correlation TEXT PRIMARY KEY,status TEXT DEFAULT 'pending',
                                 reason TEXT DEFAULT '', verdict TEXT);
CREATE TABLE IF NOT EXISTS intents(key TEXT PRIMARY KEY,body TEXT,state TEXT,receipt TEXT);
CREATE TABLE IF NOT EXISTS calls(step TEXT);
CREATE TABLE IF NOT EXISTS losses(step TEXT);
"""


def ingest(db, binary):
    cursor = db.execute("SELECT cursor FROM meta").fetchone()[0]
    seen = {cursor}
    while True:
        page = rpc(binary, "events_next", dict(protocol=PROTOCOL, cursor=cursor), "events.read")
        event, after = page["event"], page["next"]
        if event is None:
            require(after == cursor)
            return
        require(isinstance(after, str) and after and after not in seen)
        seen.add(after)
        require(event["source"] == MANIFEST["source"] and event["origin"] in ("live", "echo", "backfill"))
        require(all(isinstance(event[k], str) and event[k] for k in
                    ("id", "conversation", "correlation", "kind", "time")))
        require(datetime.datetime.fromisoformat(event["time"].replace("Z", "+00:00")).tzinfo is not None)
        require(isinstance(event["data"], dict) and all(isinstance(v, str) for v in event["data"].values()))
        with db:
            new = db.execute("INSERT OR IGNORE INTO events VALUES (?,?,?)",
                             (event["source"], event["id"], json.dumps(event))).rowcount
            # The fixture has only one independently registered request and conversation.
            if (new and event["kind"] == "request" and event["origin"] == "live"
                    and event["conversation"] == "dm-one" and event["correlation"] == "r1"):
                db.execute("INSERT OR IGNORE INTO jobs(correlation) VALUES (?)", (event["correlation"],))
            db.execute("UPDATE meta SET cursor=?", (after,))
        cursor = after


def invoke(db, binary, policy, tool, args, grant):
    # A lost response says nothing about the effect. Only a lookup can resolve it.
    try:
        return rpc(binary, tool, args, grant, policy["fault"])
    except EOFError:
        if tool == "action_apply":
            with db:
                db.execute("INSERT INTO losses VALUES (?)", (args["key"].split(".")[-1],))
        return {}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError):
        return {}


def act(db, binary, policy, ref, step, fields):
    capability = "request.apply" if step == "apply" else "message.send"
    key = ref + "." + step
    body = dict(protocol=PROTOCOL, key=key, capability=capability, correlation=ref, input=fields)
    old = db.execute("SELECT body,state FROM intents WHERE key=?", (key,)).fetchone()
    if old:
        if json.loads(old[0]) != body:
            return "mismatch"
        if old[1] != "unknown":
            return old[1]
    else:
        permission = "apply" if step == "apply" else "send"
        if policy[permission] is not True:
            return permission + "_denied"
        with db:
            db.execute("INSERT INTO intents VALUES (?,?,'unknown',NULL)", (key, json.dumps(body)))
        if policy["fault"] == "before_apply" and step == "apply":
            os._exit(76)  # Intent exists, but the request never reached the peer.
        with db:
            db.execute("INSERT INTO calls VALUES (?)", (step,))
        result = invoke(db, binary, policy, "action_apply", body, capability)
        if step == "apply" and policy["crash"]:
            os._exit(75)  # Deliberately lose all host-side knowledge of the response.
        if (result.get("key") == key and result.get("status") == "failed"
                and result.get("reason") == "rejected" and result.get("output") == {}):
            with db:
                db.execute("UPDATE intents SET state='rejected',receipt=? WHERE key=?",
                           (json.dumps(result), key))
            return "rejected"

    with db:
        db.execute("INSERT INTO calls VALUES (?)", ("lookup_" + step,))
    result = invoke(db, binary, policy, "action_lookup", dict(protocol=PROTOCOL, key=key), "receipt.read")
    if not result or result.get("status") == "unknown":
        return "unknown"
    if result != dict(protocol=PROTOCOL, key=key, status="succeeded", reason="",
                      output=dict(fields, receipt=key)):
        return "mismatch"
    with db:
        db.execute("UPDATE intents SET state='',receipt=? WHERE key=?", (json.dumps(result), key))
    return ""


def review_stub(evidence):
    # Deliberately no text, target, credentials or tool handles.
    return {"ok": "pass", "no": "condition_failed"}.get(evidence, "missing_evidence")


REVIEWERS = {("reviewer", "review"): review_stub}


def run_job(db, binary, policy, ref, verdict):
    reason = act(db, binary, policy, ref, "send", dict(target="room-one", text=ref))
    if reason:
        return reason
    if verdict is None:
        reviewer = REVIEWERS.get((policy["handler"], policy["rule"]))
        if reviewer is None:
            return "binding_missing"
        # Test double. No message fields participate in this decision.
        verdict = reviewer(policy["evidence"])
        with db:
            db.execute("INSERT INTO calls VALUES ('review')")
            db.execute("UPDATE jobs SET verdict=? WHERE correlation=?", (verdict, ref))
    if verdict != "pass":
        reason = act(db, binary, policy, ref, "mention",
                     dict(target="room-one", text=verdict, mention="person-one"))
        return reason or verdict
    return act(db, binary, policy, ref, "apply", dict(request=ref))


def main(binary):
    policy = dict(send=False, apply=False, handler="", rule="", evidence="missing",
                  fault="", crash=False)
    policy.update(json.loads(Path("policy.json").read_text()))
    require(rpc(binary, "manifest", {}) == MANIFEST)
    db = sqlite3.connect("state.db")
    try:
        db.executescript(SCHEMA)
        ingest(db, binary)
        for ref, verdict in db.execute("SELECT correlation,verdict FROM jobs WHERE status='pending'").fetchall():
            reason = run_job(db, binary, policy, ref, verdict)
            with db:
                db.execute("UPDATE jobs SET status=?,reason=? WHERE correlation=?",
                           ("pending" if reason else "done", reason, ref))
    finally:
        db.close()


if __name__ == "__main__":
    main(str(Path(sys.argv[1]).resolve(strict=True)))
