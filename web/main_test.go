package main

import (
	"net/http"
	"net/http/httptest"
	"testing"
)

func TestHandler(t *testing.T) {
	version = "v1"
	handler := newHandler("edge-1")

	cases := []struct {
		path        string
		status      int
		contentType string
		body        string
	}{
		{"/", http.StatusOK, "application/json", `{"version": "v1", "node": "edge-1"}`},
		{"/healthz", http.StatusOK, "", ""},
		{"/other", http.StatusNotFound, "text/plain; charset=utf-8", "404 page not found\n"},
	}
	for _, c := range cases {
		recorder := httptest.NewRecorder()
		handler.ServeHTTP(recorder, httptest.NewRequest(http.MethodGet, c.path, nil))
		if recorder.Code != c.status {
			t.Errorf("GET %s: status %d, want %d", c.path, recorder.Code, c.status)
		}
		if got := recorder.Header().Get("Content-Type"); got != c.contentType {
			t.Errorf("GET %s: content type %q, want %q", c.path, got, c.contentType)
		}
		if got := recorder.Body.String(); got != c.body {
			t.Errorf("GET %s: body %q, want %q", c.path, got, c.body)
		}
	}
}
