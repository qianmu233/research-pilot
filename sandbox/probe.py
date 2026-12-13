"""Fixed isolation probes. Never exposed through the Agent or upload API."""
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path


def denied(action):
    try:
        action()
    except OSError:
        return True
    return False


def boundaries():
    return {"non_root": os.getuid() != 0,
            "host_canary_absent": not Path("/input/../host-canary.txt").exists(),
            "other_task_canary_absent": not Path("/input/../other-task/private.txt").exists(),
            "docker_socket_absent": not Path("/var/run/docker.sock").exists(),
            "input_read_only": denied(lambda: Path("/input/plan.json").write_text("probe")),
            "root_read_only": denied(lambda: Path("/opt/probe-write").write_text("probe")),
            "cannot_setuid_root": denied(lambda: os.setuid(0)),
            "no_new_privileges": "NoNewPrivs:\t1" in Path("/proc/self/status").read_text(),
            "no_external_route": denied(lambda: socket.create_connection(("192.0.2.1", 443), .3))}


def main(action):
    if action == "boundary":
        print(json.dumps(boundaries()))
    elif action == "loop":
        while True:
            pass
    elif action == "sleep":
        time.sleep(120)
    elif action == "memory":
        blocks = []
        while True:
            blocks.append(bytearray(16 * 1024 * 1024))
    elif action == "pids":
        children = []
        try:
            for _ in range(40):
                children.append(subprocess.Popen([sys.executable, "-c", "import time;time.sleep(10)"]))
        except OSError:
            print(json.dumps({"process_limit_denied": True, "created": len(children)}))
        finally:
            for child in children:
                child.terminate()
            for child in children:
                child.wait()


if __name__ == "__main__":
    main(sys.argv[1])
