FROM ubuntu:24.04

RUN apt-get update \
  && apt-get install --no-install-recommends -y squid \
  && rm -rf /var/lib/apt/lists/*

COPY squid.conf /etc/squid/squid.conf
USER proxy
CMD ["squid", "-N", "-f", "/etc/squid/squid.conf"]
