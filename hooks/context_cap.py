"""Context cap hook: warn an agent at its cap, and hard-stop its work past a hard limit.

Works for three harnesses:
- Claude Code (snake_case hook protocol, subagent transcripts, agent_id/agent_type)
- Codex CLI (snake_case hook protocol, rollout files with session_meta and token_count)
- Antigravity / agy (camelCase hook protocol, PreToolUse deny + PreInvocation
  systemMessage injection, transcript.jsonl PLANNER_RESPONSE token counts, and
  model-aware window clamping for 512K vs 1M Gemini models).

PostToolUse / PreInvocation (soft): tell the agent once, then every further 40k,
that it is over its cap and must commit a transfer note at the next safe point.

PreToolUse (hard): past HARD_FACTOR x cap (per kind in HARD_FACTORS), refuse every tool call except git
inspection and commits (status, diff, log, show, add, commit, worktree list), so
the agent cannot keep working but can still save what it has. Applies to
subagents only; the main session (the person's own console or a router) is
never blocked.

Replaces routers polling workers for their size. After each tool call (or before
the next invocation on Antigravity) this reads the tail of the calling agent's
own transcript, takes the context size of its latest model turn (input + cache
read + cache write tokens), and if that is over the cap for its agent type,
injects one short note into that agent's context. It reminds again only after a
further step of growth. It never blocks a tool unless over the hard limit and
never fails the call: any error is swallowed.

Caps by agent type (prefix match), overridable with CONTEXT_CAP_<PREFIX> env
vars in thousands of tokens, e.g. CONTEXT_CAP_CODER=250:
  coder*     250k  builder: commit + transfer note, stop
  verifier*  200k  verifier: commit what you have as Handoff: verify, stop
  worker-*   100k  light helper: report and stop (a bare "worker" is a general role)
  trial-*    400k  long solo trial run: update and commit NOTES.md for a successor, stop;
                   hard limit 450k (HARD_FACTORS)
  research-* 400k  long research run: update and commit the notes file for a successor, stop;
                   hard limit 450k (380k / 430k on 512K models such as Gemini 4 Neon)
  advanced-research-*
             500k  as research-*, at max effort; hard limit 550k
                   (420k / 460k on 512K models such as Gemini 4 Neon)
  (other subagent) 200k
  main session     notes for launcher-marked router threads or AGENT_ROLE=router,
                   at CONTEXT_CAP_MAIN (default 185k); never blocked. Other main sessions,
                   such as research, get nothing.

SessionStart with source "compact" (router launcher only, or compaction drop
detection on Antigravity): after an automatic or manual compaction, tell the
router to re-read its state file and reconcile from git before acting on the
summary.

Diagnostics: set CONTEXT_CAP_TRACE=<file> to append each call's event, tool, agent
and transcript path to that file (verified this way on Codex CLI 0.160: subagent
tool calls carry the subagent's own session file).
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path

CAPS = {"coder": 250, "verifier": 200, "worker": 100, "trial": 400, "research": 400,
        "advanced-research": 500}
OTHER_SUBAGENT = 200
MAIN = 185
REMIND_STEP = 40  # thousand tokens between reminders
HARD_FACTOR = 1.2
HARD_FACTORS = {"trial": 1.125, "research": 1.125,  # 400k cap -> 450k hard limit
                "advanced-research": 1.1}  # 500k cap -> 550k hard limit
# Antigravity 512K-window models (e.g. Gemini 4 Neon) need research caps below 512k.
AGY_512K_LIMITS = {
    "trial": (380, 430),
    "research": (380, 430),
    "advanced-research": (420, 460),
}
ROLE_TAG_RE = re.compile(r"\[role:\s*([a-z0-9][a-z0-9_-]*)\]", re.IGNORECASE)
ALLOWED_GIT = ("status", "diff", "log", "show", "add", "commit", "worktree list", "rev-parse", "branch --show-current")
HARD_MESSAGE = ("Hard context limit: your context is {k}k tokens, past the hard limit of {hard}k ({cap}k cap). Further "
                "work is refused. Only git status/diff/log/show/add/commit are allowed. Commit what you have now (WIP is "
                "fine, say so) and a transfer note as an empty commit: what is established, what you were midway "
                "through, what a successor would rediscover, the next step. Then end your turn with a short report.")

MESSAGES = {
    "coder": ("Context check: your context is {k}k tokens, over the {cap}k builder cap. At the next safe point "
              "(tests green or a coherent step done) commit your work and a transfer note (an empty commit with facts "
              "only: established, midway, would be rediscovered, next step), then stop and report. If you are a few "
              "turns from finishing the whole task, finish first."),
    "verifier": ("Context check: your context is {k}k tokens, over the {cap}k verifier cap. Finish the check you are "
                 "on, commit what you have as `Handoff: verify` stating what is still unresolved, then stop and report."),
    "trial": ("Context check: your context is {k}k tokens, over the {cap}k cap for a trial run. At the next safe "
              "point bring NOTES.md up to date so a fresh successor can continue: what works, results so far, "
              "what you were midway through, what you tried that failed, the next steps. Commit it with your "
              "code, then stop and report. Past the hard limit only git commands are allowed."),
    "research": ("Context check: your context is {k}k tokens, over the {cap}k cap for a research run. At the next "
                 "safe point bring your notes file up to date so a fresh successor can continue: what is proved, "
                 "refuted or measured, what you were midway through, what failed, the next steps. Commit it, then "
                 "stop and report. Past the hard limit only git commands are allowed."),
    "advanced-research": ("Context check: your context is {k}k tokens, over the {cap}k cap for an advanced research "
                          "run. At the next safe point bring your notes file up to date so a fresh successor can "
                          "continue: what is proved, refuted or measured, what you were midway through, what failed, "
                          "the next steps. Commit it, then stop and report. Past the hard limit only git commands are "
                          "allowed."),
    "worker": "Context check: your context is {k}k tokens, over the {cap}k cap for a light helper. Report what you have and stop.",
    "other": ("Context check: your context is {k}k tokens, over the {cap}k cap. Wrap up: return your conclusions "
              "now, briefly, rather than continuing to read."),
    "main": ("Context check: this router session is at {k}k tokens and will be compacted automatically soon. "
             "Now, before your next dispatch, bring your one-page state file up to date and commit it: what is in "
             "flight (package, branch, worktree, worker tier, round), what you are waiting for, decisions made "
             "since the last commit, and the next step. Anything not in that file or in git may be lost."),
}
AGY_MAIN_MESSAGE = (
    "Context check: this Antigravity router session is at {k}k tokens (over the {cap}k router cap). "
    "Before your next dispatch, bring your one-page state file up to date and commit it: what is in flight "
    "(package, branch, worktree, worker tier, round), what you are waiting for, decisions made since the "
    "last commit, and the next step. Then compact with `/compact` (or start a fresh `agi` session) so "
    "per-turn context stays lean."
)
AFTER_COMPACT = ("This router session was just compacted. The summary above is not your source of truth: re-read your "
                 "one-page state file and the router skill, reconcile from git (worktrees, marker and handoff commits, "
                 "open PRs) as the skill describes, and only then continue. Do not re-dispatch work that git shows is "
                 "already in flight.")


def is_router(data: dict) -> bool:
    if os.environ.get("AGENT_ROLE", "").lower() == "router":
        return True
    session_id = data.get("session_id") or data.get("conversationId")
    if not isinstance(session_id, str):
        return False
    codex_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    if (codex_home / "router-threads" / session_id).is_file():
        return True
    agy_home = Path(os.environ.get("ANTIGRAVITY_CLI_HOME") or Path.home() / ".gemini" / "antigravity-cli")
    return (agy_home / "agi-router-sessions" / session_id).is_file()


def model_window_k(model_name: str | None) -> int | None:
    """Return known Antigravity context window in thousands of tokens, or None if unknown."""
    if not model_name:
        return None
    low = model_name.lower()
    if "neon" in low:
        return 512
    if any(tok in low for tok in ("carbon", "hydrogen", "argon")):
        return 1024
    return None


def agy_limits_for(kind: str, cap: int, model_name: str | None) -> tuple[int, int]:
    """Return (soft_cap_k, hard_limit_k) adjusted for smaller model windows unless env-overridden."""
    hard = int(cap * HARD_FACTORS.get(kind, HARD_FACTOR))
    env_override = os.environ.get(f"CONTEXT_CAP_{kind.upper()}")
    if env_override and env_override.isdigit():
        return cap, hard
    if model_window_k(model_name) == 512 and kind in AGY_512K_LIMITS:
        return AGY_512K_LIMITS[kind]
    return cap, hard


def latest_agy_context(path: Path) -> tuple[int | None, str | None]:
    """Read latest (context_tokens, model_slug) from an Antigravity transcript.jsonl."""
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            fh.seek(max(0, size - 400_000))
            lines = fh.read().decode("utf-8", errors="ignore").splitlines()
    except OSError:
        return None, None
    for line in reversed(lines):
        if '"PLANNER_RESPONSE"' not in line or '"input_tokens"' not in line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry.get("type") != "PLANNER_RESPONSE":
            continue
        try:
            tokens = int(entry.get("input_tokens") or 0) + int(entry.get("cache_read_tokens") or 0)
        except (ValueError, TypeError):
            continue
        model = entry.get("model")
        return tokens, (model if isinstance(model, str) else None)
    return None, None


def identify_agy(data: dict, path: Path | None) -> tuple[str | None, str | None]:
    """Return (agent_id, agent_type) for an Antigravity hook event; (None, None) is a main session."""
    explicit_type = data.get("agentType") or data.get("agentName") or data.get("subagentRole")
    explicit_id = data.get("agentId")
    conv_id = data.get("conversationId") or "subagent"
    if isinstance(explicit_type, str) and explicit_type.strip():
        role = explicit_type.strip().replace("_", "-")
        if role.lower() == "agi-router":
            return None, None
        return str(explicit_id or conv_id), role
    if isinstance(explicit_id, str) and explicit_id.strip():
        return explicit_id.strip(), None
    if path is None:
        return None, None
    try:
        with path.open("rb") as fh:
            first = json.loads(fh.readline().decode("utf-8", errors="ignore"))
    except (OSError, ValueError):
        return None, None
    content = first.get("content") if isinstance(first.get("content"), str) else ""
    tag = ROLE_TAG_RE.search(content)
    source = first.get("source")
    if tag:
        role = tag.group(1).lower().replace("_", "-")
        if role == "agi-router":
            return None, None
        return str(conv_id), role
    if source and source != "USER_EXPLICIT":
        return str(conv_id), None
    return None, None


def handle_antigravity(data: dict) -> int:
    """Handle Antigravity camelCase PreToolUse and PreInvocation hook payloads."""
    event = data.get("hookEventName")
    raw_path = data.get("transcriptPath")
    path = Path(raw_path).expanduser() if isinstance(raw_path, str) and raw_path else None
    who = identify_agy(data, path)
    kind, base_cap = classify(who[1], who[0])
    tokens, transcript_model = latest_agy_context(path) if path else (None, None)
    model_name = transcript_model or (data.get("modelName") if isinstance(data.get("modelName"), str) else None)
    cap, hard = agy_limits_for(kind, base_cap, model_name)

    if event == "PreToolUse":
        # Antigravity PreToolUse requires a `decision` field; "allow" delegates to the next hook or default policy.
        allow = json.dumps({"decision": "allow"})
        if not who[0] or tokens is None:
            print(allow)
            return 0
        k = tokens // 1000
        if k < hard:
            print(allow)
            return 0
        tool_call = data.get("toolCall") if isinstance(data.get("toolCall"), dict) else {}
        tool_name = tool_call.get("name")
        args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}
        cmd_text = args.get("CommandLine") or args.get("command") or ""
        if tool_name == "run_command" and isinstance(cmd_text, str) and git_only(cmd_text):
            print(allow)
            return 0
        print(json.dumps({
            "decision": "deny",
            "reason": HARD_MESSAGE.format(k=k, hard=hard, cap=cap),
        }))
        return 0

    if event == "PreInvocation":
        if kind == "main" and not is_router(data):
            print("{}")
            return 0
        # Persist router marker so resuming later with plain `agy -c` / `/resume` keeps router hooks active.
        conv_id = data.get("conversationId")
        if kind == "main" and isinstance(conv_id, str) and conv_id and os.environ.get("AGENT_ROLE", "").lower() == "router":
            agy_home = Path(os.environ.get("ANTIGRAVITY_CLI_HOME") or Path.home() / ".gemini" / "antigravity-cli")
            marker = agy_home / "agi-router-sessions" / conv_id
            if not marker.is_file():
                try:
                    marker.parent.mkdir(parents=True, exist_ok=True)
                    marker.write_text("", encoding="utf-8")
                except OSError:
                    pass
        if tokens is None:
            print("{}")
            return 0
        k = tokens // 1000
        conv_key = str(data.get("conversationId") or "x")
        state = Path(tempfile.gettempdir()) / "claude-context-cap" / f"agy-{conv_key}.json"
        state.parent.mkdir(parents=True, exist_ok=True)
        try:
            saved = json.loads(state.read_text(encoding="utf-8"))
            last = int(saved.get("last", 0))
            peak = int(saved.get("peak", 0))
        except (OSError, ValueError, TypeError, AttributeError):
            last, peak = 0, 0

        # Detect router compaction via a sharp drop in active context tokens.
        if kind == "main" and peak >= 100 and k <= peak - 50 and k < int(peak * 0.6):
            state.write_text(json.dumps({"last": 0, "peak": k}), encoding="utf-8")
            print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": AFTER_COMPACT}}]}))
            return 0

        new_peak = max(peak, k)
        if k < cap or (last and k < last + REMIND_STEP):
            if new_peak != peak:
                state.write_text(json.dumps({"last": last, "peak": new_peak}), encoding="utf-8")
            print("{}")
            return 0

        state.write_text(json.dumps({"last": k, "peak": new_peak}), encoding="utf-8")
        template = AGY_MAIN_MESSAGE if kind == "main" else MESSAGES[kind]
        print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": template.format(k=k, cap=cap)}}]}))
        return 0

    print("{}")
    return 0


def latest_context_tokens(path: Path) -> int | None:
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            fh.seek(max(0, size - 400_000))
            lines = fh.read().decode("utf-8", errors="ignore").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        if '"token_count"' in line:  # Codex: input_tokens already includes cached input
            try:
                usage = json.loads(line)["payload"]["info"]["last_token_usage"]
                return int(usage.get("input_tokens") or 0)
            except (ValueError, KeyError, TypeError):
                continue
        if '"usage"' not in line:
            continue
        try:
            usage = json.loads(line)["message"]["usage"]
        except (ValueError, KeyError, TypeError):
            continue
        return sum(int(usage.get(k) or 0) for k in
                   ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
    return None


def identify(data: dict, path: Path) -> tuple[str | None, str | None] | None:
    """Return (agent_id, agent_type) for the caller; (None, None) is a main session; None means skip."""
    if data.get("agent_id") or data.get("agent_type"):
        return data.get("agent_id"), data.get("agent_type")
    try:
        with path.open("rb") as fh:
            first = json.loads(fh.readline().decode("utf-8", errors="ignore"))
    except (OSError, ValueError):
        return None, None
    if first.get("type") != "session_meta":
        return None, None
    source = (first.get("payload") or {}).get("source")
    if not isinstance(source, dict) or "subagent" not in source:
        return None, None
    spawn = (source.get("subagent") or {}).get("thread_spawn") if isinstance(source.get("subagent"), dict) else None
    if not isinstance(spawn, dict):
        return None  # the harness's own helper threads (approval reviewers and similar): leave alone
    role = spawn.get("agent_role") or str(spawn.get("agent_path") or "").rstrip("/").rsplit("/", 1)[-1]
    return str(first["payload"].get("id") or "subagent"), role.replace("_", "-")


def classify(agent_type: str | None, agent_id: str | None) -> tuple[str, int]:
    if not agent_id and not agent_type:
        kind, cap = "main", MAIN
    else:
        name = (agent_type or "").lower()
        kind, cap = "other", OTHER_SUBAGENT
        for prefix, default in CAPS.items():
            if name.startswith(prefix + "-") or name == prefix != "worker":  # Codex's built-in "worker" is general-purpose
                kind, cap = prefix, default
                break
    env = os.environ.get(f"CONTEXT_CAP_{kind.upper()}")
    if env and env.isdigit():
        cap = int(env)
    return kind, cap


def transcript_for(data: dict) -> Path | None:
    agent_id = data.get("agent_id")
    main = data.get("transcript_path")
    if not main:
        return None
    main_path = Path(main)
    if agent_id:
        candidate = main_path.with_suffix("") / "subagents" / f"agent-{agent_id}.jsonl"
        if candidate.exists():
            return candidate
        if main_path.name == f"agent-{agent_id}.jsonl":
            return main_path
        return None  # never measure the parent's transcript on a subagent's behalf
    return main_path


def git_only(command: str) -> bool:
    import re
    segments = [seg.strip() for seg in re.split(r"&&|\|\||;|\||\n", command) if seg.strip()]
    if not segments:
        return False
    for seg in segments:
        seg = re.sub(r"^(cd\s+\S+|git\s+-C\s+\S+)\s*", lambda m: "git " if m.group(0).startswith("git") else "", seg).strip()
        if not seg:
            continue  # a bare `cd <dir>` segment
        if not seg.startswith("git "):
            return False
        rest = seg[4:].strip()
        if not any(rest.startswith(a) for a in ALLOWED_GIT):
            return False
    return True


def command_text(tool_input: dict) -> str:
    command = tool_input.get("command", "")
    if isinstance(command, list):  # argv form, e.g. ["bash", "-lc", "git status"]
        command = command[-1] if command else ""
    return command if isinstance(command, str) else ""


def pre_tool(data: dict) -> int:
    path = transcript_for(data)
    who = identify(data, path) if path else None
    if not who or not who[0]:
        return 0  # never block the main session
    kind, cap = classify(who[1], who[0])
    tokens = latest_context_tokens(path)
    if tokens is None:
        return 0
    k, hard = tokens // 1000, int(cap * HARD_FACTORS.get(kind, HARD_FACTOR))
    if k < hard:
        return 0
    if git_only(command_text(data.get("tool_input") or {})):
        return 0
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": HARD_MESSAGE.format(k=k, hard=hard, cap=cap)}}))
    return 0


def main() -> int:
    data: dict | None = None
    try:
        data = json.load(sys.stdin)
        trace = os.environ.get("CONTEXT_CAP_TRACE")
        if trace:  # diagnostics only: which events reach the hook, and with which fields
            keys = ("hookEventName", "conversationId", "modelName", "transcriptPath") if "hookEventName" in data else (
                "hook_event_name", "tool_name", "agent_id", "agent_type", "transcript_path")
            with open(trace, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({k: data.get(k) for k in keys}) + "\n")
        if "hookEventName" in data:
            return handle_antigravity(data)
        if data.get("hook_event_name") == "PreToolUse":
            return pre_tool(data)
        if data.get("hook_event_name") == "SessionStart":
            if data.get("source") == "compact" and is_router(data) and not data.get("agent_type"):
                print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                                         "additionalContext": AFTER_COMPACT}}))
            return 0
        path = transcript_for(data)
        if path is None:
            return 0
        who = identify(data, path)
        if who is None:
            return 0
        kind, cap = classify(who[1], who[0])
        if kind == "main" and not is_router(data):
            return 0  # research and other interactive sessions are left alone
        tokens = latest_context_tokens(path)
        if tokens is None:
            return 0
        k = tokens // 1000
        if k < cap:
            return 0
        key = f"{data.get('session_id', 'x')}-{who[0] or 'main'}"
        state = Path(tempfile.gettempdir()) / "claude-context-cap" / f"{key}.txt"
        state.parent.mkdir(parents=True, exist_ok=True)
        try:
            last = int(state.read_text())
        except (OSError, ValueError):
            last = 0
        if last and k < last + REMIND_STEP:
            return 0
        state.write_text(str(k))
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                                 "additionalContext": MESSAGES[kind].format(k=k, cap=cap)}}))
    except Exception:  # a hook must never break the tool call
        if isinstance(data, dict) and "hookEventName" in data:
            if data.get("hookEventName") == "PreToolUse":
                print(json.dumps({"decision": "allow"}))
            else:
                print("{}")
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
