"""Shared protocol and CLI helpers for the three KMS client scripts."""

import argparse
import json
import socket
from pathlib import Path

from mock_server import DEFAULT_CONFIG, Config


def client_parser(description):
    """Give every client the same configuration option and default path."""
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="path to JSON configuration")
    return parser


def send_command(config, device, command):
    """Submit one JSON command and raise an error if the relay rejects it."""
    frame = json.dumps({"device": device, "command": command}, ensure_ascii=False).encode("utf-8") + b"\n"
    if len(frame) > config.max_command_bytes:
        raise ValueError(f"command exceeds max_command_bytes ({config.max_command_bytes})")
    with socket.create_connection((config.host, config.input_port), config.write_timeout_seconds) as connection:
        connection.sendall(frame)
        # End input while leaving the read side open for a best-effort ERR response.
        connection.shutdown(socket.SHUT_WR)
        with connection.makefile("rb") as reply:
            status = reply.readline(256)
            if status:
                raise ValueError(status.decode("utf-8", errors="replace").rstrip())


def next_command(config):
    """Fetch the next command as bytes, or return None when the queue is empty."""
    with socket.create_connection((config.host, config.output_port), config.write_timeout_seconds) as connection:
        connection.sendall(b"NEXT\n")
        with connection.makefile("rb") as reply:
            status = reply.readline(256)
            if status == b"EMPTY\n":
                return None
            if status.startswith(b"ERR "):
                raise ValueError(status.decode("utf-8", errors="replace").rstrip())
            if status != b"DATA\n":
                raise ValueError("expected DATA or EMPTY from the output port")
            # DATA has exactly one payload line; bound the read using the shared config.
            frame = reply.readline(config.max_command_bytes + 1)
            if len(frame) > config.max_command_bytes or not frame.endswith(b"\n"):
                raise ValueError("incomplete or oversized command from the output port")
            return frame


def command_matches(frame, expected):
    """Compare argument lists exactly, accepting either KMS device type."""
    if frame is None:
        return False
    try:
        event = json.loads(frame.decode("utf-8"))
    except (ValueError, RecursionError):
        return False
    return (
        isinstance(event, dict)
        and event.get("device") in ("keyboard", "mouse")
        and event.get("command") == expected
    )


def send_main(device):
    """Run the keyboard or mouse sender CLI for the selected device."""
    parser = client_parser(f"Queue a {device} command on the KMS mock server.")
    parser.add_argument("command", nargs="+", help="command arguments to send")
    args = parser.parse_args()
    try:
        send_command(Config.load(args.config), device, args.command)
    except (OSError, TypeError, ValueError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")
    return 0


def compare_main():
    """Consume one command and print the result of the requested comparison."""
    parser = client_parser("Compare the next queued KMS command to the expected arguments.")
    parser.add_argument("field", choices=("command",))
    parser.add_argument("operator", choices=("eq",))
    parser.add_argument("expected", nargs="+", help="expected command arguments, in order")
    args = parser.parse_args()
    try:
        frame = next_command(Config.load(args.config))
    except (OSError, TypeError, ValueError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")
    matches = command_matches(frame, args.expected)
    print("true" if matches else "false")
    return 0 if matches else 1
