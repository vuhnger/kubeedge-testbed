FROM docker.io/library/debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0
COPY operator duckdb /usr/local/bin/
COPY load.sql /load.sql
COPY web-*.yaml /manifests/
USER 65532:65532
ENTRYPOINT ["/usr/local/bin/operator"]
