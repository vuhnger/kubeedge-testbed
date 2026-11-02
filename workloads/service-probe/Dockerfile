ARG GO_VERSION
FROM golang:${GO_VERSION}-alpine AS build

WORKDIR /src

COPY . .
RUN CGO_ENABLED=0 GOOS=linux go build -trimpath -ldflags="-s -w" -o /out/service-probe .

FROM gcr.io/distroless/static-debian12:nonroot

COPY --from=build /out/service-probe /usr/local/bin/service-probe

USER 65532:65532
ENTRYPOINT ["/usr/local/bin/service-probe"]
