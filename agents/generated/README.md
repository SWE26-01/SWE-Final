# Agents made in Studio

Studio (`services/studio`) writes one folder here for each draft the user approves. A room agent
gets `<agent id>/openclaw.json5` and `<agent id>/AGENTS.md`, in the same shape as LG Home Agent's
profile in `../internal/root`; an assistant or routine agent gets `<agent id>/agent.json` and
`<agent id>/AGENTS.md`. The folders are local to this home and not committed (`.gitignore`).

They start when the user connects them in the Agent Hub, which hands their token (`AGENT_TOKEN_<ID>`)
to the agents container. The plugin then finds the other agents and checks tokens through the Hub;
see `services/README.md`, "Agent Hub · Studio".
