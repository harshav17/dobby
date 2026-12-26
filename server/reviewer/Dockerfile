# Claude Code, for reviews. It only reads: no project code runs in here, so it needs no toolchains.
FROM node:24-bookworm-slim
RUN npm install -g @anthropic-ai/claude-code@2.1.358 && claude --version
ENV HOME=/tmp DISABLE_AUTOUPDATER=1 CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
WORKDIR /review
ENTRYPOINT ["claude"]
