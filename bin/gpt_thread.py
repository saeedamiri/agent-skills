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
from collections.abc import Sequence
from contextlib import contextmanager
from pathlib import Path

COMPACT_LIMIT = "model_auto_compact_token_limit"
WAKE_ON_AGENT_MESSAGES = "wake_on_agent_messages"
NATIVE_WORKERS = "multi_agent_v2"
LEGACY_WORKERS = "multi_agent"
ROUTER_WAKE_FEATURES = {WAKE_ON_AGENT_MESSAGES, NATIVE_WORKERS}
WORKER_WAIT_FALLBACK = """Use a native worker event wait while a goal is active or automatic
handoff wake is unavailable. Use the longest supported wait, up to one hour
(3600000 milliseconds), and rearm only as needed while a known handoff remains
pending. A timeout alone is not progress. Do not poll worker status, list
workers, inspect their worktrees, or use sleep or shell loops to wait. Answer
user follow-ups from current state, then continue available work or return to
the appropriate wait. Record and honor explicit pauses, stops, and cancellations
even if a later handoff wakes the router."""
PASSIVE_WORKER_WAIT = """Automatic worker handoff wake is enabled for this attached router.
When all useful authorized work is waiting for worker handoffs, end the turn
and let the runtime listen for a handoff or user input. Do this after dispatch
and after answering a status follow-up. Outside an active goal, do not call
wait_agent or schedule periodic checks. On a handoff, reconcile from git and
follow the normal handoff and authority rules."""
UNCONFIRMED_WORKER_WAKE = """Automatic worker handoff wake is unavailable or unconfirmed
for this launch. Keep the turn open with a native worker event wait."""
VALUE_OPTIONS = {
    "-a", "--ask-for-approval", "--add-dir", "-C", "--cd", "-c", "--config", "--enable",
    "--disable", "-i", "--image", "--local-provider", "-m", "--model", "-p", "--profile",
    "--remote", "--remote-auth-token-env", "-s", "--sandbox", "-o", "--output-last-message",
    "--output-schema", "--color", "--thread-source", "--cyber-access-program",
}
COMMANDS = {
    "resume", "fork", "agents", "exec", "e", "review", "login", "logout", "mcp", "plugin",
    "app-server", "remote-control", "app", "cloud", "features", "help", "update", "doctor",
    "sandbox", "debug", "queue", "archive", "delete", "unarchive", "completion", "apply", "a",
    "exec-server", "migrate-rollouts", "migrate-nfs-db",
}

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


def router_wake_supported(connection: ServerConnection) -> bool:
    pending = ROUTER_WAKE_FEATURES.copy()
    params = {"limit": 256}
    while pending:
        response = connection.request(8, "experimentalFeature/list", params)
        pending.difference_update(feature["name"] for feature in response["data"]
                                  if feature["stage"] != "removed")
        if not pending or not response.get("nextCursor"):
            break
        params["cursor"] = response["nextCursor"]
    return not pending


def merge_feature_setting(previous, override):
    if isinstance(previous, dict) and isinstance(override, bool):
        return {**previous, "enabled": override}
    if not isinstance(override, dict):
        return override
    if isinstance(previous, bool):
        previous = {"enabled": previous}
    return {**(previous if isinstance(previous, dict) else {}), **override}


def feature_enabled(setting):
    return setting.get("enabled") if isinstance(setting, dict) else setting


def router_feature_options(arguments: Sequence[tuple[int, str | None, str | None]]) -> dict:
    overrides = {}
    worker_features = ROUTER_WAKE_FEATURES | {LEGACY_WORKERS}
    for _, option, value in arguments:
        if option in {"--enable", "--disable"} and value in worker_features:
            settings = {value: option == "--enable"}
        elif option in {"-c", "--config"} and value:
            try:
                settings = tomllib.loads(value).get("features", {})
            except tomllib.TOMLDecodeError:
                continue
        else:
            continue
        if isinstance(settings, dict):
            for name in worker_features & settings.keys():
                overrides[name] = merge_feature_setting(overrides.get(name), settings[name])
    return overrides


