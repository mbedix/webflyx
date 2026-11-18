# Keyboard and mouse TCP mock

This terminal relay stands in for an RS-422 keyboard/mouse connection during app testing. It receives high-level commands over localhost TCP, displays them with timestamps, and queues them in arrival order. A second TCP port returns one command per request. It does not emulate serial signaling or inject events into the operating system.

## Files

| File | Use |
| --- | --- |
| `mock_server.py` | Starts the two TCP listeners, logs events, and manages the queue. |
| `config.json` | Settings shared by the server and clients. Keep it beside the Python files unless you pass `--config`. |
| `KMS_keyboard.py` | Queues one keyboard command from its arguments. |
| `KMS_mouse.py` | Queues one mouse command from its arguments. |
| `KMS_compare.py` | Consumes and compares the next queued command. |
| `kms_client.py` | Shared client code imported by the three `KMS_*.py` scripts; do not run it directly. |

## Start and stop

Runs on Windows or Linux with Python 3.11 or newer. It uses only the Python standard library; no `pip` installs or serial drivers are needed. Open a terminal in the folder containing these files.

Windows (PowerShell):

```powershell
py .\mock_server.py
```

Linux:

```sh
python3 ./mock_server.py
```

Wait for `Listening` before running the clients. Every command-line script supports `--help`. The server prints timestamped connection events, queued commands, queue depths, and errors to its terminal. No log file is created.

Press **Ctrl+C** in the server terminal to stop (or send `SIGTERM` to the server process on Linux). The server closes both listeners, stops accepting commands and requests, and gives any reply already being written time to finish. The queue is in memory: unrequested commands are counted in the shutdown log and discarded, not saved across restarts.

## Configuration

The default `config.json` is resolved beside the scripts, not in the current working directory. All settings in the table are required. To use another file, pass `--config other.json` to both the server and your client scripts. For clients, put the option before the positional arguments. Restart the server after editing its settings.

| Setting | Default | Rules and effect |
| --- | --- | --- |
| `host` | `127.0.0.1` | Numeric loopback address only; use `::1` for IPv6. Remote computers cannot connect. |
| `input_port` | `9422` | Sender TCP port. Integer from 1 to 65535; must differ from `output_port`. |
| `output_port` | `9423` | Receiver TCP port. Integer from 1 to 65535. |
| `max_command_bytes` | `4096` | Maximum bytes per command, including its newline (`\n` or `\r\n`). Integer from 2 to 1048576. Count encoded bytes, not characters. |
| `queue_capacity` | `1024` | Maximum number of unreturned commands. Positive integer. A full queue rejects new commands rather than overwriting old ones. |
| `write_timeout_seconds` | `3.0` | Maximum wait for the server's reply write to drain. The client scripts also use this value for their socket timeouts. Greater than 0 and at most 300 seconds. |
| `shutdown_timeout_seconds` | `5.0` | Maximum wait for an in-flight reply and connection cleanup before forced closure. Greater than 0 and at most 300 seconds. |

## Connect your apps

### Input port: `127.0.0.1:9422`

Connect the **sender** and send one nonempty UTF-8 command per line, terminated by LF (`\n`) or CRLF (`\r\n`). You can send commands before the receiver connects or while it is disconnected. The relay does not interpret the command fields. If you want to use `KMS_compare.py` with another app, send the same JSON Lines format as the bundled senders:

```jsonl
{"device":"keyboard","command":["shift","A"]}
{"device":"mouse","command":["up","right-click"]}
```

With your own receiver, any nonempty UTF-8 line such as `shift A\n` is also valid. The relay preserves and returns it unchanged, but `KMS_compare.py` will not match it because it is not in the client format.

Only one sender can be connected at a time. It can send multiple commands on the same connection. A full queue, an extra sender, or an empty, oversized, invalid UTF-8, or unterminated command causes the relay to log a rejection, attempt an `ERR <reason>\n` reply, and close that sender connection. Previously queued commands are retained. There is no success acknowledgment. To submit a single command and check for a rejection, send the line, half-close your socket's write side, and read until the error line or EOF.

### Output port: `127.0.0.1:9423`

Connect the **receiver** (one connection at a time). Nothing is pushed automatically. Each `NEXT\n` request (CRLF also accepted) gets one reply:

| First line | Meaning |
| --- | --- |
| `DATA\n` | Read one more line: the oldest queued command, with its original bytes and line ending. |
| `EMPTY\n` | No command is queued. There is no second line; try `NEXT` again later. |
| `ERR <reason>\n` | An invalid request or extra receiver connection; the server closes that connection. |

`NEXT` is case-sensitive. Read complete lines, not individual TCP reads. You can reuse a connection for subsequent requests. Commands remain queued across receiver reconnects while the server runs. A command is removed after the server's socket write drains, not after an application acknowledgment. If the relay detects a write failure, the command stays queued for retry; the receiver may already have received some or all of that reply. A drained write does not prove the receiver processed the command.

## Command-line clients

With a freshly started server, open another terminal in this folder. On Windows, run:

```powershell
py .\KMS_keyboard.py shift A
py .\KMS_mouse.py up right-click
py .\KMS_compare.py command eq shift A
py .\KMS_compare.py command eq up right-click
```

On Linux, run:

```sh
python3 ./KMS_keyboard.py shift A
python3 ./KMS_mouse.py up right-click
python3 ./KMS_compare.py command eq shift A
python3 ./KMS_compare.py command eq up right-click
```

The two sender commands are silent on success, and each comparison prints `true`. Running either comparison again after those two commands are consumed prints `false`.

`KMS_compare.py command eq <expected arguments>` requests and consumes one command, **even on a mismatch**. It does not search the queue. It compares the argument list exactly (including case and order) and ignores whether it came from the keyboard or mouse. Quote any single argument that contains spaces, for example `shift "Page Up"`. To send a token beginning with `-`, use `--` before the positional arguments to end option parsing.

| Script | Exit `0` | Exit `1` | Exit `2` |
| --- | --- | --- | --- |
| Keyboard or mouse | Connection closed without a server error; no stdout. This is not an acknowledgment. | Not used. | Usage, configuration, connection, or server rejection; message on stderr. |
| Compare | Exact match; stdout `true`. | Mismatch, empty queue, or command not in the client format; stdout `false`. | Usage, configuration, connection, or protocol error; message on stderr and no boolean. |

Read `$LASTEXITCODE` in PowerShell or `$?` in a POSIX shell immediately after the command. Treat exit `1` from compare as a valid negative result, not as a connection failure.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| `cannot bind` | Stop the other process using the port, or change both scripts' settings to use an available port. |
| Connection refused or timed out | Wait for the server's `Listening` message. Check that the server and client read the same config and are on the same machine. |
| Queue full | Retrieve commands with `NEXT` or the compare client before retrying, or increase `queue_capacity` and restart. Restarting discards the current queue. |
| Sender or receiver already connected | Disconnect the existing client for that port, then retry. |
| Unexpected `false` | Check the server's queue log, the order of earlier commands, the JSON format, and exact argument spelling and case. If a command was present, the compare already consumed it. |

## Optional developer checks

If you have the original workspace, `work/check_relay.py` tests TCP framing, FIFO order, queue limits, reconnects, and graceful shutdown. `work/check_kms_clients.py` exercises all three client scripts and verifies their output and exit codes. These are not required to use the mock. Both start their own test server on temporary localhost ports; you do not need to start one first. From the workspace root, run:

```powershell
py -B .\work\check_relay.py
py -B .\work\check_kms_clients.py
```

```sh
python3 -B ./work/check_relay.py
python3 -B ./work/check_kms_clients.py
```
