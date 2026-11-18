"""Display and queue keyboard/mouse commands for a local TCP test client."""

import argparse
import asyncio
import ipaddress
import json
import logging
import signal
import sys
from collections import deque
from contextlib import suppress
from dataclasses import dataclass
from functools import partial
from pathlib import Path


LOG = logging.getLogger("rs422-mock")
DEFAULT_CONFIG = Path(__file__).with_name("config.json")


@dataclass(frozen=True)
class Config:
    """Validated settings shared by the relay and its command-line clients."""

    host: str
    input_port: int
    output_port: int
    max_command_bytes: int
    queue_capacity: int
    write_timeout_seconds: float
    shutdown_timeout_seconds: float

    def __post_init__(self):
        if not isinstance(self.host, str) or not ipaddress.ip_address(self.host).is_loopback:
            raise ValueError("host must be a numeric loopback address (127.0.0.1 or ::1)")
        for name in ("input_port", "output_port"):
            port = getattr(self, name)
            if type(port) is not int or not 1 <= port <= 65535:
                raise ValueError(f"{name} must be an integer from 1 to 65535")
        if self.input_port == self.output_port:
            raise ValueError("input_port and output_port must differ")
        if type(self.max_command_bytes) is not int or not 2 <= self.max_command_bytes <= 1048576:
            raise ValueError("max_command_bytes must be an integer from 2 to 1048576")
        if type(self.queue_capacity) is not int or self.queue_capacity < 1:
            raise ValueError("queue_capacity must be a positive integer")
        for name in ("write_timeout_seconds", "shutdown_timeout_seconds"):
            seconds = getattr(self, name)
            if type(seconds) not in (int, float) or not 0 < seconds <= 300:
                raise ValueError(f"{name} must be greater than 0 and at most 300")

    @classmethod
    def load(cls, path):
        """Load a JSON settings object, accepting an optional UTF-8 BOM."""
        with path.open(encoding="utf-8-sig") as config_file:
            settings = json.load(config_file)
        if not isinstance(settings, dict):
            raise ValueError("expected a JSON object")
        return cls(**settings)


