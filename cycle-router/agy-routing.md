# Worker selection for the Antigravity (`agi`) router

Use this reference for sessions started with the `agi` launcher. The cycle
router skill and its repository extension determine each worker's
responsibility, lane, verification duties, and handoff.

## Dynamic model naming

Google Antigravity releases new top models under new names (for example,
Gemini 4 Argon -> Carbon -> Hydrogen -> Neon, and future generations). Never
hardcode a model version in briefs or skills:

- `agi` resolves live model slugs from `agy models` (cached for 24h; refresh
  with `agi models --refresh`) using `~/.gemini/config/agi.config.json`.
- **Workhorse (default):** the newest available **Neon** model at **high**
  effort (`gemini-4-neon-high` today). If Neon is retired or renamed later,
  `agi` falls back automatically to the top standalone Gemini model listed by
  `agy models` at high effort and notifies on stderr.
- **Advisor:** the newest available **Carbon** model at its highest available
  effort (`max` > `xhigh` > `high`; `gemini-4-carbon-high` today). See
  [Advisor](agy-advisor.md).
- **Light tier:** Antigravity's `flash` subagent tier (and `hydrogen` / `flash`
  in `agi.config.json`, `gemini-4-hydrogen-medium` today).

## Dispatch rules

- The default for every unqualified package-cycle assignment (`coder-standard`,
  `coder-strong`, `verifier-standard`, `verifier-strong`) is the router's
  workhorse model (`model: inherit` -> Neon High). `worker-light` uses
  `model: flash`.
- Include `[role:<name>]` (for example, `[role:coder-strong]` or
  `[role:verifier-strong]`) on the first line of every subagent prompt so the
  Antigravity context-cap hook enforces the exact role limit.
- For a genuinely hard decision or stalled plan, consult the
  [Advisor](agy-advisor.md) on Carbon for direction. Include that reference and
  permission in worker briefs.
- Because Antigravity's `invoke_subagent` tool only selects abstract tiers
  (`inherit`, `flash_lite`, `flash`, `pro`), exact model pinning (such as
  Carbon for Advisor, Neon XHigh, or Carbon for an explicit research run) uses
  `agi advise` or a headless `agy -p --agent <role> --model <slug>` run when
  the user explicitly authorizes that model.
- An explicit request for Carbon or Neon XHigh authorizes it for the named
  parts or stated count only. Carry the choice through a retry only when the
  user granted it for that retry. Choose the default workhorse for automatic
  escalation to a strong role.
- If a requested model or effort is unavailable in `agi models`, report the
  unavailable setting before dispatching that assignment.
- Select the skill role independently of the model: `coder-standard` /
  `coder-strong`, `verifier-standard` / `verifier-strong`, `worker-light`,
  `research-neon` / `research-carbon`, and `advanced-research-neon` /
  `advanced-research-carbon`. Keep the independent verifier role for full-lane
  verification.

## Event-based waiting (no polling)

Antigravity delivers subagent messages and task completions reactively at the
runtime level:

- After calling `invoke_subagent`, end your turn without calling more tools.
  The runtime automatically resumes the router when any subagent replies or
  finishes.
- **Never poll:** do not call `manage_subagents(Action="list")`, `manage_task`
  status loops, `schedule` polling timers, or shell `sleep` commands to check
  on workers or inspect their context size.
- **Owner side questions while workers are running:** answer the owner
  concisely and end your turn cleanly; active subagents stay attached and still
  wake the router when they finish. If a subagent notification already arrived
  during that side conversation, process it and continue the cycle before going
  idle.

## Context windows and policy caps

Antigravity model context windows differ by family:

- **Gemini 4 Neon:** up to **512K tokens** in Antigravity sessions.
- **Gemini 4 Carbon / Hydrogen:** up to **1M (1,048,576) tokens** natively.
- Always-on rules share a 20k-token budget (24 KB per rule file).

Policy caps enforced by `hooks/context_cap.py` (overridable via
`CONTEXT_CAP_<KIND>`):

| Role | Soft warning | Hard stop | Notes |
| --- | ---: | ---: | --- |
| Router (`agi`) | 185k | never blocked | Commit one-page state and run `/compact` (or restart fresh) |
| `coder-*` | 250k | 300k | Well inside 512K; avoids attention drop and per-turn quota bloat |
| `verifier-*` | 200k | 240k | Fresh verifier every round |
| `worker-*` | 100k | 120k | Light helpers report and stop |
| `research-*` | 380k (Neon) / 400k (1M) | 430k (Neon) / 450k (1M) | Clamped automatically on 512K models |
| `advanced-research-*` | 420k (Neon) / 500k (1M) | 460k (Neon) / 550k (1M) | Clamped automatically below Neon's 512K ceiling |
| Other subagents | 200k | 240k | Default backstop |

Antigravity does not expose a configurable automatic compaction threshold flag
like Claude Code's `--autocompact` or Codex's `model_auto_compact_token_limit`.
When the 185k reminder fires in an `agi` router session, update and commit the
one-page state file, then run `/compact` (or start a fresh `agi` session).
After any compaction, re-read the state file and reconcile from git before
acting on the summary.
