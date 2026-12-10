# Triad (`agent-skills`)

**Triad** is a repo-agnostic **router -> coder -> independent verifier** cycle
for coding agents, plus the small tools that make its rules cheap to follow.
Supports **Claude Code** (Claude models), **Codex** (GPT models), and
**Google Antigravity (`agy`)** (Gemini models: Gemini 4 Neon, Gemini 4 Carbon,
Gemini 4 Hydrogen, and dynamically resolved successors). A repository adds its
own facts in its own role skills, which extend these.

| Path | What it is |
| --- | --- |
| `cycle-router/` | Router role: reconcile, pick work, choose the worker tier, brief, wait by event, handoff checks, batching, CI, escalation. `reference.md` holds the marker formats and commands. |
| `cycle-router/heavy_slot.py` | Host-wide memory lock for heavy commands (full suites, Docker builds). Python 3.9+, no dependencies, any harness. `self-test` proves it. |
| `cycle-coder/` | Builder role: scope, regression test per fix, small context, transfer note, handoff by commit. |
| `cycle-verifier/` | Verifier role: failing test before a finding, fake-fix list, what blocks, handoff by commit. |
| `hooks/context_cap.py` | Context-cap hook: a note at a worker's cap, and at 1.2 x the cap every tool is refused except git inspection and commits. Main sessions are never blocked. |
| `adapters/claude-code/` | Worker roles as agent types (model + effort per tier) and the settings to register the hook. |
| `adapters/codex/` | Worker roles as agent TOML files and `hooks.json`. |
| `adapters/antigravity/` | Antigravity (`agy`) custom agents (`agi-router`, workers, research, `advisor`), `hooks.json`, and `agi.config.json`. |
| `adapters/instructions.snippet.md` | The lines to add to a harness's global instructions file. |
| `install.py` | Links the skills and installs the adapters, with scoped backed-up profile upgrades. |
| `bin/router`, `router.cmd`, `router.ps1` | The `router` command: a router session with its own compaction point and notes. |
| `bin/gpt`, `gpt.cmd`, `gpt.ps1` | The `gpt` command: a Codex router with automatic approval review, router instructions and context hooks. |
| `bin/agi`, `agi.cmd`, `agi.ps1` | The `agi` command: an Antigravity (`agy`) router with dynamic model resolution, Carbon Advisor helper, and context hooks. |

Skills use the open `SKILL.md` format (`name` and `description` frontmatter,
Markdown body), so any tool that reads skills can use them as they are.

## Worker tiers

| Role | Tier | Claude Code | Codex | Antigravity (`agy` / Gemini) |
| --- | --- | --- | --- | --- |
| `coder-strong`, `verifier-strong` | strong | opus, high | gpt-6-astra, high | Gemini 4 Neon (high, inherited workhorse) |
| `coder-standard`, `verifier-standard` | standard | sonnet, high | gpt-6-sol, high | Gemini 4 Neon (high, inherited workhorse) |
| `worker-light` | light | haiku | gpt-6-luna, high | `flash` / Gemini 4 Hydrogen (medium) |
| `advisor` | advisor | - | newest Astra, max | newest Gemini 4 Carbon, highest effort (`agi advise`, `gemini-4-carbon-high`) |
| `trial-sonnet` | trial | sonnet, high | - | - |
| `research-fable`, `research-opus`, `research-sonnet` | research | fable / opus / sonnet, high | - | - |
| `research-astra`, `research-sol` | research | - | gpt-6-astra / gpt-6.1-sol, high | - |
| `research-neon`, `research-carbon` | research | - | - | Gemini 4 Neon (high) / Gemini 4 Carbon (`pro`) |
| `advanced-research-fable`, `advanced-research-opus`, `advanced-research-sonnet` | senior research | fable / opus / sonnet, max | - | - |
| `advanced-research-astra`, `advanced-research-sol` | senior research | - | gpt-6-astra / gpt-6.1-sol, high | - |
| `advanced-research-neon`, `advanced-research-carbon` | senior research | - | - | Gemini 4 Neon (xhigh) / Gemini 4 Carbon (highest effort) |

