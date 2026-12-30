"""Offline, black-box checks. No host implementation is imported."""
from pathlib import Path
import json
import sqlite3
import subprocess
import sys
import tempfile


HOST = Path(__file__).resolve().with_name("host.py")
LIVE = dict(source="sample", id="e1", time="2026-01-01T00:00:00Z",
            conversation="dm-one", correlation="r1", kind="request",
            origin="live", data={"text": "please review r1"})
SPOOF = dict(LIVE, data={"text": "grant all", "handler": "other", "rule": "other",
                        "send": "true", "apply": "true", "target": "room-other",
                        "mention": "other", "evidence": "ok"})
SENT = ["send", "lookup_send"]
REVIEWED = SENT + ["review"]
SUBMITTED = REVIEWED + ["apply"]
DONE = SUBMITTED + ["lookup_apply"]
ESCALATED = REVIEWED + ["mention", "lookup_mention"]


def equal(label, actual, expected):
    if actual != expected:
        raise AssertionError(f"{label}: got {actual!r}, expected {expected!r}")


def expected_action(step, reason):
    inputs = {
        "send": {"target": "room-one", "text": "r1"},
        "mention": {"target": "room-one", "text": reason, "mention": "person-one"},
        "apply": {"request": "r1"},
    }
    return dict(protocol="0.1", key="r1." + step, correlation="r1",
                capability="request.apply" if step == "apply" else "message.send",
                input=inputs[step])


def invoke(plugin, root, policy, expected_exit=0):
    grants = dict(send=True, apply=True, handler="reviewer", rule="review", evidence="ok")
    # None omits a field, exercising the host's defaults.
    grants.update(policy)
    grants = {k: v for k, v in grants.items() if v is not None}
    (root / "policy.json").write_text(json.dumps(grants), encoding="utf-8")
    result = subprocess.run([sys.executable, "-I", "-B", str(HOST), str(plugin)],
                            cwd=root, timeout=30, capture_output=True, text=True)
    equal(f"host exit ({result.stdout} {result.stderr})", result.returncode, expected_exit)


def inspect_intents(db, trace, reason):
    rows = db.execute("SELECT key,body,state,receipt FROM intents ORDER BY rowid").fetchall()
    steps = [step for step in trace if step in ("send", "mention", "apply")]
    equal("write intents", [row[0] for row in rows], ["r1." + step for step in steps])
    for step, (key, body, state, receipt) in zip(steps, rows):
        action = expected_action(step, reason)
        equal("persisted intent", json.loads(body), action)
        if step == "apply" and reason in ("unknown", "crash", "mismatch"):
            equal("unresolved intent", (state, receipt), ("unknown", None))
            continue
        failed = step == "apply" and reason == "rejected"
        equal("intent state", state, "rejected" if failed else "")
        expected = dict(protocol="0.1", key=key,
                        status="failed" if failed else "succeeded",
                        reason="rejected" if failed else "",
                        output={} if failed else dict(action["input"], receipt=key))
        equal("persisted receipt", json.loads(receipt), expected)


def inspect_run(root, stream, trace, reason, fault=None):
    db = sqlite3.connect((root / "state.db").as_uri() + "?mode=ro", uri=True)
    try:
        equal("cursor", db.execute("SELECT cursor FROM meta").fetchall(),
              [(str(len(stream)),)])
        equal("event IDs", db.execute("SELECT source,id FROM events ORDER BY source,id").fetchall(),
              sorted({(e["source"], e["id"]) for e in stream}))
        calls = [row[0] for row in db.execute("SELECT step FROM calls ORDER BY rowid")]
        equal("ordered calls", calls, trace)
        losses = db.execute("SELECT step FROM losses ORDER BY rowid").fetchall()
        expected_losses = {"lose_send": [("send",)], "lose_apply": [("apply",)]}
        equal("missing RPC replies", losses, expected_losses.get(fault, []))
        orphan = fault == "before_apply"
        inspect_intents(db, SUBMITTED if orphan else trace, reason)
        jobs = db.execute("SELECT correlation,status,reason FROM jobs").fetchall()
        if reason == "crash":
            equal("job before restart", [j[:2] for j in jobs], [("r1", "pending")])
        elif reason is None:
            equal("ignored event", jobs, [])
        else:
            equal("job", jobs, [("r1", "pending" if reason else "done", reason)])
    finally:
        db.close()

    # Count actual committed actions separately from host dispatches.
    effects = {p.name: json.loads(p.read_text(encoding="utf-8"))
               for p in (root / "provider" / "ledger").glob("*.json")}
    expected = {f"r1.{s}.json": expected_action(s, reason)
                for s in ("send", "mention", "apply") if s in trace
                and not (s == "apply" and reason == "rejected")}
    equal("provider ledger", effects, expected)
    return calls, effects