class Relay:
    """Serve one producer and one polling consumer on the same event loop."""

    def __init__(self, config):
        self.config = config
        self.sender = None
        self.receiver = None
        self.receiver_task = None
        self.reply_in_progress = False
        self.connections = set()
        self.pending = deque()
        self.stopping = False

    def reject(self, writer, reason):
        """Log a sender error and attempt to return it before closing."""
        LOG.warning("Sender rejected: %s", reason)
        writer.write(f"ERR {reason}\n".encode("ascii"))

    async def handle_sender(self, reader, writer):
        """Validate and enqueue commands without requiring a receiver."""
        if self.sender is not None:
            self.reject(writer, "sender already connected")
            return

        self.sender = writer
        LOG.info("Sender connected")
        try:
            while not self.stopping:
                try:
                    frame = await reader.readuntil(b"\n")
                except asyncio.IncompleteReadError as error:
                    if error.partial and not self.stopping:
                        self.reject(writer, "incomplete command: missing newline")
                    return
                except asyncio.LimitOverrunError:
                    if not self.stopping:
                        self.reject(writer, "command exceeds max_command_bytes")
                    return

                if self.stopping:
                    return
                if len(frame) > self.config.max_command_bytes:
                    self.reject(writer, "command exceeds max_command_bytes")
                    return

                # Decode for validation and display only; keep the wire bytes for the receiver.
                payload = frame[:-2] if frame.endswith(b"\r\n") else frame[:-1]
                try:
                    command = payload.decode("utf-8")
                except UnicodeDecodeError:
                    self.reject(writer, "command is not valid UTF-8")
                    return
                if not command:
                    self.reject(writer, "empty command")
                    return

                if len(self.pending) >= self.config.queue_capacity:
                    self.reject(writer, "queue full; command not queued")
                    return
                self.pending.append(frame)
                LOG.info("Received %s (queued: %d)", ascii(command), len(self.pending))
        finally:
            self.sender = None
            LOG.info("Sender disconnected")

    async def handle_receiver(self, reader, writer):
        """Return at most one command for each NEXT request."""
        if self.receiver is not None:
            LOG.warning("Receiver rejected: receiver already connected")
            writer.write(b"ERR receiver already connected\n")
            return

        self.receiver = writer
        self.receiver_task = asyncio.current_task()
        LOG.info("Receiver connected")
        try:
            while not self.stopping:
                try:
                    request = await reader.readuntil(b"\n")
                except asyncio.IncompleteReadError as error:
                    if not error.partial:
                        return
                    request = b""
                except asyncio.LimitOverrunError:
                    request = b""

                if self.stopping:
                    return
                valid = request in (b"NEXT\n", b"NEXT\r\n")
                # Peek before writing so a detected write failure leaves the command queued.
                frame = self.pending[0] if valid and self.pending else None
                self.reply_in_progress = True
                try:
                    if not valid:
                        writer.write(b"ERR expected NEXT\n")
                    elif frame is None:
                        writer.write(b"EMPTY\n")
                    else:
                        writer.writelines((b"DATA\n", frame))
                    async with asyncio.timeout(self.config.write_timeout_seconds):
                        await writer.drain()
                except OSError as error:
                    writer.transport.abort()
                    if frame is not None:
                        LOG.warning("Receiver write failed; queued command retained for retry: %s",
                                    repr(error))
                    else:
                        LOG.warning("Receiver write failed: %r", error)
                    return
                finally:
                    self.reply_in_progress = False

                if frame is not None:
                    self.pending.popleft()
                    LOG.info("Served command (queued: %d)", len(self.pending))
                if not valid:
                    return
        finally:
            self.receiver = None
            self.receiver_task = None
            LOG.info("Receiver disconnected")

    async def accept(self, reader, writer, *, role):
        """Dispatch a connection and keep its writer tracked until closed."""
        self.connections.add(writer)
        try:
            if not self.stopping:
                if role == "sender":
                    await self.handle_sender(reader, writer)
                else:
                    await self.handle_receiver(reader, writer)
        except OSError as error:
            LOG.warning("%s connection closed: %s", role.capitalize(), error)
        finally:
            writer.close()
            try:
                with suppress(OSError):
                    await writer.wait_closed()
            finally:
                self.connections.discard(writer)

    async def run(self, stop):
        """Bind both ports, run until signaled, and close within the shutdown budget."""
        servers = []
        try:
            for role, port in (("receiver", self.config.output_port), ("sender", self.config.input_port)):
                try:
                    # readuntil's limit excludes LF; NEXT plus an optional CR needs five bytes.
                    server = await asyncio.start_server(
                        partial(self.accept, role=role), self.config.host, port,
                        limit=5 if role == "receiver" else self.config.max_command_bytes - 1,
                        start_serving=False,
                    )
                except OSError as error:
                    raise OSError(f"cannot bind {role} on {self.config.host} port {port}: {error}") from error
                servers.append(server)
            # Do not accept traffic until both ports have bound successfully.
            for server in servers:
                await server.start_serving()
            LOG.info("Listening on %s: input port %d, output port %d (NEXT requests)",
                     self.config.host, self.config.input_port, self.config.output_port)
            await stop.wait()
            LOG.info("Stopping; finishing any in-flight write")
        finally:
            self.stopping = True
            for server in servers:
                server.close()
            try:
                async with asyncio.timeout(self.config.shutdown_timeout_seconds):
                    if self.sender is not None:
                        self.sender.close()
                    # Let an active reply finish. An idle receiver is closed instead of awaited.
                    if self.reply_in_progress:
                        await asyncio.shield(self.receiver_task)
                    connections = tuple(self.connections)
                    for writer in connections:
                        writer.close()
                    await asyncio.gather(*(writer.wait_closed() for writer in connections),
                                         return_exceptions=True)
                    await asyncio.gather(*(server.wait_closed() for server in servers))
            except TimeoutError:
                LOG.warning("Shutdown deadline reached; closing remaining connections")
                if self.receiver_task is not None:
                    self.receiver_task.cancel()
                for writer in self.connections:
                    writer.transport.abort()
        if self.pending:
            LOG.warning("Discarding %d unrequested command(s) on shutdown", len(self.pending))
        LOG.info("Stopped")


async def serve(config):
    """Translate termination signals into a graceful relay stop."""
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()

    def request_stop(_signum, _frame):
        loop.call_soon_threadsafe(stop.set)

    # Use signal.signal because Windows event loops do not support add_signal_handler.
    handlers = {signum: signal.signal(signum, request_stop) for signum in (signal.SIGINT, signal.SIGTERM)}
    try:
        await Relay(config).run(stop)
    finally:
        for signum, handler in handlers.items():
            signal.signal(signum, handler)


def main():
    """Parse the server CLI, validate its config, and return a process exit code."""
    parser = argparse.ArgumentParser(description="Local TCP mock for keyboard and mouse events.")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="path to JSON configuration")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                        format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    try:
        config = Config.load(args.config)
    except (OSError, ValueError, TypeError) as error:
        parser.error(f"{args.config}: {error}")
    try:
        asyncio.run(serve(config))
    except OSError as error:
        LOG.error("Server failed: %s", error)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
