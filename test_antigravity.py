"""Focused tests for the Antigravity (agy) adapter, agi launcher, hooks and installer."""
import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "bin"))
sys.path.insert(0, str(ROOT / "hooks"))

import agi_launcher
import context_cap
import install


SAMPLE_AGY_MODELS = """Fetching available models...
gemini-4-neon-high\tGemini 4 Neon (High)
gemini-4-neon-xhigh\tGemini 4 Neon (XHigh)
gemini-4-neon-medium\tGemini 4 Neon (Medium)
gemini-4-neon-low\tGemini 4 Neon (Low)
gemini-4-carbon-medium\tGemini 4 Carbon (Medium)
gemini-4-carbon-high\tGemini 4 Carbon (High)
gemini-4-carbon-low\tGemini 4 Carbon (Low)
gemini-4-hydrogen-high\tGemini 4 Hydrogen (High)
gemini-4-hydrogen-xhigh\tGemini 4 Hydrogen (XHigh)
gemini-4-hydrogen-medium\tGemini 4 Hydrogen (Medium)
gemini-4-hydrogen-low\tGemini 4 Hydrogen (Low)
gemini-pro-orchestrator-neon\tOrchestrator (Neon)
gemini-pro-orchestrator\tOrchestrator (Carbon)
claude-opus-5-5-high\tClaude Opus 5.5 (High)
"""