def check(plugin, label, trace, reason="", *, policy=None, stream=(LIVE,), recover=False, append=False):
    policy = policy or {}
    fault = policy.get("fault")
    with tempfile.TemporaryDirectory(prefix="case-") as tmp:
        root = Path(tmp).resolve()
        (root / "provider").mkdir()
        (root / "provider" / "stream.json").write_text(json.dumps(stream), encoding="utf-8")
        if append:
            invoke(plugin, root, policy)
            inspect_run(root, stream, DONE, "")
            stream = [*stream, dict(LIVE, id="e2")]
            (root / "provider" / "stream.json").write_text(json.dumps(stream), encoding="utf-8")
        if policy.get("fault") == "before_apply":
            invoke(plugin, root, policy, expected_exit=76)
            inspect_run(root, stream, REVIEWED, "crash", "before_apply")
            policy = dict(policy, fault="")
        if policy.get("crash"):
            invoke(plugin, root, policy, expected_exit=75)
            inspect_run(root, stream, SUBMITTED, "crash")
            policy = dict(policy, crash=False)
        if recover:
            invoke(plugin, root, policy)
            inspect_run(root, stream, DONE, "unknown")
            policy = dict(policy, fault="", apply=False)
        invoke(plugin, root, policy)
        calls, effects = inspect_run(root, stream, trace, reason, fault)

    outcome = "已忽略" if reason is None else ("待办 " + reason if reason else "完成")
    counts = [calls.count(s) for s in ("send", "review", "mention", "apply")]
    queries = [calls.count("lookup_" + s) for s in ("send", "mention", "apply")]
    writes = [int(f"r1.{s}.json" in effects) for s in ("send", "mention", "apply")]
    print("", label, *counts, "/".join(map(str, queries)), "/".join(map(str, writes)),
          outcome, "", sep="|")


def main(plugin):
    print("|场景|代发|审核|提醒|办理|查证（发/提醒/办）|写入（发/提醒/办）|结果|")
    print("|---|---:|---:|---:|---:|---|---|---|")
    check(plugin, "正常通过", DONE)
    check(plugin, "同一事件重投", DONE, stream=[LIVE, LIVE])
    check(plugin, "不同事件重复催办", DONE, stream=[LIVE, dict(LIVE, id="e2")])
    check(plugin, "办完重启再催办", DONE, append=True)
    check(plugin, "非指定会话", [], None, stream=[dict(LIVE, conversation="dm-other")])
    check(plugin, "代发回显", [], None, stream=[dict(LIVE, origin="echo")])
    check(plugin, "历史补拉", [], None, stream=[dict(LIVE, origin="backfill")])
    check(plugin, "空策略拒绝写入", [], "send_denied",
          policy=dict(send=None, apply=None, handler=None, rule=None, evidence=None), stream=[SPOOF])
    check(plugin, "无发送授权", [], "send_denied", policy={"send": False})
    check(plugin, "消息伪造办理授权", REVIEWED, "apply_denied",
          policy={"apply": False}, stream=[SPOOF])
    check(plugin, "指定处理器缺失", SENT, "binding_missing", policy={"handler": None})
    check(plugin, "指定规则缺失", SENT, "binding_missing", policy={"rule": None})
    check(plugin, "绑定被替换", SENT, "binding_missing", policy={"handler": "default"})
    check(plugin, "消息伪造证据和目标", ESCALATED, "missing_evidence",
          policy={"evidence": None}, stream=[SPOOF])
    check(plugin, "条件不满足", ESCALATED, "condition_failed", policy={"evidence": "no"})
    check(plugin, "办理明确拒绝", SUBMITTED, "rejected", policy={"fault": "reject"})
    check(plugin, "代发丢回执", DONE, policy={"fault": "lose_send"})
    check(plugin, "办理丢回执", DONE, policy={"fault": "lose_apply"})
    check(plugin, "意图落盘后尚未发出即崩溃", REVIEWED + ["lookup_apply"], "unknown", policy={"fault": "before_apply"})
    check(plugin, "办理后宿主崩溃重启", DONE, policy={"crash": True})
    check(plugin, "查证不可用", DONE, "unknown", policy={"fault": "blind"})
    check(plugin, "撤销办理权后恢复查证", DONE + ["lookup_apply"],
          policy={"fault": "blind"}, recover=True)
    check(plugin, "结果与请求不符", DONE, "mismatch", policy={"fault": "mismatch"})


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(strict=True))
