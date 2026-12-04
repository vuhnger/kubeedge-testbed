package main

import (
	"fmt"
	"log"
	"net/http"
	"os"
)

var version = "dev"

func newHandler(node string) http.Handler {
	body := fmt.Sprintf(`{"version": %q, "node": %q}`, version, node)
	mux := http.NewServeMux()
	mux.HandleFunc("GET /{$}", func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		fmt.Fprint(w, body)
	})
	mux.HandleFunc("GET /healthz", func(http.ResponseWriter, *http.Request) {})
	return mux
}

func main() {
	log.Fatal(http.ListenAndServe(":8080", newHandler(os.Getenv("NODE_NAME"))))
}