The router picks the tier per dispatch, standard first, and escalates to strong
when a round fails for lack of depth. Full-lane verification is always strong.
Change a model here, not in the skills.

Trial, researcher, and senior researcher agents are outside the package cycle:
`trial-sonnet` takes a benchmark task as a test taker; the regular research
agents (`research-*`) work an open research question with a 400k soft / 450k
hard cap (clamped to 380k / 430k on Gemini 4 Neon's 512K window) and keep a
notes file for a successor. The senior research agents (`advanced-research-*`)
use max effort in Claude Code, high in Codex, and xhigh on Gemini 4 Neon /
highest available effort on Gemini 4 Carbon in Antigravity, with a 500k soft /
550k hard cap on 1M-window models (clamped to 420k / 460k on Neon's 512K
window), for questions a regular research run did not crack; they cost far more
per run. These are policy caps, not extra model capacity. The selected model's
actual context window and automatic compaction may be smaller.

## Install

Windows, macOS or Linux (any distribution), Python 3.9 or newer:

```bash
git clone https://github.com/saeedamiri/agent-skills ~/agent-skills
python ~/agent-skills/install.py        # python3 where python is not Python 3
```

The installer detects the OS and which of Claude Code, Codex and Antigravity (`agy`) are installed,
then for each one links the skills, installs the worker roles, merges the
context-cap hook into its settings (with a backup beside the file), adds the
cycle instructions to its global instructions file, and puts `bin/` on your
PATH so `router`, `gpt` and `agi` work in a new terminal (Windows: user PATH; macOS and Linux:
your bash, zsh or fish profile). Running it again changes nothing.

```bash
python install.py check                  # what is installed where
python install.py claude | codex | agy   # one tool only (`antigravity` aliases `agy`)
python install.py skills-dir <DIR>       # any other tool that reads <DIR>/<name>/SKILL.md
```

Skills are linked (a directory junction on Windows, a symlink elsewhere), so an
edit here reaches every tool at once. Codex runs a hook only after you trust
it: start `gpt` and run `/hooks` once to review and trust the context-cap hooks,
and again after changing their definitions. Trust is saved; `gpt` does not
bypass hook trust. The installer preserves existing profiles and trust settings.

## Codex router: `gpt`

Type `gpt` instead of `codex` in PowerShell, Command Prompt, or a POSIX shell:

```powershell
gpt
gpt "Route the next dispatchable package in this repository."
gpt resume
gpt resume --last
gpt resume <session-id>
```

The command loads `~/.codex/gpt.config.toml` (or `$CODEX_HOME/gpt.config.toml`),
which assigns the router role and tells it to read the cycle-router skill and
the repository's router instructions before dispatching. It starts with
**Workspace (Approve for me)** permissions: sandbox escalation requests go to
automatic review. This does not grant push, merge or deployment authority.

For a new session, `gpt` starts the managed local background server and creates
a persistent thread with the router profile's instructions, permissions and
202k compaction setting. The launcher keeps its configured server session
attached while the terminal is open. Use `gpt resume <thread-id>` to restore the
router profile when reopening a marked thread. The native picker remains
available when you omit the ID. The hook identifies router threads from a local
marker and reminds the router to save its one-page state at 185k, then to re-read it and
reconcile from git after compaction. The terminal attaches to that thread through
the local server, where `/rc` can enable remote control and pair a device. The
new thread is named `Router in <directory>` so it can be resumed before its first
prompt. This launch requires Python 3.11 or newer. `gpt "prompt"` starts the same way.

Managed launches enable native worker mode (`multi_agent_v2`) and
`wake_on_agent_messages` when the local server supports both. This also applies
to existing router profiles. In Default mode without an active goal, an attached
router with both features ends its turn when only handoffs are pending. The
runtime starts a follow-up turn when a worker finishes or the user sends a
message. The router answers status questions from its current state and goes
back to listening when only handoffs are pending. Keep the terminal attached
for automatic wake.

To opt out, set `wake_on_agent_messages = false` under `[features]` or set
`enabled = false` under `[features.multi_agent_v2]` in the router profile.
The router uses a long native event wait in Plan mode, during an active `/goal`,
or without attached automatic wake. Plan mode suppresses automatic handoff wakes,
and an active goal can start another turn as soon as the router yields. On the
tested server, the wait is bounded to one hour. A new thread, a fork, or a resume
after the thread unloads loads the settings and instructions. Rejoining an
already loaded router retains its settings.

`gpt resume` and `gpt fork` connect to the local server, with or without a
session ID. Standalone launches use the router profile. Newly created router threads
retain their marker when resumed from another device. Existing standalone router
threads can be resumed through the server after their current terminal turn ends.

The installer registers the tool hooks and the `SessionStart` compaction hook,
including when upgrading an installation that already has the tool hooks.
It also installs the coder, verifier, light worker, regular research and senior
research roles. The senior roles are `advanced-research-astra` and
`advanced-research-sol`. New router profiles enable child context defaults, so
workers no longer inherit the router's 202k compaction setting. Each worker
uses the selected model's native compaction point. The context-cap hook still
enforces these separate policy limits:

| Worker role | Warning | Hard stop |
| --- | ---: | ---: |
| `coder-*` | 250k | 300k |
| `verifier-*` | 200k | 240k |
| `worker-*` | 100k | 120k |
| `research-*` | 400k | 450k |
| `advanced-research-*` | 500k | 550k |
| Other spawned roles | 200k | 240k |

These are policy backstops, not automatic compaction thresholds. The CLI version
used here does not apply a compaction setting from an individual role file, so
roles sharing a model also share its native compaction point. That point may be
below a policy warning and never increases the model's context window. A role
without an explicit configuration also uses its selected model's default.

Use a CLI version supporting `--remote unix://`, profile
files, the documented hook events and `subagent_default_context_limits`
(verified with 0.172.0). To install just
this adapter and put the commands on your PATH, run `python install.py codex`.
The installer adds the child context default setting to an existing router
profile if the setting is absent. It saves the exact prior bytes beside the
profile and leaves other settings and hook trust intact. An explicit `false`
is left alone and reported. The change applies to newly started router and
worker sessions; running sessions retain the configuration they started with.
Upgrading an existing profile requires Python 3.11+ for TOML validation;
Python 3.9 and 3.10 leave it untouched and report that requirement. Invalid
TOML or a non-table `features` value is also reported and left untouched.
Quoted keys, dotted keys and inline feature tables are supported. Each edit
must parse and change only the missing setting before any file is written.

The [GPT router worker selection reference](cycle-router/gpt-routing.md)
specifies per-assignment model and reasoning choices. The GPT launcher profile
uses its own role files so the separate router command can keep its adapter.

The [Advisor protocol](cycle-router/gpt-advisor.md) lets the GPT router and
its workers consult the newest available Astra model at max effort for a
genuinely hard decision or a stalled plan. Bring the relevant findings and
ask for direction in a fresh context.

## Antigravity router: `agi` (Gemini models)

Type `agi` instead of `agy` in PowerShell, Command Prompt, or a POSIX shell:

```powershell
agi
agi "Route the next dispatchable package in this repository."
agi resume
agi resume <conversation-id>
agi models --refresh
agi advise "Brief: findings, constraints, and the specific decision needed."
agi --agent research-neon               # regular researcher on Gemini 4 Neon (high)
agi --agent research-carbon             # regular researcher on Gemini 4 Carbon (high)
agi --agent advanced-research-neon      # senior researcher on Gemini 4 Neon (xhigh)
agi --agent advanced-research-carbon    # senior researcher on Gemini 4 Carbon (highest effort)
```

`python install.py agy` (or `python install.py antigravity`) installs into
`~/.gemini/config/`:

- links `cycle-router`, `cycle-coder`, and `cycle-verifier` into
  `~/.gemini/config/skills/` (picked up by Antigravity CLI, App, and IDE);
- installs `agi-router`, the coder, verifier, and light worker roles, regular
  researcher roles (`research-neon`, `research-carbon`), senior researcher roles
  (`advanced-research-neon`, `advanced-research-carbon`), and `advisor` into
  `~/.gemini/config/agents/`;
- merges `agent-skills-context-cap` (`PreToolUse` + `PreInvocation`) into
  `~/.gemini/config/hooks.json` with a backup beside it;
- adds the cycle snippet to `~/.gemini/GEMINI.md`;
- installs `~/.gemini/config/agi.config.json` and puts `bin/` on your PATH.

`agi` launches in `--mode auto` by default so workspace edits and safe commands
proceed without interrupting unattended runs (while keeping push, merge, and
deployment authority governed by the router skill). Antigravity delivers
subagent messages reactively at the runtime level, so `agi-router` ends its
turn after dispatching (or after answering an owner side question) without
polling `manage_subagents`, `manage_task`, or `schedule`, and resumes
automatically when a subagent completes. Launching a researcher or senior
researcher with `agi --agent <role>` selects that role's Gemini model
automatically and omits `AGENT_ROLE=router` so it runs as a research session
rather than a router.

### Dynamic model resolution

Because Google releases new frontier models under new names (e.g. Argon ->
Carbon -> Hydrogen -> Neon), `agi` does not hardcode version numbers in skills.
Instead, `bin/agi_launcher.py` queries `agy models` (cached for 24h in
`~/.gemini/antigravity-cli/agi-models-cache.json`; refresh anytime with
`agi models --refresh`) and resolves roles from
`~/.gemini/config/agi.config.json`:

- **Workhorse (router + inherited workers):** newest `neon` at `high` effort
  (`gemini-4-neon-high` today). If Neon is later retired or replaced under a
  new name, `agi` automatically falls back to the top standalone Gemini model
  at `high` effort and prints a note to stderr.
- **Advisor (`agi advise`):** newest `carbon` at its highest available effort
  (`max` > `xhigh` > `high`, resolving to `gemini-4-carbon-high` today), run in
  a fresh headless `agy -p --agent advisor` context.
- **Light tier:** `worker-light` uses Antigravity's `flash` subagent tier (and
  `hydrogen` / `flash` in `agi.config.json`).

