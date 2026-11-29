# The home's agents in one container (scripts/run_agents.sh). Built from the repo root (docker-compose.yml).
#   AGENT_RUNTIME=runner (default): one Node process (agents/runner) runs the LG Home Agent (root) and the
#     agents made in Studio, and the control API the Agent Hub calls on :18700. RUNNER_MODE=cloud makes the
#     same image run only Studio's light agents (AWS).
#   AGENT_RUNTIME=openclaw: one OpenClaw gateway per agent profile (about 1 GB each) and scripts/launcher.mjs.
FROM node:24-slim
ARG AGENT_RUNTIME=runner
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates $([ "$AGENT_RUNTIME" = openclaw ] && echo rsync) \
    && rm -rf /var/lib/apt/lists/*
RUN npm install -g pnpm@10 \
    && if [ "$AGENT_RUNTIME" = openclaw ]; then npm install -g openclaw@2026.10.4; fi \
    && npm cache clean --force
WORKDIR /repo
# OpenClaw is only an optional peer of the plugin (.npmrc: auto-install-peers=false), so it is not installed here.
COPY agents/home-a2a-plugin/package.json agents/home-a2a-plugin/pnpm-lock.yaml agents/home-a2a-plugin/.npmrc agents/home-a2a-plugin/
RUN cd agents/home-a2a-plugin && pnpm install --frozen-lockfile --prod
COPY agents/runner/package.json agents/runner/pnpm-lock.yaml agents/runner/
RUN cd agents/runner && pnpm install --frozen-lockfile --prod
COPY agents agents
COPY scripts/oc.sh scripts/run_agents.sh scripts/launcher.mjs scripts/
ENV AGENT_HOME=/state OPENCLAW_BIND=lan LAUNCHER_HOST=0.0.0.0 AGENT_RUNTIME=${AGENT_RUNTIME}
CMD ["scripts/run_agents.sh"]
