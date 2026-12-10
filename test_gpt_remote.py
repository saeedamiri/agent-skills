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


WAKE_CAPABILITIES = {"data": [
    {"name": "wake_on_agent_messages", "stage": "underDevelopment"},
    {"name": "multi_agent_v2", "stage": "stable"},
]}


class RemoteRouterStartTests(unittest.TestCase):
    def test_exec_resume_omits_server_configuration_from_remote_command(self):
        thread_id = "123e4567-e89b-12d3-a456-426614174000"
        with mock.patch.object(thread_start.subprocess, "call", return_value=0) as invoke:
            result = thread_start.launch_terminal("codex", ["exec", "--json", "resume", thread_id, "Continue"])

        self.assertEqual(result, 0)
        command = invoke.call_args.args[0]
        self.assertIn("--remote", command)
        self.assertIn(thread_id, command)
        self.assertNotIn("--profile", command)
        self.assertNotIn("--approve-for-me", command)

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
            connection.request.side_effect = [
                WAKE_CAPABILITIES, {"config": {}}, {"thread": {"id": thread_id}}, {},
            ]
            resumed = mock.Mock()
            resumed.request.return_value = {"thread": {"id": thread_id, "sessionId": "router-runtime"}}
            output = io.StringIO()
            with (
                mock.patch.dict(os.environ, {"CODEX_HOME": directory, "AGENT_ROLE": "router", "CONTEXT_CAP_MAIN": "185"}),
                mock.patch.object(sys, "argv", ["gpt_thread.py", "--codex", "codex", "--profile", str(profile)]),
                mock.patch.object(thread_start.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as cli_run,
                mock.patch.object(thread_start, "ServerConnection", side_effect=[connection, resumed]),
                contextlib.redirect_stdout(output),
            ):
                self.assertEqual(thread_start.main(), 0)
                cli_run.assert_called_once()
                self.assertEqual(cli_run.call_args.args[0], ["codex", "app-server", "daemon", "start"])
                daemon_environment = cli_run.call_args.kwargs["env"]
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
            self.assertEqual((codex_home / "router-threads" / thread_id).read_text(), "router-runtime")
            _, method, params = connection.request.call_args_list[2].args
            self.assertEqual(method, "thread/start")
            self.assertTrue(params["developerInstructions"].startswith("Route this thread."))
            self.assertIn(thread_start.UNCONFIRMED_WORKER_WAKE, params["developerInstructions"])
            self.assertEqual(params["config"]["model_auto_compact_token_limit"], 202000)
            self.assertTrue(params["config"]["features"]["subagent_default_context_limits"])
            self.assertTrue(params["config"]["features"]["wake_on_agent_messages"])
            self.assertEqual(params["config"]["features"]["multi_agent_v2"], {"enabled": True})
            self.assertNotIn("wake_on_agent_messages", profile.read_text(encoding="utf-8"))
            self.assertEqual(params["approvalPolicy"], "on-request")
            self.assertEqual(params["approvalsReviewer"], "auto_review")
            self.assertEqual(params["sandbox"], "workspace-write")
            self.assertEqual(params["threadSource"], "user")
            self.assertEqual(connection.request.call_args_list[3].args[1:], (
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
                mock.patch.object(thread_start, "router_wake_supported", return_value=False),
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


class RouterResumeTests(unittest.TestCase):
    previous = "123e4567-e89b-12d3-a456-426614174000"
    fork = "123e4567-e89b-12d3-a456-426614174001"
    profile = {"developer_instructions": "Route this session.", thread_start.COMPACT_LIMIT: 202000}

    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.cwd = Path(temporary)
        self.markers = self.cwd / "router-threads"
        self.connection = self.enterContext(mock.patch.object(thread_start, "server_connection")).return_value.__enter__.return_value
        self.enterContext(mock.patch.object(thread_start, "start_daemon"))
        self.capabilities = WAKE_CAPABILITIES
        self.base_features = {}
        self.expected_wait = thread_start.PASSIVE_WORKER_WAIT
        self.expected_config = {
            thread_start.COMPACT_LIMIT: 202000,
            "features": {"wake_on_agent_messages": True, "multi_agent_v2": {"enabled": True}},
        }
        self.launch = self.enterContext(mock.patch.object(
            thread_start, "launch_terminal", wraps=thread_start.launch_terminal, return_value=0,
        ))
        self.status = "notLoaded"
        self.runtime = "router-runtime"
        self.connection.request.side_effect = self.request

    def request(self, _, method, params):
        if method == "thread/list":
            return {"data": [{"id": self.previous, "name": "A session"}]}
        if method == "experimentalFeature/list":
            return self.capabilities
        if method == "config/read":
            return {"config": {"features": self.base_features}}
        if method == "thread/read":
            return {"thread": {"id": self.previous, "sessionId": "old-runtime", "status": {"type": self.status}}}
        if method == "thread/unsubscribe":
            self.assertEqual(params, {"threadId": self.previous})
            return {}
        if method in {"thread/resume", "thread/fork"}:
            self.assertEqual(params["threadId"], self.previous)
            self.assertTrue(params["developerInstructions"].startswith(self.profile["developer_instructions"]))
            self.assertIn(self.expected_wait, params["developerInstructions"])
            self.assertEqual(params["config"], self.expected_config)
            return {"thread": {"id": self.fork if method == "thread/fork" else self.previous, "sessionId": self.runtime}}
        raise AssertionError(method)

    def run_launcher(self, *args):
        return thread_start.launch_existing_router("codex", self.profile, self.markers, list(args), self.cwd)

    def test_last_promotes_unmarked_thread_and_keeps_prompt(self):
        self.assertEqual(self.run_launcher("-C", "subdir", "resume", "--last", "continue work"), 0)
        self.connection.request.assert_any_call(4, "thread/list", {
            "currentAccountOnly": True, "modelProviders": [], "sortKey": "updated_at",
            "cwd": str(self.cwd / "subdir"), "limit": 1,
        })
        self.launch.assert_called_once_with("codex", ["-C", "subdir", "resume", self.previous, "continue work"])
        self.assertEqual((self.markers / self.previous).read_text(), self.runtime)

    def test_explicit_id_and_name(self):
        for target in (self.previous, "A session"):
            self.run_launcher("resume", target, "continue work")
            self.launch.assert_called_with("codex", ["resume", self.previous, "continue work"])

    def test_picker_all_promotes_selected_thread(self):
        with (mock.patch.object(sys.stdin, "isatty", return_value=True),
              mock.patch("builtins.input", return_value="1"),
              contextlib.redirect_stderr(io.StringIO())):
            self.run_launcher("resume", "--all")
        first_params = self.connection.request.call_args_list[0].args[2]
        self.assertNotIn("cwd", first_params)
        self.launch.assert_called_once_with("codex", ["resume", self.previous, "--all"])

    def test_interactive_resume_relies_on_the_profile_for_approvals(self):
        self.status = "active"
        self.runtime = "old-runtime"
        self.markers.mkdir()
        (self.markers / self.previous).write_text(self.runtime)
        self.launch.return_value = mock.DEFAULT
        with (
            mock.patch.object(thread_start.subprocess, "call", return_value=0) as invoke,
            mock.patch.object(sys.stdin, "isatty", return_value=True),
            mock.patch("builtins.input", return_value="1"),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            for arguments in (("resume", "--last"), ("resume",)):
                with self.subTest(arguments=arguments):
                    self.assertEqual(self.run_launcher(*arguments), 0)
                    invoke.assert_called_with([
                        "codex", "--remote", "unix://", "--profile", "gpt", "resume", self.previous,
                    ])

    def test_exec_resume_and_fork(self):
        self.expected_wait = thread_start.UNCONFIRMED_WORKER_WAKE
        self.run_launcher("exec", "--json", "resume", "--last", "continue work")
        self.launch.assert_called_with("codex", ["exec", "--json", "resume", self.previous, "continue work"])
        self.expected_wait = thread_start.PASSIVE_WORKER_WAIT
        self.run_launcher("fork", "--last")
        self.launch.assert_called_with("codex", ["resume", self.fork])
        self.assertEqual((self.markers / self.fork).read_text(), self.runtime)

    def test_exec_resume_dispatch_applies_server_settings_and_keeps_output_and_prompt(self):
        profile = self.cwd / "router.toml"
        profile.write_text('developer_instructions = "Route this session."\n'
                           'model_auto_compact_token_limit = 202000\n', encoding="utf-8")
        self.launch.return_value = mock.DEFAULT
        self.expected_wait = thread_start.UNCONFIRMED_WORKER_WAKE
        with (
            mock.patch.dict(os.environ, {"CODEX_HOME": str(self.cwd)}),
            mock.patch.object(sys, "argv", [
                "gpt_thread.py", "--codex", "native-cli", "--profile", str(profile),
                "--cwd", str(self.cwd), "--dispatch", "--", "e", "--color", "never", "--json",
                "-C", "subdir", "--remote", "unix://", "resume", "--last", "--all",
                "--include-non-interactive", "--", "--all",
            ]),
            mock.patch.object(thread_start.subprocess, "call", return_value=0) as invoke,
        ):
            self.assertEqual(thread_start.main(), 0)

        filters = self.connection.request.call_args_list[0].args[2]
        self.assertNotIn("cwd", filters)
        self.assertIn("exec", filters["sourceKinds"])
        self.connection.request.assert_any_call(2, "thread/resume", {
            "threadId": self.previous, "excludeTurns": True,
            "config": self.expected_config,
            "developerInstructions": f'{self.profile["developer_instructions"]}\n\n{self.expected_wait}'
                                     f'\n\n{thread_start.WORKER_WAIT_FALLBACK}',
            "cwd": str(self.cwd / "subdir"), "approvalPolicy": "on-request",
            "approvalsReviewer": "auto_review", "sandbox": "workspace-write",
        })
        self.connection.drain_while_attached.assert_called_once()
        invoke.assert_called_once_with([
            "native-cli", "e", "--color", "never", "--json", "--remote", "unix://",
            "resume", self.previous, "--", "--all",
        ])

    def test_explicit_no_daemon_uses_the_router_profile_once(self):
        with mock.patch.object(thread_start.subprocess, "call", return_value=0) as invoke:
            self.assertEqual(self.run_launcher("--no-daemon", "resume", "--last"), 0)
        self.assertEqual(invoke.call_args.args[0], [
            "codex", "--profile", "gpt", "--no-daemon", "resume", "--last",
        ])
        self.assertEqual(invoke.call_args.kwargs["env"]["AGENT_ROLE"], "router")
        self.connection.request.assert_not_called()

    def test_resume_preserves_profile_opt_out(self):
        self.expected_wait = thread_start.UNCONFIRMED_WORKER_WAKE
        for opt_out in ({"wake_on_agent_messages": False}, {"multi_agent_v2": False},
                        {"multi_agent_v2": {"enabled": False, "hide_spawn_agent_metadata": False}}):
            with self.subTest(opt_out=opt_out):
                features = {"multi_agent": True, **opt_out}
                self.profile = dict(self.profile, features=features)
                self.expected_config = {thread_start.COMPACT_LIMIT: 202000, "features": features}
                self.assertEqual(self.run_launcher("resume", self.previous), 0)

    def test_resume_preserves_explicit_base_opt_out(self):
        self.expected_wait = thread_start.UNCONFIRMED_WORKER_WAKE
        self.base_features = {"multi_agent_v2": {"enabled": False}}
        self.expected_config = {thread_start.COMPACT_LIMIT: 202000}
        self.assertEqual(self.run_launcher("resume", self.previous), 0)

    def test_disabled_workers_are_not_enabled_by_the_router_default(self):
        self.expected_wait = thread_start.UNCONFIRMED_WORKER_WAKE
        self.expected_config["features"] = {"multi_agent": False}
        self.assertEqual(self.run_launcher("resume", self.previous, "--disable", "multi_agent"), 0)

    def test_attached_fork_keeps_profile_and_global_worker_options(self):
        native = {"expose_spawn_agent_model_overrides": True}
        self.base_features = {"multi_agent_v2": native}
        features = {"multi_agent_v2": {"hide_spawn_agent_metadata": False}, "hooks": True}
        self.profile = dict(self.profile, features=features)
        self.expected_config["features"].update(hooks=True, multi_agent_v2={
            **native, **features["multi_agent_v2"], "enabled": True,
        })
        self.assertEqual(self.run_launcher("fork", self.previous), 0)
        self.assertNotIn("enabled", features["multi_agent_v2"])

    def test_resume_honors_explicit_feature_options_without_consuming_other_flags(self):
        self.expected_wait = thread_start.UNCONFIRMED_WORKER_WAKE
        self.expected_config["features"] = {"wake_on_agent_messages": False, "multi_agent_v2": False}
        args = ["--model", "custom", "--disable", "wake_on_agent_messages", "resume",
                self.previous, "-cfeatures.multi_agent_v2=false", "--no-alt-screen"]
        self.assertEqual(self.run_launcher(*args), 0)
        self.launch.assert_called_once_with("codex", args)

    def test_resume_skips_default_when_runtime_does_not_support_it(self):
        self.expected_wait = thread_start.UNCONFIRMED_WORKER_WAKE
        self.capabilities = {"data": WAKE_CAPABILITIES["data"][:1]}
        self.expected_config = {thread_start.COMPACT_LIMIT: 202000}
        self.assertEqual(self.run_launcher("resume", self.previous), 0)

    def test_attached_unmarked_session_opens_a_router_fork(self):
        for status in ("active", "idle"):
            with self.subTest(status=status), contextlib.redirect_stderr(io.StringIO()) as log:
                self.status = status
                self.runtime = "old-runtime"
                self.assertEqual(self.run_launcher("resume", "--last", "continue work"), 0)
                self.assertIn("new router thread", log.getvalue())
        self.assertEqual((self.markers / self.fork).read_text(), self.runtime)
        self.assertFalse((self.markers / self.previous).exists())
        self.launch.assert_called_with("codex", ["resume", self.fork, "continue work"])

    def test_idle_session_can_be_rebuilt_and_loaded_router_can_be_rejoined(self):
        self.status = "idle"
        self.run_launcher("resume", self.previous)
        (self.markers / self.previous).write_text("old-runtime")
        self.runtime = "old-runtime"
        with contextlib.redirect_stderr(io.StringIO()) as notice:
            self.run_launcher("resume", self.previous)
        self.assertIn("loaded router keeps its current settings", notice.getvalue())
        self.launch.assert_called_with("codex", ["resume", self.previous])
        self.assertEqual(self.launch.call_count, 2)


if __name__ == "__main__":
    unittest.main()
