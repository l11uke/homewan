# Flow records for traffic by device (SPEC 8.8). nfpcapd reads the capture
# port and writes one record per connection every 5 minutes; it decodes PPPoE.
FROM debian:trixie-slim
RUN apt-get update \
    && apt-get install -y --no-install-recommends nfdump \
    && rm -rf /var/lib/apt/lists/*
ENTRYPOINT ["nfpcapd"]
