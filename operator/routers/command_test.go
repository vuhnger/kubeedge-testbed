package routers_test

import (
	"os"
	"os/exec"
	"testing"
)

func TestRouterRejectsCommandsOutsideRecording(t *testing.T) {
	for _, command := range []string{"warm web invalid", "evict all", "absent foo bar", "warm other 123", "id", "inventory; id", "copy ../../etc/passwd 0 1", "copy edgecore -1 2", "boot extra", "start collector/../foo", "inventory\nboot", "start", "stop fake", "remove edgecore", "describe edgecore 5x", "clocklog", "clocklog 12x", "clocklog 1 2", "clocklog -1", "clocklog 012"} {
		cmd := exec.Command("sh", "../../ansible/files/testbed-record")
		cmd.Env = append(os.Environ(), "SSH_ORIGINAL_COMMAND="+command)
		if err := cmd.Run(); err == nil || cmd.ProcessState.ExitCode() != 2 {
			t.Errorf("unexpected result for %q: %v", command, err)
		}
	}
}
