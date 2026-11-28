# Worker selection for the GPT router

Use this reference for sessions started with the GPT launcher. The cycle router
skill and its repository extension determine each worker's responsibility, lane,
verification duties, and handoff. Resolve the model and reasoning effort for
each assignment separately.

- The default for every unqualified assignment is GPT-6.2 Sol at high effort.
  This covers strong coders, full-lane verifiers, researchers, and mechanical
  helpers. An explicit effort without a model applies to Sol.
- For a very complex decision, follow the [Advisor protocol](gpt-advisor.md).
  The owner authorizes automatic Astra consultations at max for this role.
  Include the protocol in each worker's brief.
- An explicit request for Astra authorizes GPT-6.2 Astra for the named parts or
  stated count only. Use the effort specified for each assignment and high
  when effort is omitted. Carry the model choice through a retry only when
  the user granted Astra for that retry. Choose Sol for automatic escalation
  to a strong role.
- Use the latest Sol or Astra model shown in the spawn tool when the user asks
  for that family without specifying a version. Use a specifically requested
  version when available. If the requested model or effort is unavailable,
  report the unavailable setting before dispatching that assignment.
- Select the skill role independently of the model. Use the coder and verifier
  tier that matches the work. Use research-sol or research-astra for research,
  and advanced-research-sol or advanced-research-astra for senior research.
  Keep the independent verifier role for full-lane verification.
- Start each new assignment with its own brief and role. Use fresh context
  when supplying an agent type. Set an explicit model in the spawn arguments
  for a requested model choice and set reasoning_effort for a requested
  effort. The profile supplies both defaults for an unqualified part.
- Honor different models and efforts within one batch. For a five-part request
  that assigns Astra max to parts 1 and 2 and Sol to parts 3 and 4, dispatch
  parts 1 and 2 on Astra max and parts 3 through 5 on Sol high.
- Keep model and effort choices in the current instructions or untracked
  settings for this task. Use event-based waiting and collect final reports
  as the cycle router skill describes.