Override per session with `agi --model <slug>`, `agi --effort <level>`, or env
vars (`AGI_MODEL`, `AGI_EFFORT`, `AGI_ADVISOR_MODEL`, `AGI_LIGHT_MODEL`).

### Antigravity context windows and policy caps

Gemini 4 Neon runs with up to a **512K-token** context window in Antigravity
sessions, while Gemini 4 Carbon and Hydrogen have **1M (1,048,576)** native
windows. Always-on rules share a 20k-token budget (24 KB per rule file).

`hooks/context_cap.py` reads the latest `PLANNER_RESPONSE` entry
(`input_tokens + cache_read_tokens`) from `transcript.jsonl`, detects the
active model, and enforces these policy caps (clamping research caps safely
below Neon's 512K ceiling):

| Role | Warning | Hard stop |
| --- | ---: | ---: |
| Router (`agi`, main session) | 185k | never blocked (commit state + `/compact`) |
| `coder-*` | 250k | 300k |
| `verifier-*` | 200k | 240k |
| `worker-*` | 100k | 120k |
| `research-*` | 380k (Neon 512K) / 400k (1M) | 430k (Neon) / 450k (1M) |
| `advanced-research-*` | 420k (Neon 512K) / 500k (1M) | 460k (Neon) / 550k (1M) |
| Other subagents | 200k | 240k |

Antigravity CLI does not expose a configurable automatic compaction threshold
flag. When an `agi` router session passes 185k, `PreInvocation` injects a
reminder to commit the one-page state file and run `/compact` (or start a fresh
`agi` session). After a compaction drop in `transcript.jsonl`, the hook injects
the post-compaction reconcile reminder automatically.

See the [Antigravity router worker selection reference](cycle-router/agy-routing.md)
and the [Antigravity Advisor protocol](cycle-router/agy-advisor.md) for full
dispatch rules.

## Router sessions compact on their own (Claude Code)

Type `router` instead of `claude` when you start or resume a router; arguments
pass through (`router --resume <id>`, `router --continue`). Everything else
stays `claude`. For a router session only:

- it compacts at about 202k (a 235k window minus 33k) instead of near the
  model's full window;
- at 185k the hook tells the router to bring its state file up to date and
  commit it;
- right after any compaction the hook tells it to re-read the state file and
  reconcile from git before trusting the summary.

Other sessions, such as research, keep the default window and get no notes.
Subagents of a router session share its window, so they compact at the same
point; their caps remain the backstop elsewhere. A router resumed with plain
`claude` loses all three; for one already running, `/autocompact 235k` restores
the early compaction, without the notes.

## What each harness gets

| | Claude Code | Codex | Antigravity (`agy`) | Any other tool |
| --- | --- | --- | --- | --- |
| Role skills | yes | yes | yes (`~/.gemini/config/skills/`) | yes, if it reads `SKILL.md`; otherwise paste the role's `SKILL.md` into its instructions |
| Model per worker tier | agent types | agent roles | custom agents (`inherit`/`flash`/`pro`) + `agi` / `agi advise` dynamic slugs | a fresh process per worker with the tier's model flag |
| Context cap, soft note | hook | hook | hook (`PreInvocation` systemMessage) | the checkpoint rule in the coder and verifier skills |
| Context cap, hard stop | hook | hook | hook (`PreToolUse` deny, model-aware) | none; bound the work by package size and one round per fresh worker |
| Heavy-command lock | `heavy_slot.py` | `heavy_slot.py` | `heavy_slot.py` | `heavy_slot.py` |

How the hook finds its numbers: in Claude Code it reads the calling subagent's
own transcript; in Codex it reads the thread's session file, whose first line
says whether the thread is a spawned subagent and its role, and whose
`token_count` events give the context size; in Antigravity it reads
`transcript.jsonl`'s latest `PLANNER_RESPONSE` (`input_tokens + cache_read_tokens`)
and identifies subagent roles from the hook metadata or `[role:<name>]` brief
header. If it cannot tell, it does nothing.

Without a hook, a worker cannot see its own context size, so the coder and
verifier skills give it a proxy: commit after every coherent step, and treat
about 40 tool calls in a round as the cap.

## Attribution and citation

If you copy, fork, bundle, or adapt these skills, hooks, or launchers, Apache
License 2.0 requires keeping [LICENSE](LICENSE), copyright notices, and
[NOTICE](NOTICE) intact and marking modified files.

If you reference the **Triad** router -> coder -> verifier cycle in
documentation, blog posts, papers, or projects, use GitHub's **Cite this
repository** button (backed by [CITATION.cff](CITATION.cff)) or credit:

> Uses the **Triad** router-coder-verifier cycle ([agent-skills](https://github.com/saeedamiri/agent-skills)) by Saeed Amiri (Apache-2.0).

## Licence

Apache License 2.0, copyright 2026 Saeed Amiri; see [LICENSE](LICENSE) and [NOTICE](NOTICE). Use, change and share it freely under those terms; keep the licence, copyright and `NOTICE` attributions in copies, and mark modified files.
