import contextlib
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parent


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


thread_start = load_module("gpt_thread", ROOT / "bin" / "gpt_thread.py")
context_cap = load_module("context_cap", ROOT / "hooks" / "context_cap.py")


class RouterTerminalTests(unittest.TestCase):
    def test_marked_resume_keeps_configured_subscription_during_terminal(self):
        thread_id = "123e4567-e89b-12d3-a456-426614174000"
        terminal_args = ["resume", thread_id, "continue"]
        events = mock.Mock()
        with tempfile.TemporaryDirectory() as directory:
            markers = Path(directory)
            (markers / thread_id).touch()
            profile = {
                "model_auto_compact_token_limit": 202000,
                "agents": {"default_subagent_reasoning_effort": "high"},
                "developer_instructions": "Route the thread.",
            }
            with (
                mock.patch.object(thread_start, "ServerConnection", return_value=events.connection),
                mock.patch.object(thread_start, "launch_terminal", events.launch),
            ):
                thread_start.launch_resumed_router("codex", profile, markers, terminal_args)
        self.assertEqual(events.mock_calls, [
            mock.call.connection.connect(),
            mock.call.connection.request(2, "thread/resume", {
                "threadId": thread_id,
                "excludeTurns": True,
                "config": {
                    "model_auto_compact_token_limit": 202000,
                    "agents": {"default_subagent_reasoning_effort": "high"},
                },
                "developerInstructions": "Route the thread.",
            }),
            mock.call.connection.drain_while_attached(),
            mock.call.launch("codex", terminal_args),
            mock.call.connection.close(),
        ])

    def test_unmarked_thread_still_uses_native_resume(self):
        terminal_args = ["resume", "123e4567-e89b-12d3-a456-426614174000"]
        with tempfile.TemporaryDirectory() as directory:
            with (
                mock.patch.object(thread_start, "ServerConnection") as connection,
                mock.patch.object(thread_start, "launch_terminal", return_value=7) as launch,
            ):
                profile = {"model_auto_compact_token_limit": 202000}
                result = thread_start.launch_resumed_router("codex", profile, Path(directory), terminal_args)
            self.assertEqual(result, 7)
            connection.assert_not_called()
            launch.assert_called_once_with("codex", terminal_args)


