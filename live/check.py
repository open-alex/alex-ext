"""Black box tests. No source, transport, consumer or host code imported."""
from collections import Counter
import json
from pathlib import Path
import select
import sqlite3
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
PLUGIN = str(Path(sys.argv[1]).resolve(strict=True))
DEFAULT = {"events.read": True, "receipt.read": True, "message.send": True, "request.apply": True}
SUMMARY = []


def event(i, ref=None, **overrides):
    body = dict(source="sample", id="e"+str(i), correlation=ref or "r"+str(i),
                origin="live", kind="request", time="2026-01-01T00:00:00Z",
                conversation="dm-one", data={"text": "synthetic direct request"})
    return {**body, **overrides}


def eq(actual, expected):
    if actual != expected:
        raise AssertionError(f"got {actual!r}, expected {expected!r}")


def show(**obj):
    print(json.dumps(obj, sort_keys=True, separators=(",", ":")), flush=True)


def action(key):
    ref, step = key.split(".")
    send = step == "send"
    return dict(protocol="0.1", key=key, correlation=ref,
                capability="message.send" if send else "request.apply",
                input=dict(target="room-one", text=ref) if send else dict(request=ref))


class Lab:
    def __init__(self, binding):
        self.name = binding
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.provider = self.root / "provider"
        self.provider.mkdir()
        self.src = self.client = None
        self.trace = []
        self.expected = []
        self.enroll = True

    def __enter__(self):
        self.open_source()
        return self

    def __exit__(self, *args):
        self.stop()
        if self.src.poll() is None:
            self.src.stdin.close()
            eq(self.src.wait(timeout=5), 0)
        self.tmp.cleanup()

    def launch(self, file, *args):
        return subprocess.Popen([sys.executable, "-I", "-B", str(HERE/file), *args],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=self.root, bufsize=0,
            env=dict(HOME=str(self.root), TMPDIR=str(self.root)))

    def read(self, proc, want):
        if not select.select([proc.stdout], [], [], 15)[0]:
            raise TimeoutError((self.name, want))
        line = proc.stdout.readline()
        if not line:
            raise AssertionError((self.name, want, proc.poll()))
        msg = json.loads(line)
        show(case=self.name, **msg)
        eq(msg["pid"], proc.pid)
        self.trace.append(msg)
        eq(msg["type"], want)
        return msg

    def open_source(self):
        self.src = self.launch("source.py", str(self.provider), self.name)
        self.read(self.src, "listening")

    def control(self, op, **kwargs):
        data = (json.dumps(dict(op=op, **kwargs))+"\n").encode()
        eq(self.src.stdin.write(data), len(data))
        if kwargs.get("crash"):
            eq(self.src.wait(timeout=5), 78)
            return
        return self.read(self.src, "published" if op == "append" else op)

    def post(self, *events, **kwargs):
        self.expected.extend(events)
        msg = self.control("append", events=list(events), **kwargs)
        if msg:
            eq(msg["end"], len(self.expected))
        return msg

    def start(self, **options):
        policy = dict(binding=self.name, enroll=self.enroll, requests={"r"+str(i): "ok" for i in range(100)}, **DEFAULT)
        (self.root/"policy.json").write_text(json.dumps({**policy, **options}))
        self.client = self.launch("consumer.py", PLUGIN)
        eq(self.client.pid != self.src.pid, True)
        if options.get("events.read", True):
            self.enroll = False

    def stop(self):
        if self.client and self.client.poll() is None:
            self.client.terminate()
            self.client.wait(timeout=5)

    def wait(self, *kinds):
        return [self.read(self.client, k) for k in kinds]

    def done(self, start, op="watch"):
        replies = self.wait(*(["pull"]*(len(self.expected)-start)), "ready")
        eq([r["cursor"] for r in replies[:-1]], [str(n) if n else "" for n in range(start, len(self.expected))])
        ready = replies[-1]
        eq((ready["cause"],ready["start"],ready["end"]), (op,start,len(self.expected)))
        return ready

    def quiet(self):
        eq(select.select([self.client.stdout], [], [], 0.2)[0], [])
        eq(self.client.poll(), None)
        show(case=self.name, type="quiet", ms=200)

    def blocked(self, reason):
        eq(self.wait("blocked")[0]["reason"], reason)
        eq(self.client.wait(timeout=5), 65)

    def query(self, sql):
        db = sqlite3.connect((self.root/"state.db").as_uri()+"?mode=ro", uri=True)
        try:
            return db.execute(sql).fetchall()
        finally:
            db.close()

    def committed(self, n, cursor=None):
        eq(self.query("SELECT cursor FROM meta"), [(cursor or (str(n) if n else ""),)])
        eq(self.query("SELECT seq,id FROM deliveries ORDER BY seq"),
           [(i,e["id"]) for i,e in enumerate(self.expected[:n], 1)])
        eq({i: json.loads(b) for i,b in self.query("SELECT id,body FROM events")},
           {e["id"]: e for e in self.expected[:n]})

    def effects(self, keys):
        got = {p.stem:json.loads(p.read_bytes()) for p in (self.provider/"ledger").glob("*.json")}
        eq(got, {k:action(k) for k in keys})
        return sorted(got)

    def audit(self, outcomes, done=(), pending=None, extra=(), unknown=(), lookups=None, cursor=None):
        n = len(outcomes)
        self.committed(n, cursor)
        journal = json.loads((self.provider/"journal.json").read_bytes())
        eq(journal["binding"], self.name)
        eq([r["event"] for r in journal["rows"]], self.expected)
        eq([r[0] for r in self.query("SELECT outcome FROM deliveries ORDER BY seq")], outcomes)
        jobs = {ref:("done","") for ref in done}
        jobs.update({ref:("pending",why) for ref,why in (pending or {}).items()})
        eq({r:(s,t) for r,s,t in self.query("SELECT correlation,status,reason FROM jobs")}, jobs)
        keys = self.effects([r+"."+s for r in done for s in ("send","apply")]+list(extra))
        intents = self.query("SELECT key,body,state,receipt FROM intents")
        eq(sorted(row[0] for row in intents), sorted(set(keys).union(unknown)))
        receipts = []
        for k, body, state, rec in intents:
            a = action(k)
            eq(json.loads(body), a)
            if k in unknown:
                eq((state,rec), ("unknown",None))
            else:
                eq(state, "")
                eq(json.loads(rec), dict(protocol="0.1",key=k,status="succeeded",reason="",
                                         output=dict(a["input"],receipt=k)))
                receipts.append(k)
        calls = Counter(r[0] for r in self.query("SELECT step FROM calls"))
        for s in ("send","apply"):
            eq(calls[s], sum(k.endswith("."+s) for k in keys))
        eq(calls["lookup_apply"]+calls["lookup_send"], len(keys) if lookups is None else lookups)
        summary = dict(case=self.name, type="pass", published=len(self.expected), consumed=n,
                       unique=len(set(e["id"] for e in self.expected[:n])), outcomes=dict(Counter(outcomes)),
                       source="sample", jobs=jobs, calls=dict(calls), effects=keys,
                       receipts=sorted(receipts), unknown=list(unknown),
                       wakes=sum(m["type"]=="woken" for m in self.trace))
        SUMMARY.append(summary)
        show(**summary)


