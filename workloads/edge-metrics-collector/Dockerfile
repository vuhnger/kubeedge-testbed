FROM golang:1.26-alpine AS build

WORKDIR /src
COPY go.mod ./
RUN go mod download

COPY . .
RUN CGO_ENABLED=0 GOOS=linux go build -trimpath -ldflags="-s -w" -o /out/edge-metrics-collector .

FROM gcr.io/distroless/static-debian12:nonroot

COPY --from=build /out/edge-metrics-collector /usr/local/bin/edge-metrics-collector

USER 65532:65532
ENTRYPOINT ["/usr/local/bin/edge-metrics-collector"]
