"""One synthetic publisher. stdin controls the fixture, never the consumer."""
import asyncio
import fcntl
import json
import os
from pathlib import Path
import secrets
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from wire import EMPTY, SOCKET, extend, frame, report


def publish(path, data):
    temp = path.with_suffix(".new")
    with temp.open("wb") as f:
        f.write(frame(data))
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, path)


class Source:
    def __init__(self, root, binding):
        self.binding = binding
        self.log = root / "journal.json"
        self.stream = root / "stream.json"
        self.peer = self.server = None
        if not self.log.exists():
            if self.stream.exists():
                raise ValueError("missing journal")
            publish(self.log, dict(binding=binding, epoch=secrets.token_hex(16), rows=[]))
        self.state = json.loads(self.log.read_bytes())
        if self.state["binding"] != binding:
            raise ValueError("wrong binding")
        self.project()

    def project(self):
        self.hashes = [EMPTY]
        events = []
        for row in self.state["rows"]:
            h = extend(self.hashes[-1], row["event"])
            if row["seq"] != len(self.hashes) or h != row["hash"]:
                raise ValueError("broken journal")
            events.append(row["event"])
            self.hashes.append(h)
        publish(self.stream, events)

    async def watch(self, reader, writer):
        # One request registers the connection and snapshots the log with
        # no intervening await. A subsequent request only refreshes the cut.
        try:
            while line := await reader.readline():
                msg = json.loads(line)
                op = "head" if self.peer is writer else "watch"
                if (not self.server or self.peer not in (None, writer)
                        or msg != {"v": 1, "op": op, "binding": self.binding}):
                    break
                self.peer = writer
                writer.write(frame(dict(v=1, op="cut", binding=self.binding,
                                        epoch=self.state["epoch"], end=len(self.hashes)-1,
                                        digest=self.hashes[-1])))
                await writer.drain()
        except (ValueError, ConnectionError):
            pass
        finally:
            if self.peer is writer:
                self.peer = None
            writer.close()

    async def listen(self):
        if Path(SOCKET).is_socket():
            Path(SOCKET).unlink()  # stale endpoint after process death, lock held
        self.server = await asyncio.start_unix_server(self.watch, SOCKET, limit=4096)

    def disconnect(self):
        if self.peer:
            self.peer.close()
            self.peer = None
        self.server.close()
        self.server = None

    def append(self, cmd):
        rows = self.state["rows"]
        h = self.hashes[-1]
        for event in cmd["events"]:
            h = extend(h, event)
            rows.append(dict(seq=len(rows)+1, hash=h, event=event))
        publish(self.log, self.state)
        if cmd.get("crash"):
            os._exit(78)  # log committed before projection or notification
        self.project()
        if cmd.get("damage") == "omit":
            publish(self.stream, [r["event"] for r in rows[:-1]])
        if cmd.get("damage") == "replace":
            publish(self.stream, [r["event"] for r in rows[:-1]] + [rows[0]["event"]])
        committed = time.monotonic_ns()
        sent = []
        if self.peer and not self.peer.is_closing():
            for tag in cmd.get("tags", [str(len(rows))]):
                self.peer.write(frame(dict(v=1, op="wake", tag=tag)))
                sent.append(tag)
        report("published", committed=committed, end=len(rows), sent=sent)

    async def run(self):
        commands = asyncio.StreamReader()
        await asyncio.get_running_loop().connect_read_pipe(
            lambda: asyncio.StreamReaderProtocol(commands), sys.stdin)
        await self.listen()
        report("listening")
        while line := await commands.readline():
            cmd = json.loads(line)
            if cmd["op"] == "offline":
                self.disconnect()
                report("offline")
            elif cmd["op"] == "online":
                await self.listen()
                report("online")
            elif cmd["op"] == "append":
                self.append(cmd)
            else:
                raise ValueError("unknown fixture command")
        if self.server:
            self.disconnect()


if __name__ == "__main__":
    root = Path(sys.argv[1])
    if not root.is_absolute() or not root.is_dir():
        raise ValueError("absolute data root required")
    with (root / "source.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        asyncio.run(Source(root, sys.argv[2]).run())
