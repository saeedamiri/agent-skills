"""Start a persistent local router thread on the managed background server."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import queue
import secrets
import struct
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

COMPACT_LIMIT = "model_auto_compact_token_limit"

try:
    import tomllib
except ImportError as exc:
    raise SystemExit("Remote control requires Python 3.11 or newer.") from exc


class ServerConnection:
    def __init__(self, codex: str):
        self.process = subprocess.Popen(
            [codex, "app-server", "proxy"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
        )
        self.chunks: queue.Queue[bytes] = queue.Queue()
        self.buffer = bytearray()
        self.closing = threading.Event()
        threading.Thread(target=self._read_output, daemon=True).start()

    def _read_output(self) -> None:
        assert self.process.stdout is not None
        while chunk := self.process.stdout.read(4096):
            self.chunks.put(chunk)
        self.chunks.put(b"")

    def _need(self, count: int, deadline: float | None) -> None:
        while len(self.buffer) < count:
            try:
                timeout = None if deadline is None else max(0, deadline - time.monotonic())
                chunk = self.chunks.get(timeout=timeout)
            except queue.Empty as exc:
                raise TimeoutError("The background server did not respond.") from exc
            if not chunk:
                raise ConnectionError("The background server closed the connection.")
            self.buffer.extend(chunk)

    def _take(self, count: int, deadline: float | None) -> bytes:
        self._need(count, deadline)
        result = bytes(self.buffer[:count])
        del self.buffer[:count]
        return result

    def connect(self) -> None:
        key = base64.b64encode(secrets.token_bytes(16)).decode("ascii")
        request = (
            "GET / HTTP/1.1\r\n"
            "Host: localhost\r\n"
            "Connection: Upgrade\r\n"
            "Upgrade: websocket\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self._write(request.encode("ascii"))
        deadline = time.monotonic() + 10
        while b"\r\n\r\n" not in self.buffer:
            self._need(len(self.buffer) + 1, deadline)
        end = self.buffer.index(b"\r\n\r\n") + 4
        headers = self._take(end, deadline).decode("ascii")
        accept = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
        ).decode("ascii")
        if not headers.startswith("HTTP/1.1 101 ") or f"sec-websocket-accept: {accept}".lower() not in headers.lower():
            raise ConnectionError("The background server rejected the local connection.")
        self.request(1, "initialize", {"clientInfo": {"name": "gpt_router", "title": "Router", "version": "1"}})
        self.send({"method": "initialized", "params": {}})

    def _write(self, data: bytes) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(data)
        self.process.stdin.flush()

    def send(self, value: dict) -> None:
        self._send_frame(0x81, json.dumps(value, separators=(",", ":")).encode("utf-8"))

    def _send_frame(self, first: int, body: bytes) -> None:
        size = len(body)
        header = bytes([first])
        if size < 126:
            header += bytes([0x80 | size])
        elif size < 65536:
            header += b"\xfe" + struct.pack("!H", size)
        else:
            header += b"\xff" + struct.pack("!Q", size)
        mask = secrets.token_bytes(4)
        self._write(header + mask + bytes(byte ^ mask[index % 4] for index, byte in enumerate(body)))

    def receive(self, deadline: float | None) -> dict:
        header = self._take(2, deadline)
        opcode = header[0] & 0x0F
        size = header[1] & 0x7F
        if size == 126:
            size = struct.unpack("!H", self._take(2, deadline))[0]
        elif size == 127:
            size = struct.unpack("!Q", self._take(8, deadline))[0]
        if size > 8_000_000:
            raise ConnectionError("The background server sent an oversized response.")
        mask = self._take(4, deadline) if header[1] & 0x80 else None
        payload = self._take(size, deadline)
        if mask:
            payload = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
        if opcode == 8:
            raise ConnectionError("The background server closed the connection.")
        if opcode == 9:
            self._send_frame(0x8a, payload)
        if opcode != 1:
            return {}
        return json.loads(payload)

    def request(self, request_id: int, method: str, params: dict) -> dict:
        self.send({"id": request_id, "method": method, "params": params})
        deadline = time.monotonic() + 15
        while True:
            message = self.receive(deadline)
            if message.get("id") != request_id:
                continue
            if "error" in message:
                raise RuntimeError(f"{method} failed: {message['error'].get('message', 'unknown error')}")
            return message["result"]

    def drain_while_attached(self) -> None:
        # Keep reading so the server can continue to publish events to this subscriber.
        def drain():
            try:
                while not self.closing.is_set():
                    self.receive(None)
            except (ConnectionError, OSError, ValueError):
                if not self.closing.is_set():
                    print("Router configuration subscription disconnected.", file=sys.stderr)

        threading.Thread(target=drain, daemon=True).start()

    def close(self) -> None:
        self.closing.set()
        if self.process.poll() is None:
            self.process.terminate()
        try:
            self.process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        if self.process.stdin:
            self.process.stdin.close()
        if self.process.stdout:
            self.process.stdout.close()


def start_daemon(codex: str) -> None:
    daemon_environment = os.environ.copy()
    daemon_environment.pop("AGENT_ROLE", None)
    daemon_environment.pop("CONTEXT_CAP_MAIN", None)
    status = subprocess.run(
        [codex, "app-server", "daemon", "start"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=daemon_environment,
        check=False,
    )
    if status.returncode:
        raise RuntimeError("Could not start the local background server.")


@contextmanager
def server_connection(codex: str):
    connection = ServerConnection(codex)
    try:
        connection.connect()
        yield connection
    finally:
        connection.close()


def create_router_thread(connection: ServerConnection, profile: dict, cwd: Path) -> str:
    thread_config = dict(profile)
    thread_config.pop("developer_instructions")
    result = connection.request(2, "thread/start", {
        "cwd": str(cwd.resolve()),
        "model": profile.get("model"),
        "approvalPolicy": profile.get("approval_policy", "on-request"),
        "approvalsReviewer": profile.get("approvals_reviewer", "auto_review"),
        "sandbox": profile.get("sandbox_mode", "workspace-write"),
        "developerInstructions": profile["developer_instructions"],
        "config": thread_config,
        "threadSource": "user",
    })
    thread_id = str(uuid.UUID(result["thread"]["id"]))
    connection.request(3, "thread/name/set", {
        "threadId": thread_id,
        "name": f"Router in {cwd.resolve().name}",
    })
    return thread_id


def marked_resume_id(terminal_args: list[str], markers: Path) -> str | None:
    # The native picker owns session selection when no explicit ID is supplied.
    if len(terminal_args) < 2 or terminal_args[0] != "resume":
        return None
    try:
        thread_id = str(uuid.UUID(terminal_args[1]))
    except ValueError:
        return None
    return thread_id if (markers / thread_id).is_file() else None


def launch_terminal(codex: str, terminal_args: list[str]) -> int:
    return subprocess.call([
        codex, "--remote", "unix://", "--approve-for-me", "--profile", "gpt", *terminal_args,
    ])


def launch_resumed_router(codex: str, profile: dict, markers: Path, terminal_args: list[str]) -> int:
    thread_id = marked_resume_id(terminal_args, markers)
    if thread_id is None or COMPACT_LIMIT not in profile:
        return launch_terminal(codex, terminal_args)

    with server_connection(codex) as connection:
        config = {key: profile[key] for key in (COMPACT_LIMIT, "agents", "features", "hooks") if key in profile}
        connection.request(2, "thread/resume", {
            "threadId": thread_id,
            "excludeTurns": True,
            "config": config,
            "developerInstructions": profile.get("developer_instructions"),
        })
        connection.drain_while_attached()
        return launch_terminal(codex, terminal_args)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--codex", required=True)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--cwd", type=Path, default=Path.cwd())
    parser.add_argument("--launch", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("terminal_args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    profile = tomllib.loads(args.profile.read_text(encoding="utf-8-sig"))
    codex_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    markers = codex_home / "router-threads"
    terminal_args = args.terminal_args
    if terminal_args[:1] == ["--"]:
        terminal_args = terminal_args[1:]

    start_daemon(args.codex)
    if args.resume:
        return launch_resumed_router(args.codex, profile, markers, terminal_args)

    with server_connection(args.codex) as connection:
        thread_id = create_router_thread(connection, profile, args.cwd)
        # Verify the saved blank thread is visible to another client while the
        # creator remains subscribed with the router profile.
        with server_connection(args.codex) as resumed:
            resumed.request(2, "thread/resume", {"threadId": thread_id})
        markers.mkdir(parents=True, exist_ok=True)
        (markers / thread_id).touch(exist_ok=True)
        if not args.launch:
            print(thread_id)
            return 0
        # A terminal resume can rebuild an idle thread with no subscribers.
        connection.drain_while_attached()
        return launch_terminal(args.codex, ["resume", thread_id, *terminal_args])


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ConnectionError, OSError, RuntimeError, TimeoutError, KeyError, ValueError) as exc:
        print(f"Router startup failed: {exc}", file=sys.stderr)
        sys.exit(1)
