import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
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
            output = io.StringIO()
            with (
                mock.patch.dict(os.environ, {"CODEX_HOME": directory, "AGENT_ROLE": "router", "CONTEXT_CAP_MAIN": "185"}),
                mock.patch.object(sys, "argv", ["gpt_thread.py", "--codex", "codex", "--profile", str(profile)]),
                mock.patch.object(thread_start.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as daemon_run,
                mock.patch.object(thread_start, "ServerConnection", return_value=connection),
                contextlib.redirect_stdout(output),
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
            self.assertEqual(output.getvalue().strip(), thread_id)
            _, method, params = connection.request.call_args.args
            self.assertEqual(method, "thread/start")
            self.assertEqual(params["developerInstructions"], "Route this thread.")
            self.assertEqual(params["config"]["model_auto_compact_token_limit"], 202000)
            self.assertTrue(params["config"]["features"]["subagent_default_context_limits"])
            self.assertEqual(params["approvalPolicy"], "on-request")
            self.assertEqual(params["approvalsReviewer"], "auto_review")
            self.assertEqual(params["sandbox"], "workspace-write")
            self.assertEqual(params["threadSource"], "user")


if __name__ == "__main__":
    unittest.main()
