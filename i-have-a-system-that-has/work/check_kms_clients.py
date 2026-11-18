"""Optional end-to-end checks that launch each KMS CLI as a subprocess."""

import asyncio
import json
import sys
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory

from check_relay import Config, Relay, connect, close, spare_ports, submit


OUTPUTS = Path(__file__).resolve().parents[1] / "outputs"


async def invoke(config_file, script, *arguments):
    """Capture output and exit status from the real command-line entry point."""
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-B", str(OUTPUTS / f"KMS_{script}.py"),
        "--config", str(config_file), *arguments,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    return process.returncode, stdout.strip(), stderr.strip()


async def check(config_file):
    input_port, output_port = spare_ports()
    config = Config("127.0.0.1", input_port, output_port, 128, 2, 2, 2)
    config_file.write_text(json.dumps(asdict(config)), encoding="utf-8")
    stop = asyncio.Event()
    server = asyncio.create_task(Relay(config).run(stop))
    reader, writer = await connect(output_port)
    writer.write_eof()
    await reader.read()
    await close(writer)

    async def call(script, *arguments):
        return await invoke(config_file, script, *arguments)

    try:
        assert await call("keyboard", "shift", "A") == (0, b"", b"")
        assert await call("mouse", "up", "right-click") == (0, b"", b"")
        code, stdout, stderr = await call("keyboard", "extra")
        assert code == 2 and not stdout and b"queue full" in stderr
        assert await call("compare", "command", "eq", "shift", "A") == (0, b"true", b"")
        assert await call("compare", "command", "eq", "up", "right-click") == (0, b"true", b"")
        assert await call("compare", "command", "eq", "shift", "A") == (1, b"false", b"")

        assert await call("keyboard", "shift", "Page Up") == (0, b"", b"")
        assert await call("compare", "command", "eq", "shift", "Page Up") == (0, b"true", b"")
        assert await call("keyboard", "shift", "A") == (0, b"", b"")
        assert await call("compare", "command", "eq", "shift", "a") == (1, b"false", b"")
        assert await call("compare", "command", "eq", "shift", "A") == (1, b"false", b"")

        assert await submit(input_port, b'{"device":"mouse","command":["up","right-click"]}\r\n') == b''
        assert await call("compare", "command", "eq", "up", "right-click") == (0, b"true", b"")
        assert await submit(input_port, b'unsupported wire format\n') == b''
        assert await call("compare", "command", "eq", "up", "right-click") == (1, b"false", b"")
    finally:
        stop.set()
        await server

    code, stdout, stderr = await call("compare", "command", "eq", "shift", "A")
    assert code == 2 and not stdout and stderr


if __name__ == "__main__":
    with TemporaryDirectory(dir=Path(__file__).parent) as temp_dir:
        asyncio.run(asyncio.wait_for(check(Path(temp_dir) / "config.json"), 15))
    print("KMS command-line checks passed.")