# REVIEW [P1]: In legacy worker mode, a completion after a status reply still
# requires another user message. See test_router_wake.RouterWakeTests.
def with_router_defaults(
    connection: ServerConnection, profile: dict, cwd: Path, *,
    attached: bool, arguments: Sequence[tuple[int, str | None, str | None]] = (),
) -> dict:
    configured = profile.get("features", {})
    features = configured.copy() if isinstance(configured, dict) else None
    wake = False
    if features is not None:
        overrides = router_feature_options(arguments)
        for name, setting in overrides.items():
            features[name] = merge_feature_setting(features.get(name), setting)
        try:
            supported = router_wake_supported(connection)
            base = {}
            if supported:
                base = connection.request(9, "config/read", {"cwd": str(cwd)})["config"].get("features") or {}
        except (RuntimeError, TimeoutError):
            supported = False
            base = {}
        if supported:
            settings = {name: merge_feature_setting(base.get(name), features[name])
                        if name in features else base.get(name) for name in ROUTER_WAKE_FEATURES}
            enabled = [feature_enabled(setting) for setting in settings.values()]
            legacy = feature_enabled(features.get(LEGACY_WORKERS, base.get(LEGACY_WORKERS)))
            workers_allowed = legacy is not False or feature_enabled(settings[NATIVE_WORKERS]) is True
            if workers_allowed and all(value is None or value is True for value in enabled):
                for name, setting in settings.items():
                    features[name] = (
                        merge_feature_setting(setting, {"enabled": True})
                        if name == NATIVE_WORKERS or isinstance(setting, dict) else True
                    )
                wake = attached
    instructions = PASSIVE_WORKER_WAIT if wake else UNCONFIRMED_WORKER_WAKE
    profile = dict(profile, developer_instructions=(
        f'{profile["developer_instructions"].rstrip()}\n\n{instructions}\n\n{WORKER_WAIT_FALLBACK}'
    ))
    if features is not None and features != configured:
        profile["features"] = features
    return profile


def router_permissions(profile: dict) -> dict:
    return {
        "approvalPolicy": profile.get("approval_policy", "on-request"),
        "approvalsReviewer": profile.get("approvals_reviewer", "auto_review"),
        "sandbox": profile.get("sandbox_mode", "workspace-write"),
    }