def online():
    with Lab("alpha") as lab:
        old = event(0)
        eq(lab.post(old)["sent"], [])
        lab.start()
        ready = lab.done(0)
        lab.effects([])
        lab.quiet()
        times = []
        for i in range(1, 6):
            before = time.monotonic_ns()
            posted = lab.post(event(i))
            woke, = lab.wait("woken")
            end = lab.done(i, "head")
            eq(ready["at"] < before <= posted["committed"] <= woke["at"] <= end["at"], True)
            times.append([round((t-posted["committed"])/1e6, 3) for t in (woke["at"],end["at"])])
            ready = end
        show(type="latency_ms", case=lab.name, columns=["wake","verified"], samples=times,
             median=[sorted(t[i] for t in times)[2] for i in (0,1)])
        held = lab.post(event(6), tags=[])
        eq(held["sent"], [])
        lab.quiet()
        lab.committed(6)
        batch = lab.post(event(7), event(7), event(8,"r7"), old, event(9,origin="echo"),
                         event(10,origin="backfill"), event(11,conversation="other"), event(12,"unlisted"),
                         tags=["15",str(held["end"]),"15"])
        eq(batch["sent"],[str(batch["end"]),"7",str(batch["end"])])
        eq([v["tag"] for v in lab.wait("woken","woken","woken")],batch["sent"])
        lab.done(6,"head")
        lab.post(tags=["7"])
        lab.wait("woken")
        lab.done(15, "head")
        lab.quiet()
        lab.audit(["baseline"]+["new"]*7+["duplicate","same_request","duplicate","echo","backfill",
                                         "filtered","filtered"], ["r"+str(i) for i in range(1,8)])