class AgiLauncherTests(unittest.TestCase):
    def setUp(self):
        self.catalog = agi_launcher.parse_models_output(SAMPLE_AGY_MODELS)
        self.config = json.loads(json.dumps(agi_launcher.DEFAULT_CONFIG))

    def test_resolves_current_neon_carbon_hydrogen_roles(self):
        with patch.dict(os.environ, {}, clear=False):
            for var in ("AGI_MODEL", "AGI_EFFORT", "AGI_ADVISOR_MODEL", "AGI_LIGHT_MODEL"):
                os.environ.pop(var, None)
            workhorse = agi_launcher.resolve_role("workhorse", self.catalog, self.config)
            workhorse_xhigh = agi_launcher.resolve_role("workhorse", self.catalog, self.config, effort_override="xhigh")
            advisor = agi_launcher.resolve_role("advisor", self.catalog, self.config, exclude_families={"neon"})
            light = agi_launcher.resolve_role("light", self.catalog, self.config)
        self.assertEqual(workhorse["slug"], "gemini-4-neon-high")
        self.assertEqual(workhorse["source"], "matched")
        self.assertEqual(workhorse_xhigh["slug"], "gemini-4-neon-xhigh")
        self.assertEqual(advisor["slug"], "gemini-4-carbon-high")
        self.assertEqual(light["slug"], "gemini-4-hydrogen-medium")

    def test_prefers_newer_version_and_higher_advisor_effort(self):
        upgraded = agi_launcher.parse_models_output(
            "gemini-5-neon-high\tGemini 5 Neon (High)\n"
            "gemini-4-neon-high\tGemini 4 Neon (High)\n"
            "gemini-4-carbon-high\tGemini 4 Carbon (High)\n"
            "gemini-4-carbon-max\tGemini 4 Carbon (Max)\n"
        )
        workhorse = agi_launcher.resolve_role("workhorse", upgraded, self.config)
        advisor = agi_launcher.resolve_role("advisor", upgraded, self.config, exclude_families={"neon"})
        self.assertEqual(workhorse["slug"], "gemini-5-neon-high")
        self.assertEqual(advisor["slug"], "gemini-4-carbon-max")

    def test_auto_falls_back_when_google_renames_top_models(self):
        renamed = agi_launcher.parse_models_output(
            "gemini-5-xenon-high\tGemini 5 Xenon (High)\n"
            "gemini-5-xenon-xhigh\tGemini 5 Xenon (XHigh)\n"
            "gemini-5-quartz-xhigh\tGemini 5 Quartz (XHigh)\n"
            "gemini-5-quartz-high\tGemini 5 Quartz (High)\n"
            "gemini-5-hydrogen-medium\tGemini 5 Hydrogen (Medium)\n"
            "gemini-pro-orchestrator\tOrchestrator\n"
        )
        workhorse = agi_launcher.resolve_role("workhorse", renamed, self.config)
        advisor = agi_launcher.resolve_role("advisor", renamed, self.config, exclude_families={"xenon"})
        self.assertEqual(workhorse["slug"], "gemini-5-xenon-high")
        self.assertEqual(workhorse["source"], "auto-top")
        self.assertIn("xenon", workhorse["note"])
        self.assertEqual(advisor["slug"], "gemini-5-quartz-xhigh")
        self.assertEqual(advisor["source"], "auto-top")

    def test_offline_empty_catalog_uses_configured_fallback(self):
        workhorse = agi_launcher.resolve_role("workhorse", [], self.config)
        advisor = agi_launcher.resolve_role("advisor", [], self.config)
        self.assertEqual(workhorse["slug"], "gemini-4-neon-high")
        self.assertEqual(workhorse["source"], "fallback")
        self.assertEqual(advisor["slug"], "gemini-4-carbon-high")

    def test_build_router_command_variants(self):
        cmd, env, notes = agi_launcher.build_router_command("agy", [], self.catalog, self.config)
        self.assertEqual(cmd, ["agy", "--agent", "agi-router", "--mode", "auto", "--model", "gemini-4-neon-high"])
        self.assertEqual(env, {"AGENT_ROLE": "router"})
        self.assertEqual(notes, [])

        cmd_prompt, _, _ = agi_launcher.build_router_command("agy", ["Route next package"], self.catalog, self.config)
        self.assertEqual(cmd_prompt[-2:], ["-i", "Route next package"])

        # Resume must NOT pass --agent agi-router (switching agents forks the conversation)
        # and must preserve the conversation's saved model unless overridden.
        cmd_resume, env_resume, _ = agi_launcher.build_router_command("agy", ["resume"], self.catalog, self.config)
        self.assertNotIn("--agent", cmd_resume)
        self.assertNotIn("--model", cmd_resume)
        self.assertIn("--continue", cmd_resume)
        self.assertEqual(env_resume, {"AGENT_ROLE": "router"})

        cmd_resume_id, _, _ = agi_launcher.build_router_command(
            "agy", ["resume", "conv-123", "Continue routing"], self.catalog, self.config
        )
        self.assertNotIn("--agent", cmd_resume_id)
        self.assertNotIn("--model", cmd_resume_id)
        self.assertIn("--resume", cmd_resume_id)
        self.assertIn("conv-123", cmd_resume_id)
        self.assertEqual(cmd_resume_id[-2:], ["-i", "Continue routing"])

        cmd_c_flag, _, _ = agi_launcher.build_router_command("agy", ["-c", "Next step"], self.catalog, self.config)
        self.assertNotIn("--agent", cmd_c_flag)
        self.assertNotIn("--model", cmd_c_flag)
        self.assertIn("-c", cmd_c_flag)
        self.assertEqual(cmd_c_flag[-2:], ["-i", "Next step"])

        # Direct agy subcommands pass straight through.
        cmd_sub, env_sub, _ = agi_launcher.build_router_command("agy", ["plugin", "list"], self.catalog, self.config)
        self.assertEqual(cmd_sub, ["agy", "plugin", "list"])
        self.assertEqual(env_sub, {})

    def test_build_command_for_research_and_senior_research_agents(self):
        cases = [
            ("research-neon", "gemini-4-neon-high"),
            ("advanced-research-neon", "gemini-4-neon-xhigh"),
            ("research-carbon", "gemini-4-carbon-high"),
            ("advanced-research-carbon", "gemini-4-carbon-high"),
        ]
        for agent, expected_model in cases:
            with self.subTest(agent=agent):
                cmd, env, notes = agi_launcher.build_router_command(
                    "agy", ["--agent", agent], self.catalog, self.config
                )
                self.assertEqual(env, {})  # Research runs are not router sessions.
                self.assertIn("--model", cmd)
                self.assertEqual(cmd[cmd.index("--model") + 1], expected_model)
                self.assertIn(agent, cmd)
                self.assertEqual(notes, [])

    def test_build_advise_command_pins_carbon_advisor(self):
        called = []
        cmd, notes = agi_launcher.build_advise_command(
            "agy",
            ["Is approach A sound?"],
            self.catalog,
            self.config,
            stdin_reader=lambda: called.append(True) or "ignored",
        )
        self.assertEqual(called, [])  # Never blocks reading stdin when a CLI prompt is already given.
        self.assertEqual(
            cmd,
            ["agy", "-p", "Is approach A sound?", "--agent", "advisor",
             "--model", "gemini-4-carbon-high", "--output-format", "text"],
        )
        self.assertEqual(notes, [])

    def test_cache_roundtrip_and_expiry(self):
        with tempfile.TemporaryDirectory() as directory:
            cache_path = Path(directory) / "cache.json"
            agi_launcher.write_cached_models(self.catalog, cache_path)
            models, fresh = agi_launcher.read_cached_models(24, cache_path)
            self.assertTrue(fresh)
            self.assertEqual(len(models), len(self.catalog))
            # Backdate cache beyond TTL.
            payload = json.loads(cache_path.read_text(encoding="utf-8"))
            payload["fetched_at"] = time.time() - 48 * 3600
            cache_path.write_text(json.dumps(payload), encoding="utf-8")
            models_stale, fresh_stale = agi_launcher.read_cached_models(24, cache_path)
            self.assertFalse(fresh_stale)
            self.assertEqual(len(models_stale), len(self.catalog))


