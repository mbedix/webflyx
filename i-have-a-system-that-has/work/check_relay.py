"""Optional integration checks for TCP framing, queue behavior, and relay shutdown."""

import asyncio
import logging
import signal
import socket
import sys
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "outputs"))
from mock_server import Config, Relay, serve


def spare_ports():
    with ExitStack() as stack:
        sockets = [stack.enter_context(socket.socket()) for index in range(2)]
        for sock in sockets:
            sock.bind(("127.0.0.1", 0))
        return [sock.getsockname()[1] for sock in sockets]


async def connect(port):
    for attempt in range(50):
        try:
            return await asyncio.open_connection("127.0.0.1", port)
        except ConnectionRefusedError:
            await asyncio.sleep(0.02)
    raise AssertionError(f"Listener did not start on {port}")


async def close(writer):
    writer.close()
    await writer.wait_closed()


async def submit(port, *chunks):
    """Write chunks and read the relay's final response after ending input."""
    reader, writer = await connect(port)
    try:
        for chunk in chunks:
            writer.write(chunk)
            await writer.drain()
            await asyncio.sleep(0.01)
        if not reader.at_eof():
            writer.write_eof()
        return await reader.read()
    finally:
        await close(writer)


async def check():
    input_port, output_port = spare_ports()
    config = Config("127.0.0.1", input_port, output_port, 64, 2, 1, 1)
    server_task = asyncio.create_task(serve(config))
    first = ' KEY é down \r\n'.encode('utf-8')
    second = b'EMPTY\n'
    assert await submit(input_port, first[:6], first[6:] + second) == b''
    assert await submit(input_port, b'MOUSE click\n') == b'ERR queue full; command not queued\n'

    reader, writer = await connect(output_port)
    try:
        # A connected receiver must not get anything before asking for it.
        await asyncio.wait_for(reader.read(1), 0.1)
    except TimeoutError:
        pass
    else:
        raise AssertionError("Data pushed without a request")

    extra_reader, extra_writer = await connect(output_port)
    assert await extra_reader.read() == b'ERR receiver already connected\n'
    await close(extra_writer)

    writer.write(b'NE')
    await writer.drain()
    await asyncio.sleep(0.01)
    writer.write(b'XT\r\n')
    assert await reader.readline() == b'DATA\n'
    assert await reader.readline() == first
    writer.write(b'BAD\n')
    assert await reader.read() == b'ERR expected NEXT\n'
    await close(writer)

    reader, writer = await connect(output_port)
    writer.write(b'NEXT\nNEXT\n')
    assert await reader.readline() == b'DATA\n'
    assert await reader.readline() == second
    assert await reader.readline() == b'EMPTY\n'

    assert await submit(input_port, b'\xff\n') == b'ERR command is not valid UTF-8\n'
    assert await submit(input_port, b'\r\n') == b'ERR empty command\n'
    assert await submit(input_port, b'key press') == b'ERR incomplete command: missing newline\n'
    assert await submit(input_port, b'k' * 64 + b'\n') == b'ERR command exceeds max_command_bytes\n'
    last = b'k' * 63 + b'\n'
    assert await submit(input_port, last) == b''

    idle_reader, idle_writer = await connect(input_port)
    signal.raise_signal(signal.SIGINT)
    await server_task
    assert await reader.read() == b''
    assert await idle_reader.read() == b''
    await close(writer)
    await close(idle_writer)

    stop = asyncio.Event()
    restarted = asyncio.create_task(Relay(config).run(stop))
    reader, writer = await connect(output_port)
    writer.write(b'NEXT\n')
    assert await reader.readline() == b'EMPTY\n'
    stop.set()
    await restarted
    await close(writer)

    # Use a fresh output port so older TCP sessions do not affect the bind check.
    unused_input, unused_output = spare_ports()
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        blocked = replace(config, input_port=occupied.getsockname()[1], output_port=unused_output)
        try:
            await Relay(blocked).run(asyncio.Event())
        except OSError as error:
            assert 'cannot bind sender' in str(error)
        else:
            raise AssertionError("Startup should fail with an occupied port")
    with socket.socket() as released:
        released.bind(("127.0.0.1", unused_output))


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    asyncio.run(asyncio.wait_for(check(), timeout=10))
    print('Socket integration checks passed.')
