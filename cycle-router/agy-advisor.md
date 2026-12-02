# Advisor for the Antigravity (`agi`) cycle router

Consult the Advisor when a genuinely hard decision or stalled plan would
benefit from a second opinion. The caller usually does the cheaper
investigation first and shares the findings that matter.

Ask for direction. The Advisor can spot a missed point, suggest what to try
next, confirm the current approach, or say that further work is unlikely to
help. It can inspect files or ask for more evidence when useful. The caller
keeps ownership of the solution.

The owner authorizes these consultations on the newest available **Carbon**
model at its highest available effort (`gemini-4-carbon-high` today, resolved
dynamically from `agy models` and `~/.gemini/config/agi.config.json`).

## How to invoke in a fresh context

1. **Preferred (pins exact Carbon model in a fresh headless session):**
   Run `agi advise` with the concise brief (either as an argument or on stdin):

   ```bash
   agi advise "Brief: findings, constraints, and the specific decision needed."
   ```

   `agi advise` resolves the newest available Carbon model at highest effort
   and runs `agy -p --agent advisor --model <carbon-slug> --output-format text`.
   If running inside a terminal sandbox that blocks `~/.gemini/antigravity-cli`,
   request sandbox bypass for the `agi advise` command or use the fallback
   below.

2. **Fallback (native subagent, works in CLI, App, and IDE without spawning `agy`):**
   Invoke `invoke_subagent` with `TypeName="advisor"`, `Model="pro"`, and a
   self-contained brief starting with `[role:advisor]`.

Follow the cycle's usual waiting and handoff rules. Keep the brief focused on
findings and the decision question; do not dump full logs.
