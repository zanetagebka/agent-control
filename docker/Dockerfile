FROM node:22.23.3-bookworm-slim

RUN apt-get update \
  && apt-get install --no-install-recommends -y ca-certificates git python3 \
  && rm -rf /var/lib/apt/lists/*

WORKDIR /workspace

CMD ["/bin/sh"]