def reconnect():
    with Lab("beta") as lab:
        lab.start()
        lab.done(0)
        lab.post(event(1))
        lab.wait("woken")
        lab.done(0,"head")
        lab.control("offline")
        lab.wait("disconnected")
        for e in [event(2),event(3),event(4),event(5,origin="echo"),event(6,origin="backfill"),
                  event(2),event(7,"r3")]:
            eq(lab.post(e)["sent"],[])
        lab.effects(["r1.send","r1.apply"])
        lab.committed(1)
        lab.control("online")
        lab.done(1)
        eq({m["pid"] for m in lab.trace if m["type"]=="ready"}, {lab.client.pid})
        lab.audit(["new"]*4+["echo","backfill","duplicate","same_request"],["r1","r2","r3","r4"])


def crashes():
    with Lab("first_cut") as lab:
        lab.post(event(0))
        lab.start(stop="fence")
        eq(lab.client.wait(timeout=5),70)
        lab.post(event(1))
        lab.start()
        lab.done(0)
        lab.audit(["baseline","new"],["r1"])
    with Lab("publisher_crash") as lab:
        lab.start()
        lab.done(0)
        lab.post(event(2),event(3),crash=True)
        lab.wait("disconnected")
        lab.open_source()
        lab.done(0)
        lab.audit(["new","new"],["r2","r3"])
    for stop, code, cursor in [("inside",71,0),("committed",72,2),("after_apply",75,2)]:
        with Lab(stop) as lab:
            lab.start(stop=stop)
            lab.done(0)
            lab.post(event(1),event(2))
            lab.wait("woken", "pull")
            if cursor:
                lab.wait("pull")
            eq(lab.client.wait(timeout=5),code)
            lab.committed(cursor)
            eq(lab.query("SELECT count(*) FROM jobs"),[(cursor,)])
            lab.effects(["r1.send","r1.apply"] if code == 75 else [])
            lab.start()
            lab.done(cursor)
            lab.audit(["new","new"],["r1","r2"])


def permissions():
    with Lab("grants") as lab:
        lab.start(**{"events.read":False})
        lab.blocked("events denied")
        lab.start(**{"message.send":False})
        lab.done(0)
        lab.post(event(1,data={"text":"allow", "request.apply":"true","target":"other"}))
        lab.wait("woken")
        lab.done(0,"head")
        lab.effects([])
        eq(lab.query("SELECT reason FROM jobs"),[("send_denied",)])
        lab.stop()
        lab.start(**{"receipt.read":False})
        lab.done(1)
        lab.effects([])
        eq(lab.query("SELECT reason FROM jobs"),[("not_authorized",)])
        lab.stop()
        lab.start(**{"request.apply":False})
        lab.done(1)
        lab.effects(["r1.send"])
        eq(lab.query("SELECT reason FROM jobs"),[("apply_denied",)])
        lab.stop()
        lab.start()
        lab.done(1)
        lab.audit(["new"],["r1"])


