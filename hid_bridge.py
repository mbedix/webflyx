"""Send keyboard and mouse input through a Hagstrom USBtoUSB bridge.

Install with `python -m pip install pyserial`. The source port is 19200 8N1.
For `text`, leave the bridge in its factory ASCII mode. For `keys`, set
Key Number Mode with Hagstrom's configuration utility first, then use the
decimal make codes in its manual. Configure the target display resolution
in that utility before using absolute mouse coordinates.

Usage:
python -m pip install pyserial
python hid_bridge.py COM5 text "Test input" --enter
python hid_bridge.py COM5 move 320 240
python hid_bridge.py COM5 click 320 240 --button left
"""

import argparse
import struct
import time


BUTTONS = {"left": 1, "right": 2, "middle": 4}


class HagstromUSBtoUSB:
    """Use a serial stream already opened at 19200 8N1."""

    def __init__(self, stream):
        self.stream = stream

    def _send(self, packet):
        if self.stream.write(packet) != len(packet):
            raise OSError("Incomplete write to the HID bridge")
        self.stream.flush()

    def type_text(self, text, interval=0.03):
        """Type printable ASCII, Tab, Backspace, Escape, and Enter."""
        data = text.replace("\r\n", "\r").replace("\n", "\r").encode("ascii")
        if any(code not in (8, 9, 13, 27) and not 32 <= code <= 126 for code in data):
            raise ValueError("Text includes an unsupported ASCII control character")
        for index, code in enumerate(data):
            if index:
                time.sleep(interval)
            self._send(bytes((code,)))

    def tap_keys(self, *codes, hold=0.08):
        """Press a chord of documented decimal make codes in Key Number Mode."""
        if not codes or len(set(codes)) != len(codes):
            raise ValueError("Supply one or more distinct key numbers")
        if any(not 1 <= code <= 126 or code == 0x38 for code in codes):
            raise ValueError("Use make codes from Hagstrom's Key Number table")
        try:
            self._send(bytes(codes))
            time.sleep(hold)
        finally:
            self._send(bytes(code | 0x80 for code in reversed(codes)))

    def _mouse(self, x, y, buttons=0):
        if not 0 <= x <= 65535 or not 0 <= y <= 65535:
            raise ValueError("Coordinates must be between 0 and 65535")
        self._send(struct.pack(">BHHB", 0, x, y, 0x08 | buttons))

    def move_to(self, x, y):
        """Move to absolute target coordinates with all buttons released."""
        self._mouse(x, y)

    def click(self, x, y, button="left", hold=0.15):
        """Move to a position, then press and release a button there."""
        mask = BUTTONS[button]
        self.move_to(x, y)
        time.sleep(0.05)
        try:
            self._mouse(x, y, mask)
            time.sleep(hold)
        finally:
            self._mouse(x, y)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("port", help="Source serial port, for example COM5")
    commands = parser.add_subparsers(dest="command", required=True)

    text = commands.add_parser("text", help="Type text in factory ASCII mode")
    text.add_argument("value")
    text.add_argument("--enter", action="store_true", help="Append Enter")

    keys = commands.add_parser("keys", help="Tap a chord in Key Number Mode")
    keys.add_argument("codes", type=int, nargs="+", help="Decimal make codes")

    for action in ("move", "click"):
        mouse = commands.add_parser(action, help="Use absolute target coordinates")
        mouse.add_argument("x", type=int)
        mouse.add_argument("y", type=int)
        if action == "click":
            mouse.add_argument("--button", choices=BUTTONS, default="left")

    args = parser.parse_args()
    try:
        import serial
    except ImportError:
        parser.exit(2, "Install pySerial with python -m pip install pyserial\n")

    try:
        with serial.Serial(args.port, baudrate=19200, write_timeout=1) as stream:
            bridge = HagstromUSBtoUSB(stream)
            if args.command == "text":
                bridge.type_text(args.value + ("\r" if args.enter else ""))
            elif args.command == "keys":
                bridge.tap_keys(*args.codes)
            elif args.command == "move":
                bridge.move_to(args.x, args.y)
            else:
                bridge.click(args.x, args.y, args.button)
    except (ValueError, OSError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