class AntigravityContextCapTests(unittest.TestCase):
    def _write_transcript(self, directory: Path, first_step: dict, model: str, input_tok: int, cache_tok: int) -> Path:
        path = directory / "transcript.jsonl"
        lines = [
            json.dumps(first_step),
            json.dumps({
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "model": model,
                "input_tokens": input_tok,
                "cache_read_tokens": cache_tok,
                "output_tokens": 500,
            }),
        ]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def _run_hook(self, payload: dict, env_extra: dict | None = None) -> dict:
        buf = io.StringIO()
        env = dict(os.environ)
        env.pop("AGENT_ROLE", None)
        if env_extra:
            env.update(env_extra)
        with patch.dict(os.environ, env, clear=True), \
                patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), \
                contextlib.redirect_stdout(buf):
            rc = context_cap.main()
        self.assertEqual(rc, 0)
        return json.loads(buf.getvalue())

    def test_pretool_denies_coder_over_hard_limit_but_allows_git_commit(self):
        with tempfile.TemporaryDirectory() as directory:
            transcript = self._write_transcript(
                Path(directory),
                {"step_index": 0, "source": "AGENT", "type": "USER_INPUT", "content": "[role:coder-strong]\nBuild X"},
                "gemini-4-neon-high",
                input_tok=50_000,
                cache_tok=255_000,  # 305k > 300k hard limit for coder
            )
            deny_out = self._run_hook({
                "hookEventName": "PreToolUse",
                "conversationId": "sub-coder-1",
                "transcriptPath": str(transcript),
                "modelName": "gemini-4-neon-high",
                "toolCall": {"id": "t1", "name": "edit_file", "args": {"Path": "foo.py"}},
            })
            self.assertEqual(deny_out["decision"], "deny")
            self.assertIn("305k", deny_out["reason"])

            git_out = self._run_hook({
                "hookEventName": "PreToolUse",
                "conversationId": "sub-coder-1",
                "transcriptPath": str(transcript),
                "modelName": "gemini-4-neon-high",
                "toolCall": {"id": "t2", "name": "run_command", "args": {"CommandLine": "git status && git commit -m wip"}},
            })
            self.assertEqual(git_out, {"decision": "allow"})

    def test_neon_512k_clamps_advanced_research_while_carbon_1m_keeps_500k_550k(self):
        with tempfile.TemporaryDirectory() as directory:
            d = Path(directory)
            # 465k on Neon (512K window) exceeds clamped 460k hard limit.
            t_neon = self._write_transcript(
                d,
                {"step_index": 0, "source": "AGENT", "type": "USER_INPUT", "content": "[role:advanced-research-neon]\nProve X"},
                "gemini-4-neon-high",
                input_tok=65_000,
                cache_tok=400_000,
            )
            neon_out = self._run_hook({
                "hookEventName": "PreToolUse",
                "conversationId": "sub-adv-neon",
                "transcriptPath": str(t_neon),
                "modelName": "gemini-4-neon-high",
                "toolCall": {"id": "t1", "name": "read_file", "args": {"Path": "a.py"}},
            })
            self.assertEqual(neon_out["decision"], "deny")
            self.assertIn("460k", neon_out["reason"])

            # Same 465k on Carbon (1M window) is below 500k/550k -> allowed.
            t_carbon = self._write_transcript(
                d,
                {"step_index": 0, "source": "AGENT", "type": "USER_INPUT", "content": "[role:advanced-research-carbon]\nProve X"},
                "gemini-4-carbon-high",
                input_tok=65_000,
                cache_tok=400_000,
            )
            carbon_out = self._run_hook({
                "hookEventName": "PreToolUse",
                "conversationId": "sub-adv-carbon",
                "transcriptPath": str(t_carbon),
                "modelName": "gemini-4-carbon-high",
                "toolCall": {"id": "t2", "name": "read_file", "args": {"Path": "a.py"}},
            })
            self.assertEqual(carbon_out, {"decision": "allow"})

    def test_router_preinvocation_reminds_at_185k_and_detects_compaction(self):
        with tempfile.TemporaryDirectory() as directory:
            d = Path(directory)
            conv_id = f"router-test-{time.time_ns()}"
            t = self._write_transcript(
                d,
                {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "<USER_REQUEST>Route</USER_REQUEST>"},
                "gemini-4-neon-high",
                input_tok=20_000,
                cache_tok=170_000,  # 190k >= 185k
            )
            # Main session is never blocked on PreToolUse.
            pre_out = self._run_hook({
                "hookEventName": "PreToolUse",
                "conversationId": conv_id,
                "transcriptPath": str(t),
                "modelName": "gemini-4-neon-high",
                "toolCall": {"id": "t1", "name": "run_command", "args": {"CommandLine": "echo hi"}},
            }, env_extra={"AGENT_ROLE": "router"})
            self.assertEqual(pre_out, {"decision": "allow"})

            # Non-router main session gets nothing on PreInvocation.
            non_router = self._run_hook({
                "hookEventName": "PreInvocation",
                "conversationId": conv_id + "-plain",
                "transcriptPath": str(t),
                "modelName": "gemini-4-neon-high",
            })
            self.assertEqual(non_router, {})

            # Router gets 185k reminder with /compact guidance and writes a session marker.
            cli_home = d / "agy-cli"
            warn1 = self._run_hook({
                "hookEventName": "PreInvocation",
                "conversationId": conv_id,
                "transcriptPath": str(t),
                "modelName": "gemini-4-neon-high",
            }, env_extra={"AGENT_ROLE": "router", "ANTIGRAVITY_CLI_HOME": str(cli_home)})
            msg1 = warn1["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("190k", msg1)
            self.assertIn("/compact", msg1)
            self.assertTrue((cli_home / "agi-router-sessions" / conv_id).is_file())

            warn2 = self._run_hook({
                "hookEventName": "PreInvocation",
                "conversationId": conv_id,
                "transcriptPath": str(t),
                "modelName": "gemini-4-neon-high",
            }, env_extra={"AGENT_ROLE": "router", "ANTIGRAVITY_CLI_HOME": str(cli_home)})
            self.assertEqual(warn2, {})

            # Sharp context drop simulates /compact -> still fires even when resumed via plain `agy -c` (no AGENT_ROLE env).
            self._write_transcript(
                d,
                {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "<USER_REQUEST>Route</USER_REQUEST>"},
                "gemini-4-neon-high",
                input_tok=12_000,
                cache_tok=20_000,  # 32k after compact
            )
            compact_out = self._run_hook({
                "hookEventName": "PreInvocation",
                "conversationId": conv_id,
                "transcriptPath": str(t),
                "modelName": "gemini-4-neon-high",
            }, env_extra={"ANTIGRAVITY_CLI_HOME": str(cli_home)})
            self.assertIn("just compacted", compact_out["injectSteps"][0]["systemMessage"]["systemMessage"])


class AntigravityInstallerTests(unittest.TestCase):
    def test_agy_install_merges_hooks_preserves_custom_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            cfg_dir = home / ".gemini" / "config"
            cfg_dir.mkdir(parents=True)
            existing_hooks = {"my-linter": {"PostToolUse": [{"matcher": "edit_file", "hooks": [{"command": "lint"}]}]}}
            (cfg_dir / "hooks.json").write_text(json.dumps(existing_hooks), encoding="utf-8")

            with patch.object(install, "HOME", home), \
                    patch.dict(os.environ, {"ANTIGRAVITY_CONFIG_DIR": str(cfg_dir)}), \
                    patch.object(install, "link_dir") as link_mock, \
                    patch.object(install, "router_path") as path_mock, \
                    contextlib.redirect_stdout(io.StringIO()):
                install.agy()
                first_hooks = (cfg_dir / "hooks.json").read_bytes()
                router_md = (cfg_dir / "agents" / "agi-router.md").read_text(encoding="utf-8")
                self.assertIn((install.ROOT / "cycle-router" / "agy-routing.md").as_posix(), router_md)
                self.assertNotIn("{AGY_ROUTING}", router_md)
                self.assertTrue((cfg_dir / "agents" / "advisor.md").is_file())
                self.assertTrue((cfg_dir / "agents" / "coder-strong.md").is_file())
                self.assertTrue((cfg_dir / "agents" / "advanced-research-neon.md").is_file())
                self.assertTrue((cfg_dir / "agi.config.json").is_file())
                self.assertTrue((home / ".gemini" / "GEMINI.md").is_file())
                merged = json.loads(first_hooks)
                self.assertIn("my-linter", merged)
                self.assertIn("agent-skills-context-cap", merged)
                self.assertTrue((cfg_dir / "hooks.json.bak-agent-skills").is_file())

                # Customize agi.config.json and repeat install: both hooks and config are preserved.
                custom_cfg = '{"workhorse": {"families": ["xenon"]}}\n'
                (cfg_dir / "agi.config.json").write_text(custom_cfg, encoding="utf-8")
                install.agy()
                self.assertEqual((cfg_dir / "hooks.json").read_bytes(), first_hooks)
                self.assertEqual((cfg_dir / "agi.config.json").read_text(encoding="utf-8"), custom_cfg)
                self.assertEqual(link_mock.call_count, 6)
                self.assertEqual(path_mock.call_count, 2)

    def test_all_antigravity_agents_declare_required_tools(self):
        agents_dir = ROOT / "adapters" / "antigravity" / "agents"
        files = sorted(agents_dir.glob("*.md"))
        self.assertGreaterEqual(len(files), 11)
        for path in files:
            text = path.read_text(encoding="utf-8")
            self.assertIn("\ntools:\n", text, f"{path.name} must declare explicit tools")
            self.assertIn("  - run_command\n", text, f"{path.name} missing run_command")
            self.assertIn("  - read_file\n", text, f"{path.name} missing read_file")
        router = (agents_dir / "agi-router.md").read_text(encoding="utf-8")
        self.assertIn("  - invoke_subagent\n", router)
        self.assertIn("Wait reactively, never poll:", router)
        light = (agents_dir / "worker-light.md").read_text(encoding="utf-8")
        self.assertNotIn("  - edit_file\n", light)
        self.assertNotIn("  - write_file\n", light)


if __name__ == "__main__":
    unittest.main()