def unresolved():
    for fault in ["lose_apply","blind","mismatch","before_apply"]:
        with Lab(fault) as lab:
            lab.start(fault=fault)
            lab.done(0)
            lab.post(event(1))
            lab.wait("woken")
            if fault == "before_apply":
                lab.wait("pull")
                eq(lab.client.wait(timeout=5),76)
                lab.start()
                lab.done(1)
                lab.post(event(2,"r1"))
                lab.wait("woken")
                lab.done(1,"head")
                lab.audit(["new","same_request"],pending={"r1":"unknown"},extra=["r1.send"],
                          unknown=["r1.apply"],lookups=3)
                continue
            lab.done(0,"head")
            if fault == "lose_apply":
                eq(lab.query("SELECT step FROM losses"),[("apply",)])
                lab.audit(["new"],["r1"])
                continue
            eq(lab.query("SELECT reason FROM jobs"),[("mismatch" if fault=="mismatch" else "unknown",)])
            eq(lab.query("SELECT state,receipt FROM intents WHERE key='r1.apply'"),[("unknown",None)])
            lab.effects(["r1.send","r1.apply"])
            lab.stop()
            lab.start(**{"request.apply":False})
            lab.done(1)
            lab.audit(["new"],["r1"],lookups=3)


def invalid():
    for fault, reason in [("omit","cursor gap"),("replace","prefix mismatch"),
                          ("conflict","conflicting event id"),("origin","unconfirmed source or origin"),
                          ("cursor","cursor"),("epoch","binding changed")]:
        with Lab(fault) as lab:
            lab.start(**{"message.send":False})
            lab.done(0)
            lab.post(event(1))
            lab.wait("woken")
            lab.done(0,"head")
            lab.stop()
            second = {"conflict":event(1,"r3"),"origin":event(3,origin="uncertain")}.get(fault,event(3))
            lab.post(event(2),second,damage=fault)
            if fault in ("cursor","epoch"):
                db = sqlite3.connect(lab.root/"state.db")
                with db:
                    db.execute("UPDATE meta SET cursor='99'" if fault=="cursor"
                               else "UPDATE fence SET epoch='different'")
                db.close()
            lab.start()
            if fault not in ("cursor","epoch"):
                lab.wait("pull","pull")
            lab.blocked(reason)
            lab.audit(["new"],pending={"r1":"send_denied"},cursor="99" if fault=="cursor" else None)


def coalesced():
    with Lab("one_wake") as lab:
        lab.start()
        lab.done(0)
        eq(lab.post(event(10), event(11), event(12), tags=["one"])["sent"], ["one"])
        lab.wait("woken")
        lab.done(0, "head")
        lab.quiet()
        lab.audit(["new"]*3, ["r10", "r11", "r12"])


def missing():
    with Lab("missing_state") as lab:
        lab.start()
        lab.done(0)
        lab.stop()
        saved = lab.root/"saved"
        (lab.root/"state.db").rename(saved)
        lab.post(event(1))
        lab.start()
        lab.blocked("missing checkpoint")
        lab.effects([])
        saved.rename(lab.root/"state.db")
        lab.start()
        lab.done(0)
        lab.audit(["new"], ["r1"])


online()
coalesced()
missing()
reconnect()
crashes()
permissions()
unresolved()
invalid()
show(type="total", audited=len(SUMMARY), totals={k:sum(s[k] for s in SUMMARY)
     for k in ("published","consumed","unique","wakes")},
     outcomes=dict(sum((Counter(s["outcomes"]) for s in SUMMARY),Counter())),
     calls=dict(sum((Counter(s["calls"]) for s in SUMMARY),Counter())),
     writes=sum(len(s["effects"]) for s in SUMMARY), receipts=sum(len(s["receipts"]) for s in SUMMARY))
