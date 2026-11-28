# Advisor for GPT cycle-router work

The owner authorizes the router and each worker to consult an Advisor automatically
for a very complex decision. Use this permission only for the advisor role.

1. Consult after gathering initial evidence when a hard-to-reverse decision
   depends on uncertain assumptions, credible evidence conflicts, or a serious
   blocker survives a reasonable attempt. Choose the smallest question whose
   answer could change what you do next.
2. Resolve the newest stable Astra model the current spawn tool offers that
   supports max effort. Compare version components numerically. Select the
   newest available version for each consultation. GPT-6.2 Astra is the current
   example. Leave the consultation unavailable if Astra at max cannot be selected.
3. Spawn the advisor role with that explicit Astra model and reasoning_effort
   max. Use fresh context (fork_context false or fork_turns none, as supported).
   Give it the exact decision, constraints, relevant evidence and what you tried.
   Send a short brief with only the information needed to decide.
4. Wait for the Advisor's completion event when its answer gates the next step.
   Close the completed Advisor thread when the backend offers that operation.
   Continue in the same worker or router turn using your judgment. The existing
   verification and approval rules govern the work.
5. Consult once for the decision. Consult again when new evidence changes it.
   Include this authorization and the Advisor reference in every delegated work
   brief, including built-in and repository-specific roles.

Keep the existing package concurrency and work ownership. Extra thread slots
are for consultations.