def create_router_thread(connection: ServerConnection, profile: dict, cwd: Path) -> str:
    thread_config = dict(profile)
    thread_config.pop("developer_instructions")
    result = connection.request(2, "thread/start", {
        "cwd": str(cwd.resolve()),
        "model": profile.get("model"),
        **router_permissions(profile),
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


def uuid_string(value: str) -> str | None:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return None


def scan_arguments(arguments: list[str], start: int = 0):
    """Find the command and selector without treating option values as positionals."""
    index = start
    options = True
    while index < len(arguments):
        argument = arguments[index]
        if options and argument == "--":
            options = False
        elif options and argument.startswith("-") and argument != "-":
            key, equals, value = argument.partition("=")
            if key[:2] in VALUE_OPTIONS and not key.startswith("--") and len(key) > 2:
                key, value = key[:2], argument[2:]
            elif not equals and key in VALUE_OPTIONS and index + 1 < len(arguments):
                yield index, key, arguments[index + 1]
                index += 2
                continue
            yield index, key, value or None
        else:
            yield index, None, argument
        index += 1


def session_command(arguments: list[str]):
    command = next((item for item in scan_arguments(arguments) if item[1] is None), None)
    if command and command[2] in {"exec", "e"}:
        command = next((item for item in scan_arguments(arguments, command[0] + 1) if item[1] is None), None)
    if command and command[2] in {"resume", "fork"} and "--" not in arguments[:command[0]]:
        return command[0], command[2]
    return None


def list_threads(connection: ServerConnection, filters: dict):
    while True:
        response = connection.request(4, "thread/list", filters)
        yield from response["data"]
        cursor = response.get("nextCursor")
        if not cursor:
            break
        filters = {**filters, "cursor": cursor}


def choose_thread(connection: ServerConnection, options: dict, cwd: Path, target: str | None):
    filters = {"currentAccountOnly": True, "sortKey": "updated_at", "modelProviders": []}
    if "--include-non-interactive" in options:
        filters["sourceKinds"] = ["cli", "vscode", "appServer", "exec", "unknown"]
    if target is not None:
        if thread_id := uuid_string(target):
            return thread_id
        for archived in (False, True):
            for thread in list_threads(connection, {**filters, "searchTerm": target, "archived": archived}):
                if thread.get("name") == target:
                    return thread["id"]
        raise RuntimeError(f"No session named {target!r} was found.")

    if "--all" not in options:
        filters["cwd"] = str(cwd)
    if "--last" in options:
        response = connection.request(4, "thread/list", {**filters, "limit": 1})
        return response["data"][0]["id"] if response["data"] else None

    if not sys.stdin.isatty():
        raise RuntimeError("The session picker needs a terminal. Pass a session ID or --last.")
    choices = []
    for thread in list_threads(connection, {**filters, "limit": 25}):
        choices.append(thread)
        title = thread.get("name") or thread.get("preview") or "(no message yet)"
        title = "".join(character for character in title if character.isprintable())
        print(f"{len(choices):>3}. {title[:100]} [{thread['id']}]", file=sys.stderr)
        if len(choices) % 25 == 0:
            answer = input("Session number, Enter for more, or q to cancel: ").strip()
            if answer:
                break
    else:
        answer = input("Session number or q to cancel: ").strip() if choices else "q"
    if answer.lower() == "q" or not answer:
        return None
    if not answer.isdecimal() or not 1 <= int(answer) <= len(choices):
        raise RuntimeError("Invalid session number.")
    return choices[int(answer) - 1]["id"]


def launch_terminal(codex: str, terminal_args: list[str]) -> int:
    arguments = list(scan_arguments(terminal_args))
    transport = [] if any(key == "--remote" for _, key, _ in arguments) else ["--remote", "unix://"]
    command = next((value for _, key, value in arguments if key is None), None)
    if command in {"exec", "e"}:
        terminal_args = terminal_args.copy()
        for index, key, _ in reversed(arguments):
            if key in {"--cd", "-C"} and terminal_args[index] == key:
                del terminal_args[index:index + 2]
            elif key in {"--cd", "-C", "--all", "--include-non-interactive"}:
                del terminal_args[index]
        return subprocess.call([codex, *transport, *terminal_args])
    return subprocess.call([
        codex, *transport, "--approve-for-me", "--profile", "gpt", *terminal_args,
    ])


def launch_standalone(codex: str, terminal_args: list[str]) -> int:
    env = {**os.environ, "AGENT_ROLE": "router", "CONTEXT_CAP_MAIN": "185"}
    options = {key for _, key, _ in scan_arguments(terminal_args) if key is not None}
    defaults = [flag for flag in ("--no-daemon", "--approve-for-me") if flag not in options]
    return subprocess.call([codex, *defaults, "--profile", "gpt", *terminal_args], env=env)


def mark_router(markers: Path, thread: dict) -> str:
    thread_id = str(uuid.UUID(thread["id"]))
    markers.mkdir(parents=True, exist_ok=True)
    (markers / thread_id).write_text(thread.get("sessionId") or "", encoding="utf-8")
    return thread_id


def start_router(codex: str, connection: ServerConnection, profile: dict, markers: Path, cwd: Path) -> str:
    thread_id = create_router_thread(connection, profile, cwd)
    # Verify the blank thread is visible to a second client before opening the TUI.
    with server_connection(codex) as resumed:
        thread = resumed.request(2, "thread/resume", {"threadId": thread_id})["thread"]
    return mark_router(markers, thread)


def launch_existing_router(codex: str, profile: dict, markers: Path, terminal_args: list[str], cwd: Path) -> int:
    command = session_command(terminal_args)
    if command is None:
        raise RuntimeError("Expected a Codex resume or fork command.")
    command_index, method = command
    before = list(scan_arguments(terminal_args[:command_index]))
    after = list(scan_arguments(terminal_args, command_index + 1))
    is_exec = any(value in {"exec", "e"} for _, key, value in before if key is None)
    options = {key: value for _, key, value in before + after if key is not None}
    if options.keys() & {"--help", "-h", "--version", "-V", "--no-daemon"}:
        return launch_standalone(codex, terminal_args)
    if options.get("--remote") not in (None, "unix://"):
        raise RuntimeError("The router launcher can only configure threads on the local server.")
    selectors = [index for index, key, _ in after if key is None]
    selector = selectors[0] if selectors else None
    latest = "--last" in options
    if latest and len(selectors) > 1:
        raise RuntimeError("Use --last with at most one prompt, or pass a session ID and prompt without --last.")
    target = terminal_args[selector] if selector is not None and not latest else None
    requested_cwd = options.get("--cd") or options.get("-C")
    selected_cwd = (cwd / (requested_cwd or ".")).resolve()
    start_daemon(codex)
    with server_connection(codex) as connection:
        thread_id = choose_thread(connection, options, selected_cwd, target)
        if thread_id is None:
            if not latest:
                return 0
            if is_exec:
                print("No matching session to resume.", file=sys.stderr)
                return 1
            profile = with_router_defaults(connection, profile, selected_cwd, attached=True, arguments=before + after)
            thread_id = start_router(codex, connection, profile, markers, selected_cwd)
        else:
            thread_id = str(uuid.UUID(thread_id))
            marker = markers / thread_id
            prior = connection.request(5, "thread/read", {"threadId": thread_id})["thread"]
            config_cwd = selected_cwd if is_exec and requested_cwd is not None else Path(prior.get("cwd") or selected_cwd)
            profile = with_router_defaults(
                connection, profile, config_cwd, attached=not is_exec, arguments=before + after,
            )
            router_config = {key: profile[key] for key in (COMPACT_LIMIT, "agents", "features", "hooks") if key in profile}
            router_params = {
                "threadId": thread_id,
                "excludeTurns": True,
                "config": router_config,
                "developerInstructions": profile["developer_instructions"],
            }
            if is_exec:
                router_params.update(router_permissions(profile))
                if requested_cwd is not None:
                    router_params["cwd"] = str(selected_cwd)
            response = connection.request(2, f"thread/{method}", router_params)["thread"]
            if method == "resume" and prior.get("status", {}).get("type") in {"active", "idle"}:
                prior_session = prior.get("sessionId")
                same_runtime = not prior_session or response.get("sessionId") == prior_session
                known_router = marker.is_file() and marker.read_text(encoding="utf-8") == prior_session
                if same_runtime and not known_router:
                    # Codex retained a live runtime and ignored the instruction override.
                    connection.request(6, "thread/unsubscribe", {"threadId": thread_id})
                    response = connection.request(7, "thread/fork", router_params)["thread"]
                    print("gpt: The original session is still open. Continuing its saved history in a new router thread.", file=sys.stderr)
                elif same_runtime:
                    print("gpt: The loaded router keeps its current settings. "
                          "Use a fork or reopen after it unloads to apply new settings.", file=sys.stderr)
            thread_id = mark_router(markers, response)
        launch_args = terminal_args.copy()
        if method == "fork":
            launch_args[command_index] = "resume"  # The server already created the fork.
        if target is not None:
            launch_args[selector] = thread_id
        else:
            launch_args.insert(command_index + 1, thread_id)
        if latest:
            for index, key, _ in reversed(after):
                if key == "--last":
                    del launch_args[index + 1]  # Insertion shifted the original index.
        connection.drain_while_attached()
        return launch_terminal(codex, launch_args)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--codex", required=True)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--cwd", type=Path, default=Path.cwd())
    parser.add_argument("--launch", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--dispatch", action="store_true")
    parser.add_argument("terminal_args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    profile = tomllib.loads(args.profile.read_text(encoding="utf-8-sig"))
    codex_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    markers = codex_home / "router-threads"
    terminal_args = args.terminal_args
    if terminal_args[:1] == ["--"]:
        terminal_args = terminal_args[1:]

    if args.resume:
        return launch_existing_router(args.codex, profile, markers, terminal_args, args.cwd)
    if args.dispatch:
        if session_command(terminal_args):
            return launch_existing_router(args.codex, profile, markers, terminal_args, args.cwd)
        simple_prompt = len(terminal_args) == 1 and not terminal_args[0].startswith("-") and terminal_args[0] not in COMMANDS
        if terminal_args and not simple_prompt:
            return launch_standalone(args.codex, terminal_args)
        args.launch = True

    start_daemon(args.codex)
    with server_connection(args.codex) as connection:
        profile = with_router_defaults(connection, profile, args.cwd.resolve(), attached=args.launch)
        thread_id = start_router(args.codex, connection, profile, markers, args.cwd)
        if not args.launch:
            print(thread_id)
            return 0
        # A terminal resume can rebuild an idle thread with no subscribers.
        connection.drain_while_attached()
        return launch_terminal(args.codex, ["resume", thread_id, *terminal_args])


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ConnectionError, EOFError, OSError, RuntimeError, TimeoutError, KeyError, ValueError) as exc:
        print(f"Router startup failed: {exc}", file=sys.stderr)
        sys.exit(1)
