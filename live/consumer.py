"""Serial consumer for one trusted binding, using the reference test host."""
import datetime
import fcntl
import json
import os
from pathlib import Path
import socket
import sqlite3
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "driver")]
import host
from wire import EMPTY, SOCKET, encode, extend, frame, report


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def receive(stream):
    line = stream.readline(4097)
    if not line:
        raise EOFError
    check(len(line) <= 4096 and line.endswith(b"\n"), "framing")
    msg = json.loads(line)
    check(msg.get("v") == 1 and type(msg["v"]) is int, "version")
    if msg.get("op") == "wake":
        check(set(msg) == {"v", "op", "tag"} and isinstance(msg["tag"], str), "wake")
        report("woken", tag=msg["tag"])
    return msg


def barrier(sock, stream, binding, op):
    sock.settimeout(5)
    sock.sendall(frame(dict(v=1, binding=binding, op=op)))
    while True:
        cut = receive(stream)
        if cut["op"] != "wake":
            break  # all earlier hints covered by this cut
    check(set(cut) == {"v", "op", "binding", "epoch", "end", "digest"}
          and cut["op"] == "cut" and cut["binding"] == binding
          and isinstance(cut["epoch"], str) and cut["epoch"]
          and type(cut["end"]) is int and cut["end"] >= 0
          and isinstance(cut["digest"], str) and len(cut["digest"]) == 64, "cut")
    sock.settimeout(None)
    return cut


def initialize(db, cut):
    db.executescript("BEGIN;\n" + host.SCHEMA + """
    CREATE TABLE fence(binding TEXT, epoch TEXT, base INTEGER, initial TEXT);
    CREATE TABLE deliveries(seq INTEGER PRIMARY KEY, id TEXT, digest TEXT, outcome TEXT);
    """)
    with db:
        db.execute("INSERT INTO fence VALUES(?,?,?,?)",
                   (cut["binding"], cut["epoch"], cut["end"], cut["digest"]))


def validate(e):
    check(e["source"] == host.MANIFEST["source"] and e["origin"] in ("live", "backfill", "echo"),
          "unconfirmed source or origin")
    check(all(isinstance(e[k], str) and e[k] for k in
              ("id", "conversation", "correlation", "kind", "time")), "identity")
    check(datetime.datetime.fromisoformat(e["time"].replace("Z", "+00:00")).tzinfo is not None
          and isinstance(e["data"], dict) and all(isinstance(v, str) for v in e["data"].values()),
          "invalid event")


def record(db, event, historical, registry):
    validate(event)
    ident = (event["source"], event["id"])
    raw = encode(event)
    prior = db.execute("SELECT body FROM events WHERE source=? AND id=?", ident).fetchone()
    if prior:
        check(prior == (raw,), "conflicting event id")
        return "duplicate"
    db.execute("INSERT INTO events VALUES(?,?,?)", (*ident, raw))
    if historical:
        return "baseline"
    if event["origin"] != "live":
        return event["origin"]
    ref = event["correlation"]
    if (event["conversation"] != "dm-one" or event["kind"] != "request"
            or ref not in registry):
        return "filtered"
    new = db.execute("INSERT OR IGNORE INTO jobs(correlation) VALUES(?)", (ref,)).rowcount
    return "new" if new else "same_request"


def ingest(db, binary, policy, cut):
    binding, epoch, base, initial = db.execute("SELECT * FROM fence").fetchone()
    check(binding == cut["binding"] and epoch == cut["epoch"], "binding changed")
    cursor, = db.execute("SELECT cursor FROM meta").fetchone()
    start, last = db.execute("SELECT count(*),coalesce(max(seq),0) FROM deliveries").fetchone()
    check(start == last and cursor == (str(start) if start else "")
          and (start == 0 or start >= base) and cut["end"] >= max(base, start), "cursor")
    digest = EMPTY if not start else db.execute(
        "SELECT digest FROM deliveries WHERE seq=?", (start,)).fetchone()[0]
    if not base:
        check(initial == EMPTY, "initial prefix")
    with db:
        db.execute("BEGIN IMMEDIATE")
        for pos in range(start+1, cut["end"]+1):
            report("pull", cursor=cursor)
            page = host.rpc(binary, "events_next", dict(protocol=host.PROTOCOL, cursor=cursor),
                            "events.read")
            check(page["next"] == str(pos) and page["event"] is not None, "cursor gap")
            event = page["event"]
            digest = extend(digest, event)
            if pos == base:
                check(digest == initial, "initial prefix")
            outcome = record(db, event, pos <= base, policy["requests"])
            db.execute("INSERT INTO deliveries VALUES(?,?,?,?)", (pos, event["id"], digest, outcome))
            cursor = page["next"]
            db.execute("UPDATE meta SET cursor=?", (cursor,))
            if policy.get("stop") == "inside":
                os._exit(71)
        check(digest == cut["digest"], "prefix mismatch")
    if policy.get("stop") == "committed" and start < cut["end"]:
        os._exit(72)
    return start


def dispatch(db, binary, policy):
    # run_job independently gates send/apply. Require readback permission
    # before any write; an unresolved intent can only call lookup.
    pending = db.execute("SELECT correlation,verdict FROM jobs WHERE status='pending' ORDER BY rowid")
    for ref, verdict in pending.fetchall():
        if ref not in policy["requests"] or policy.get("receipt.read") is not True:
            reason = "not_authorized"
        else:
            plan = dict(send=policy.get("message.send") is True, apply=policy.get("request.apply") is True,
                        handler="reviewer", rule="review", evidence=policy["requests"][ref],
                        fault=policy.get("fault", ""), crash=policy.get("stop") == "after_apply")
            reason = host.run_job(db, binary, plan, ref, verdict)
        with db:
            db.execute("UPDATE jobs SET status=?,reason=? WHERE correlation=?",
                       ("pending" if reason else "done", reason, ref))


def serve(binary, policy):
    check(policy.get("events.read") is True, "events denied")
    check(host.rpc(binary, "manifest", {}) == host.MANIFEST, "manifest")
    existed = Path("state.db").exists()
    check(existed or policy.get("enroll") is True, "missing checkpoint")
    db = None
    retry = 0.01
    while True:
        try:
            with socket.socket(socket.AF_UNIX) as sock:
                sock.connect(SOCKET)
                with sock.makefile("rb") as stream:
                    op = "watch"
                    while True:
                        if op == "head":
                            check(receive(stream)["op"] == "wake", "unexpected push")
                        cut = barrier(sock, stream, policy["binding"], op)
                        if db is None:
                            db = sqlite3.connect("state.db")
                            if not existed:
                                initialize(db, cut)
                                if policy.get("stop") == "fence":
                                    os._exit(70)
                        start = ingest(db, binary, policy, cut)
                        dispatch(db, binary, policy)
                        report("ready", cause=op, start=start, end=cut["end"])
                        retry = 0.01
                        op = "head"
        except (EOFError, ConnectionError, FileNotFoundError, socket.timeout):
            if retry == 0.01:
                report("disconnected")
            time.sleep(retry)  # reconnect only; no timer reads events
            retry = min(0.25, retry*2)


if __name__ == "__main__":
    with open("consumer.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            serve(str(Path(sys.argv[1]).resolve(strict=True)), json.loads(Path("policy.json").read_bytes()))
        except (ValueError, KeyError, TypeError, sqlite3.Error) as error:
            report("blocked", reason=str(error))
            sys.exit(65)