class RemoteRouterStartTests(unittest.TestCase):
    def test_new_thread_receives_router_settings_and_hook_marker(self):
        thread_id = "123e4567-e89b-12d3-a456-426614174000"
        with tempfile.TemporaryDirectory() as directory:
            codex_home = Path(directory)
            profile = codex_home / "gpt.config.toml"
            profile.write_text(
                'approval_policy = "on-request"\n'
                'approvals_reviewer = "auto_review"\n'
                'sandbox_mode = "workspace-write"\n'
                'model_auto_compact_token_limit = 202000\n'
                'developer_instructions = "Route this thread."\n'
                '[features]\n'
                'hooks = true\n'
                'multi_agent = true\n'
                'subagent_default_context_limits = true\n',
                encoding="utf-8",
            )
            connection = mock.Mock()
            connection.request.return_value = {"thread": {"id": thread_id}}
            resumed = mock.Mock()
            def launch(codex, terminal_args):
                self.assertEqual(codex, "codex")
                self.assertEqual(terminal_args, ["resume", thread_id, "first prompt"])
                resumed.close.assert_called_once()
                connection.close.assert_not_called()
                connection.drain_while_attached.assert_called_once()
                self.assertTrue((codex_home / "router-threads" / thread_id).is_file())
                return 0

            args = [
                "gpt_thread.py", "--codex", "codex", "--profile", str(profile),
                "--launch", "--", "first prompt",
            ]
            with (
                mock.patch.dict(os.environ, {"CODEX_HOME": directory, "AGENT_ROLE": "router", "CONTEXT_CAP_MAIN": "185"}),
                mock.patch.object(sys, "argv", args),
                mock.patch.object(thread_start.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as daemon_run,
                mock.patch.object(thread_start, "ServerConnection", side_effect=[connection, resumed]),
                mock.patch.object(thread_start, "launch_terminal", side_effect=launch) as terminal,
            ):
                self.assertEqual(thread_start.main(), 0)
                daemon_environment = daemon_run.call_args.kwargs["env"]
                self.assertNotIn("AGENT_ROLE", daemon_environment)
                self.assertNotIn("CONTEXT_CAP_MAIN", daemon_environment)
                os.environ["AGENT_ROLE"] = ""
                self.assertTrue(context_cap.is_router({"session_id": thread_id}))
                self.assertFalse(context_cap.is_router({"session_id": "123e4567-e89b-12d3-a456-426614174001"}))
                compact_output = io.StringIO()
                with (
                    mock.patch.object(context_cap.sys, "stdin", io.StringIO(json.dumps({
                        "hook_event_name": "SessionStart",
                        "source": "compact",
                        "session_id": thread_id,
                    }))),
                    contextlib.redirect_stdout(compact_output),
                ):
                    self.assertEqual(context_cap.main(), 0)
                self.assertIn("re-read your one-page state file", compact_output.getvalue())
            terminal.assert_called_once()
            connection.close.assert_called_once()
            _, method, params = connection.request.call_args_list[0].args
            self.assertEqual(method, "thread/start")
            self.assertEqual(params["developerInstructions"], "Route this thread.")
            self.assertEqual(params["config"]["model_auto_compact_token_limit"], 202000)
            self.assertTrue(params["config"]["features"]["subagent_default_context_limits"])
            self.assertEqual(params["approvalPolicy"], "on-request")
            self.assertEqual(params["approvalsReviewer"], "auto_review")
            self.assertEqual(params["sandbox"], "workspace-write")
            self.assertEqual(params["threadSource"], "user")
            self.assertEqual(connection.request.call_args_list[1].args[1:], (
                "thread/name/set", {"threadId": thread_id, "name": f"Router in {Path.cwd().name}"},
            ))
            self.assertEqual(resumed.request.call_args.args[1:], (
                "thread/resume", {"threadId": thread_id},
            ))

    def test_failed_resume_does_not_mark_thread_as_router(self):
        thread_id = "123e4567-e89b-12d3-a456-426614174000"
        with tempfile.TemporaryDirectory() as directory:
            profile = Path(directory) / "gpt.config.toml"
            profile.write_text('developer_instructions = "Route this thread."\n', encoding="utf-8")
            connection = mock.Mock()
            connection.request.return_value = {"thread": {"id": thread_id}}
            resumed = mock.Mock()
            resumed.request.side_effect = RuntimeError("no rollout found")
            with (
                mock.patch.dict(os.environ, {"CODEX_HOME": directory}),
                mock.patch.object(sys, "argv", ["gpt_thread.py", "--codex", "codex", "--profile", str(profile)]),
                mock.patch.object(thread_start.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)),
                mock.patch.object(thread_start, "ServerConnection", side_effect=[connection, resumed]),
            ):
                with self.assertRaisesRegex(RuntimeError, "no rollout found"):
                    thread_start.main()
            self.assertFalse((Path(directory) / "router-threads" / thread_id).exists())

    @unittest.skipUnless(os.environ.get("GPT_REMOTE_INTEGRATION"), "set GPT_REMOTE_INTEGRATION=1")
    def test_blank_thread_survives_helper_disconnect_and_resumes(self):
        codex = os.environ.get("GPT_CODEX_EXE") or shutil.which("codex")
        if not codex:
            self.skipTest("codex executable unavailable")
        try:
            import psutil
        except ImportError:
            self.skipTest("psutil required to clean up the local server on Windows")
        directory = tempfile.mkdtemp(prefix="gpt-remote-")
        try:
            profile = Path(directory) / "gpt.config.toml"
            profile.write_text(
                'developer_instructions = "Route this thread."\n'
                'approval_policy = "on-request"\n'
                'sandbox_mode = "workspace-write"\n',
                encoding="utf-8",
            )
            environment = {**os.environ, "CODEX_HOME": directory}
            output = io.StringIO()
            try:
                with (
                    mock.patch.dict(os.environ, environment),
                    mock.patch.object(sys, "argv", ["gpt_thread.py", "--codex", codex, "--profile", str(profile)]),
                    contextlib.redirect_stdout(output),
                ):
                    self.assertEqual(thread_start.main(), 0)
                    thread_id = output.getvalue().strip()
                    connection = thread_start.ServerConnection(codex)
                    try:
                        connection.connect()
                        result = connection.request(2, "thread/resume", {"threadId": thread_id})
                        self.assertEqual(result["thread"]["id"], thread_id)
                    finally:
                        connection.close()
            finally:
                subprocess.run([codex, "app-server", "daemon", "stop"], env=environment,
                               capture_output=True, check=False)
                for process in psutil.process_iter(["exe", "cmdline"]):
                    try:
                        executable = process.info["exe"]
                        command = process.info["cmdline"] or []
                        if (executable and Path(executable).resolve().is_relative_to(Path(directory).resolve())
                                and "pid-update-loop" in command):
                            process.terminate()
                            process.wait(timeout=5)
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        continue
        finally:
            self.assertEqual(Path(directory).resolve().parent, Path(tempfile.gettempdir()).resolve())
            def clear_readonly(operation, path, unused_error):
                os.chmod(path, stat.S_IWRITE)
                operation(path)

            for attempt in range(20):
                try:
                    shutil.rmtree(directory, onerror=clear_readonly)
                    break
                except PermissionError:
                    if attempt == 19:
                        raise
                    time.sleep(0.5)


if __name__ == "__main__":
    unittest.main()
