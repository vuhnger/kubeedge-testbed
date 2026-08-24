FROM debian:12-slim AS build

ARG MGEN_REF=V5.1.1

RUN apt-get update \
    && apt-get install --yes --no-install-recommends \
        build-essential ca-certificates git libpcap-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /src
RUN git clone --depth 1 --branch "${MGEN_REF}" --recurse-submodules \
        https://github.com/USNavalResearchLaboratory/mgen.git .
RUN make -C makefiles -f Makefile.linux mgen

FROM debian:12-slim

RUN apt-get update \
    && apt-get install --yes --no-install-recommends ca-certificates iproute2 libpcap0.8 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=build /src/makefiles/mgen /usr/local/bin/mgen
COPY wait-for-experiment /usr/local/bin/wait-for-experiment

RUN useradd --system --uid 65532 --create-home mgen \
    && mkdir -p /var/log/mgen \
    && chown mgen:mgen /var/log/mgen

USER 65532:65532
ENTRYPOINT ["/usr/local/bin/mgen"]
