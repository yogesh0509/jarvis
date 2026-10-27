"""
Tests for jarvisctl.py's side of the control-socket handshake: reply-then-EOF must
not time the client out (docs/decisions/control-lifecycle.md). Mock server on an
ephemeral port, never the real 47123.
"""

import socket
import threading
import time

import jarvisctl


def _serve_once(handler):
    """One-shot control server on an ephemeral port. Returns (port, thread); caller joins."""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]

    def _run():
        try:
            conn, _ = server.accept()
            handler(conn)
        finally:
            server.close()

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    return port, thread


def _run_client(monkeypatch, capsys, port, *args):
    """Runs the real jarvisctl.main(), returns (exit_code, stdout)."""
    monkeypatch.setattr(jarvisctl, "PORT", port)
    monkeypatch.setattr(jarvisctl.sys, "argv", ["jarvisctl.py", *args])
    code = 0
    try:
        jarvisctl.main()
    except SystemExit as exc:
        code = exc.code or 0
    return code, capsys.readouterr().out


def test_quit_succeeds_when_the_server_closes_before_announcing(monkeypatch, capsys):
    # main.py's shape: reply, close the connection, only then say goodbye.
    announced = threading.Event()

    def handler(conn):
        with conn:
            conn.recv(64)
            conn.sendall(b"powering down, sir")
        # ...connection closed. The slow goodbye happens out here now.
        time.sleep(0.4)
        announced.set()

    port, thread = _serve_once(handler)
    started = time.monotonic()
    code, out = _run_client(monkeypatch, capsys, port, "quit")
    elapsed = time.monotonic() - started

    assert code == 0
    assert "powering down, sir" in out
    assert "Can't reach jarvis" not in out
    # Didn't wait on the announcement, let alone time out behind it.
    assert elapsed < 0.4, f"client waited {elapsed:.2f}s for a reply it already had"
    assert announced.wait(5)
    thread.join(timeout=5)


def test_holding_the_connection_open_past_the_timeout_is_what_used_to_fail(monkeypatch, capsys):
    # The old shape: reply sent, EOF withheld past the client's deadline, reply discarded.
    monkeypatch.setattr(jarvisctl, "SOCKET_TIMEOUT_SECONDS", 0.5)

    def handler(conn):
        with conn:
            conn.recv(64)
            conn.sendall(b"powering down, sir")
            time.sleep(1.5)  # the goodbye, still inside `with conn:`

    port, thread = _serve_once(handler)
    code, out = _run_client(monkeypatch, capsys, port, "quit")

    assert code == 1
    assert "Can't reach jarvis" in out
    assert "powering down, sir" not in out
    thread.join(timeout=10)


def test_a_multi_line_stats_reply_is_read_whole(monkeypatch, capsys):
    # The reason the client loops to EOF rather than doing one recv() --
    # `stats` is comfortably larger than a single guaranteed read.
    body = "\n".join(f"line {i}" for i in range(500))

    def handler(conn):
        with conn:
            conn.recv(64)
            conn.sendall(body.encode())

    port, thread = _serve_once(handler)
    code, out = _run_client(monkeypatch, capsys, port, "stats")

    assert code == 0
    assert "line 0" in out and "line 499" in out
    thread.join(timeout=5)


def test_nothing_listening_reports_honestly(monkeypatch, capsys):
    # Bind and close, so the port is almost certainly free and refusing.
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()

    code, out = _run_client(monkeypatch, capsys, port, "status")

    assert code == 1
    assert "Can't reach jarvis" in out


def test_an_unknown_command_never_reaches_the_socket(monkeypatch, capsys):
    # Validated client-side, so a typo can't be half-interpreted by the
    # server's own `startswith("debug")` handling.
    code, out = _run_client(monkeypatch, capsys, 1, "detonate")
    assert code == 1
    assert "Usage:" in out


def test_quit_silent_reaches_the_server_as_one_command(monkeypatch, capsys):
    # The sleep task skips the goodbye so teardown finishes before Windows suspends audio.
    received = []

    def handler(conn):
        with conn:
            received.append(conn.recv(64))
            conn.sendall(b"powering down, sir")

    port, thread = _serve_once(handler)
    code, out = _run_client(monkeypatch, capsys, port, "quit", "silent")

    assert code == 0
    assert received == [b"quit silent"]
    assert "powering down, sir" in out
    thread.join(timeout=5)


def test_a_bare_quit_still_gets_the_goodbye(monkeypatch, capsys):
    # Opt-in, not the default -- anyone quitting by hand wants the
    # spin-down and the sign-off.
    received = []

    def handler(conn):
        with conn:
            received.append(conn.recv(64))
            conn.sendall(b"powering down, sir")

    port, thread = _serve_once(handler)
    code, _out = _run_client(monkeypatch, capsys, port, "quit")

    assert code == 0
    assert received == [b"quit"]
    thread.join(timeout=5)


def test_an_unknown_quit_argument_never_reaches_the_socket(monkeypatch, capsys):
    # Validated client-side: the server matches "quit silent" exactly.
    code, out = _run_client(monkeypatch, capsys, 1, "quit", "quietly")
    assert code == 1
    assert "Usage:" in out
