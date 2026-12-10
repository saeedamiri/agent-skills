import itertools
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from test_gpt_remote import thread_start


@unittest.skipUnless(os.environ.get("GPT_REMOTE_INTEGRATION"), "set GPT_REMOTE_INTEGRATION=1")
class RouterWakeTests(unittest.TestCase):
    def test_attached_router_wakes_after_status_turn_ends(self):
        self.exercise_attachment("steered_status")

    def test_attached_router_waits_passively_after_a_plain_status_turn(self):
        self.exercise_attachment("passive")

    def test_worker_handoff_arriving_during_a_status_reply(self):
        self.exercise_attachment("overlap")

    def test_worker_handoff_wakes_a_foreground_wait_in_plan_mode(self):
        self.exercise_attachment("plan")

    def test_attached_router_preserves_a_pause_after_the_worker_handoff(self):
        self.exercise_attachment("pause")

    def test_explicit_interrupt_stops_the_foreground_wait(self):
        self.exercise_attachment("interrupt")

    def test_active_goal_continues_after_yield_and_can_use_a_native_event_wait(self):
        self.exercise_attachment("goal")

    def test_attached_profile_can_keep_legacy_worker_mode(self):
        self.exercise_attachment("opt_out")

    def exercise_attachment(self, scenario):
        executable = os.environ.get("GPT_CODEX_EXE") or shutil.which("codex")
        if not executable:
            self.skipTest("CLI executable unavailable")
        try:
            import psutil
        except ImportError:
            self.skipTest("psutil required to clean up the isolated background server")

        release_worker = threading.Event()
        status_in_flight = threading.Event()
        finish_status = threading.Event()
        waiting_worker = threading.Event()
        goal_set = threading.Event()
        router_calls = []
        passive = scenario in {"passive", "pause", "overlap", "plan"}
        yields_after_dispatch = passive or scenario == "goal"
        sequence = itertools.count(1)
        router_requests = itertools.count(1)
        status_prompt = "How is it going?"
        dispatch_reply = "Worker dispatched."
        pause_prompt = "Pause the fixture cycle."
        pause_reply = "Fixture cycle paused."
        paused_handoff = "Handoff received. Fixture cycle still paused."
        worker_prompt = "Run the fixture worker."
        worker_result = "Worker fixture result."
        result_reply = "Router received the worker result."
        status_reply = "One worker is still running."

        def answer(text):
            return {
                "type": "message", "id": f"message_{next(sequence)}",
                "role": "assistant", "status": "completed", "phase": "final_answer",
                "content": [{"type": "output_text", "text": text, "annotations": []}],
            }

        def call(namespace, name, arguments):
            index = next(sequence)
            router_calls.append((name, arguments))
            return {
                "type": "function_call", "name": name, "namespace": namespace,
                "id": f"function_{index}", "call_id": f"call_{index}",
                "arguments": json.dumps(arguments), "status": "completed",
            }

        def choose_item(request):
            items = request["input"]
            user_text = [part["text"] for item in items if item.get("role") == "user"
                         for part in item.get("content", []) if part["type"] == "input_text"]
            worker_task = any(item.get("type") == "agent_message"
                              and item.get("recipient") == "/root/fixture"
                              and worker_prompt in json.dumps(item) for item in items)
            if worker_prompt in user_text or worker_task:
                waiting_worker.set()
                if not release_worker.wait(25):
                    raise RuntimeError("The fixture failed to release the worker.")
                return answer(worker_result)
            namespace = next(tool["name"] for tool in request["tools"]
                             if any(call["name"] == "spawn_agent" for call in tool.get("tools", [])))
            step = next(router_requests)
            instruction_text = "\n".join(
                part["text"] for item in items if item.get("role") == "developer"
                for part in item.get("content", []) if part["type"] == "input_text"
            )
            if step == 1:
                self.assertIn("Route the fixture.", instruction_text)
                if scenario == "opt_out":
                    self.assertNotEqual(namespace, "collaboration")
                    self.assertIn("wake is unavailable or unconfirmed", instruction_text)
                    self.assertIn("rearm only as needed", instruction_text)
                else:
                    self.assertEqual(namespace, "collaboration")
                    self.assertIn("end the turn", instruction_text)
                    self.assertIn("after answering a status follow-up", instruction_text)
                    self.assertIn("stops, and cancellations", instruction_text)
                arguments = {"message": worker_prompt}
                if namespace == "collaboration":
                    arguments["task_name"] = "fixture"
                return call(namespace, "spawn_agent", arguments)
            if step == 2 and yields_after_dispatch:
                if scenario == "goal" and not goal_set.wait(8):
                    raise RuntimeError("The fixture failed to activate the goal.")
                return answer(dispatch_reply)
            if step == 3 and scenario == "goal":
                self.assertFalse(release_worker.is_set(), "The goal turn must start before the worker is released.")
                self.assertIn("while a goal is active", instruction_text)
                return call(namespace, "wait_agent", {"timeout_ms": 3600000})
            if step == 2:
                arguments = {"timeout_ms": 10000}
                if namespace != "collaboration":
                    output = next(item["output"] for item in reversed(items)
                                  if item["type"] == "function_call_output")
                    arguments["targets"] = [json.loads(output)["agent_id"]]
                return call(namespace, "wait_agent", arguments)
            if any(worker_result in json.dumps(item) for item in items):
                if scenario == "pause":
                    self.assertIn(pause_prompt, user_text)
                    return answer(paused_handoff)
                return answer(result_reply)
            if pause_prompt in user_text:
                return answer(pause_reply)
            if status_prompt in user_text:
                if scenario == "plan" and "while in Plan mode" in instruction_text:
                    return call(namespace, "wait_agent", {"timeout_ms": 3600000})
                if scenario == "overlap":
                    status_in_flight.set()
                    if not finish_status.wait(15):
                        raise RuntimeError("The fixture did not observe worker completion during status.")
                return answer(status_reply)
            raise RuntimeError("The fixture did not receive the steer or worker result.")

        class Provider(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                item = choose_item(request)
                response = {
                    "id": f"response_{next(sequence)}", "object": "response",
                    "status": "completed", "output": [item],
                }
                events = (
                    {"type": "response.created",
                     "response": {**response, "status": "in_progress", "output": []}},
                    {"type": "response.output_item.added", "output_index": 0, "item": item},
                    {"type": "response.output_item.done", "output_index": 0, "item": item},
                    {"type": "response.completed", "response": response},
                )
                body = "".join(f"data: {json.dumps(event)}\n\n" for event in events).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as provider:
            serving = threading.Thread(target=provider.serve_forever, daemon=True)
            serving.start()
            directory = tempfile.mkdtemp(prefix="router-wake-")
            home = Path(directory).resolve()
            self.assertEqual(home.parent, Path(tempfile.gettempdir()).resolve())
            env = {"CODEX_HOME": str(home), "ROUTER_FIXTURE_KEY": "fixture-value"}
            config = f"""
model = "fixture"
model_provider = "fixture"
approval_policy = "never"
sandbox_mode = "read-only"
[model_providers.fixture]
name = "Fixture"
base_url = "http://127.0.0.1:{provider.server_port}/v1"
wire_api = "responses"
env_key = "ROUTER_FIXTURE_KEY"
supports_websockets = false
request_max_retries = 0
stream_max_retries = 0
[analytics]
enabled = false
"""
            (home / "config.toml").write_text(config, encoding="utf-8")
            profile = home / "gpt.config.toml"
            profile_text = (
                'developer_instructions = "Route the fixture."\n'
                'approval_policy = "never"\nsandbox_mode = "read-only"\n'
            )
            if scenario == "opt_out":
                profile_text += '\n[features.multi_agent_v2]\nenabled = false\n'
            profile.write_text(profile_text, encoding="utf-8")

            def event(connection, method, predicate, timeout=16):
                deadline = time.monotonic() + timeout
                while True:
                    message = connection.receive(deadline)
                    if message.get("method") == method and predicate(message["params"]):
                        return message["params"]

            def start_turn(connection, identifier, thread_id, prompt, **options):
                return connection.request(identifier, "turn/start", {
                    "threadId": thread_id, "input": [{"type": "text", "text": prompt}], **options,
                })["turn"]["id"]

            def completed_turn(connection, turn_id, reply):
                completion = event(connection, "turn/completed", lambda p: p["turn"]["id"] == turn_id)
                self.assertEqual(completion["turn"]["status"], "completed")
                self.assertIn(reply, [item.get("text") for item in completion["turn"]["items"]])

            def expect_quiet(connection, thread_id):
                with self.assertRaises(TimeoutError):
                    event(connection, "turn/started", lambda p: p["threadId"] == thread_id, timeout=3)
                self.assertEqual([name for name, _ in router_calls], ["spawn_agent"])

            def attached_terminal(codex, terminal_args):
                command, thread_id = terminal_args
                self.assertEqual(command, "resume")
                with thread_start.server_connection(codex) as connection:
                    attached = connection.request(2, "thread/resume", {"threadId": thread_id})["thread"]
                    self.assertEqual(attached["id"], thread_id)
                    original = start_turn(connection, 3, thread_id, "Start the fixture cycle.")
                    worker_id = None
                    waiting = yields_after_dispatch
                    deadline = time.monotonic() + 8
                    while worker_id is None or not waiting:
                        message = connection.receive(deadline)
                        params = message.get("params", {})
                        if message.get("method") == "turn/started" and params["threadId"] != thread_id:
                            worker_id = params["threadId"]
                        if message.get("method") == "item/started" and params["item"].get("tool") == "wait":
                            waiting = True
                    self.assertTrue(waiting_worker.wait(3))
                    worker_finished = None
                    if scenario == "interrupt":
                        connection.request(4, "turn/interrupt", {"threadId": thread_id, "turnId": original})
                        completion = event(connection, "turn/completed", lambda p: p["turn"]["id"] == original)
                        self.assertEqual(completion["turn"]["status"], "interrupted")
                        release_worker.set()
                        with self.assertRaises(TimeoutError):
                            event(connection, "turn/started", lambda p: p["threadId"] == thread_id, timeout=3)
                        return 0
                    if scenario == "goal":
                        connection.request(4, "thread/goal/set", {
                            "threadId": thread_id, "origin": "user", "objective": "Receive the fixture handoff.",
                        })
                        goal_set.set()
                        completed_turn(connection, original, dispatch_reply)
                        continuation = event(connection, "turn/started", lambda p: p["threadId"] == thread_id)
                        continuation_id = continuation["turn"]["id"]
                        self.assertNotEqual(continuation_id, original)
                        event(connection, "item/started", lambda p: p["item"].get("tool") == "wait")
                        self.assertEqual([name for name, _ in router_calls], ["spawn_agent", "wait_agent"])
                        connection.request(5, "thread/goal/set", {
                            "threadId": thread_id, "origin": "user", "status": "paused",
                        })
                        release_worker.set()
                        completed_turn(connection, continuation_id, result_reply)
                        return 0
                    if passive:
                        completed_turn(connection, original, dispatch_reply)
                        if scenario == "passive":
                            expect_quiet(connection, thread_id)
                        options = {}
                        if scenario == "plan":
                            options["collaborationMode"] = {"mode": "plan", "settings": {"model": "fixture"}}
                        status = start_turn(connection, 4, thread_id, status_prompt, **options)
                        if scenario == "plan":
                            deadline = time.monotonic() + 8
                            while True:
                                msg = connection.receive(deadline)
                                params = msg.get("params", {})
                                if params.get("threadId") != thread_id:
                                    continue
                                if msg.get("method") == "item/started" and params["item"].get("tool") == "wait":
                                    release_worker.set()
                                    completed_turn(connection, status, result_reply)
                                    return 0
                                if msg.get("method") == "turn/completed" and params["turn"]["id"] == status:
                                    release_worker.set()
                                    completion = event(connection, "turn/completed", lambda p: p["threadId"] == worker_id)
                                    self.assertEqual(completion["turn"]["status"], "completed")
                                    with self.assertRaises(TimeoutError):
                                        event(connection, "turn/started", lambda p: p["threadId"] == thread_id, timeout=3)
                                    self.fail("The worker completed, but the router stayed idle in Plan mode.")
                        if scenario == "overlap":
                            self.assertTrue(status_in_flight.wait(8), "The status request did not reach the provider.")
                            release_worker.set()
                            completion = event(connection, "turn/completed", lambda p: p["threadId"] == worker_id)
                            worker_finished = completion["turn"]
                            finish_status.set()
                        completed_turn(connection, status, status_reply)
                        if scenario != "overlap":
                            expect_quiet(connection, thread_id)
                        if scenario == "pause":
                            pause = start_turn(connection, 6, thread_id, pause_prompt)
                            completed_turn(connection, pause, pause_reply)
                    else:
                        connection.request(4, "turn/steer", {
                            "threadId": thread_id, "expectedTurnId": original,
                            "input": [{"type": "text", "text": status_prompt}],
                        })
                        completed_turn(connection, original, status_reply)
                    release_worker.set()
                    wake = None
                    router_completions = {}
                    deadline = time.monotonic() + 5
                    try:
                        while not (worker_finished and wake in router_completions):
                            message = connection.receive(deadline)
                            method = message.get("method")
                            if method not in {"turn/started", "turn/completed"}:
                                continue
                            params = message["params"]
                            turn = params["turn"]
                            if params["threadId"] == thread_id:
                                if method == "turn/started":
                                    wake = turn["id"]
                                else:
                                    router_completions[turn["id"]] = turn
                            elif params["threadId"] == worker_id and method == "turn/completed":
                                worker_finished = turn
                    except TimeoutError:
                        pass
                    self.assertIsNotNone(worker_finished, "The fixture worker did not finish.")
                    self.assertEqual(worker_finished["status"], "completed")
                    if wake is None:
                        nudge = start_turn(connection, 5, thread_id, "Manual fixture nudge.")
                        completed = event(connection, "turn/completed", lambda p: p["turn"]["id"] == nudge)
                        self.assertIn(result_reply, [item.get("text") for item in completed["turn"]["items"]])
                        if scenario == "opt_out":
                            return 0
                        self.fail("Worker completed after the status turn. Its result required another user turn.")
                    self.assertNotEqual(scenario, "opt_out", "Profile opt-out unexpectedly enabled automatic wake.")
                    self.assertIn(wake, router_completions, "The automatic follow-up turn did not finish.")
                    expected_reply = paused_handoff if scenario == "pause" else result_reply
                    self.assertIn(expected_reply, [item.get("text") for item in router_completions[wake]["items"]])
                    if passive:
                        self.assertEqual([name for name, _ in router_calls], ["spawn_agent"])
                return 0

            arguments = ["gpt_thread.py", "--codex", executable, "--profile", str(profile),
                         "--cwd", str(home), "--dispatch", "--"]
            request = thread_start.ServerConnection.request

            def request_with_experimental_api(connection, request_id, method, params):
                if scenario == "plan" and method == "initialize":
                    params = {**params, "capabilities": {"experimentalApi": True}}
                return request(connection, request_id, method, params)

            try:
                with (mock.patch.dict(os.environ, env),
                      mock.patch.object(sys, "argv", arguments),
                      mock.patch.object(thread_start.ServerConnection, "request", request_with_experimental_api),
                      mock.patch.object(thread_start, "launch_terminal", side_effect=attached_terminal)):
                    try:
                        self.assertEqual(thread_start.main(), 0)
                    finally:
                        subprocess.run([executable, "app-server", "daemon", "stop"],
                                       capture_output=True, check=False)
                        for process in psutil.process_iter(["exe", "cmdline"]):
                            try:
                                binary = process.info["exe"]
                                if (binary and Path(binary).resolve().is_relative_to(home)
                                        and "pid-update-loop" in (process.info["cmdline"] or [])):
                                    process.terminate()
                                    process.wait(timeout=5)
                            except (psutil.NoSuchProcess, psutil.AccessDenied):
                                continue
            finally:
                release_worker.set()
                finish_status.set()
                goal_set.set()
                provider.shutdown()
                shutil.rmtree(home, ignore_errors=True)
