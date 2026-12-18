FROM --platform=$BUILDPLATFORM docker.io/library/golang:1.19 AS build
ARG TARGETARCH
WORKDIR /src
ADD https://github.com/kubeedge/edgemesh.git#v1.17.0 .
COPY dial.patch /
RUN git apply /dial.patch && CGO_ENABLED=0 GOOS=linux GOARCH=$TARGETARCH go build -mod=vendor -trimpath -o /edgemesh-agent ./cmd/edgemesh-agent

FROM docker.io/kubeedge/edgemesh-agent:v1.17.0@sha256:3455f196b64baddcff559780cf5feed1070026a38a5f45e6b8d92ff54212a5db
COPY --from=build /edgemesh-agent /usr/local/bin/edgemesh-agent
