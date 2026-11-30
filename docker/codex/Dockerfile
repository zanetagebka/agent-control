FROM node:22.23.3-bookworm-slim

ARG CODEX_VERSION=0.171.0

RUN apt-get update \
  && apt-get install --no-install-recommends -y ca-certificates git \
  && npm install --global "@openai/codex@${CODEX_VERSION}" \
  && useradd --create-home --uid 10001 --shell /usr/sbin/nologin sandbox \
  && rm -rf /var/lib/apt/lists/* /root/.npm

ENV HOME=/home/sandbox
WORKDIR /workspace
USER sandbox
CMD ["codex"]
