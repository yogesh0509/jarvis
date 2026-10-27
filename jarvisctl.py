"""Command-line client for the running jarvis instance's local control server (127.0.0.1:47123).

Usage (from D:\\jarvis):
    .venv\\Scripts\\python.exe jarvisctl.py status | stats | pause | resume | quit
    .venv\\Scripts\\python.exe jarvisctl.py debug [on|off]
    .venv\\Scripts\\python.exe jarvisctl.py aec [on|off]
    .venv\\Scripts\\python.exe jarvisctl.py quit silent
Decisions: docs/decisions/control-lifecycle.md
"""

import socket
import sys

HOST = "127.0.0.1"
PORT = 47123
SOCKET_TIMEOUT_SECONDS = 3
COMMANDS = {"status", "stats", "debug", "aec", "pause", "resume", "quit"}
# "debug"/"aec" alone toggle; "on"/"off" set explicitly ("aec off" gates the wake word whenever
# system audio plays). "quit silent" skips the goodbye and earcon for the sleep-triggered task
# (see main.py's _announce_and_shutdown); opt-in, since a manual quit wants the goodbye.
ARGUMENTS = {"debug": {"on", "off"}, "aec": {"on", "off"}, "quit": {"silent"}}


def main():
    args = sys.argv[1:]
    valid = (
        1 <= len(args) <= 2
        and args[0] in COMMANDS
        and (len(args) == 1 or args[1] in ARGUMENTS.get(args[0], set()))
    )
    if not valid:
        print(f"Usage: jarvisctl.py {{{'|'.join(sorted(COMMANDS))}}}")
        print("       jarvisctl.py debug [on|off]")
        print("       jarvisctl.py aec [on|off]")
        print("       jarvisctl.py quit [silent]")
        sys.exit(1)

    command = " ".join(args)
    try:
        with socket.create_connection((HOST, PORT), timeout=SOCKET_TIMEOUT_SECONDS) as sock:
            sock.sendall(command.encode())
            # Read to EOF, not one recv(): "stats" can exceed one read; the server closes after sending.
            chunks = []
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                chunks.append(chunk)
            reply = b"".join(chunks).decode("utf-8", "ignore")
            print(reply)
    except (ConnectionRefusedError, OSError):
        print("Can't reach jarvis -- is it running?")
        sys.exit(1)


if __name__ == "__main__":
    main()
