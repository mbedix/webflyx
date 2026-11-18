"""Queue a keyboard command, for example: KMS_keyboard.py shift A."""

from kms_client import send_main


if __name__ == "__main__":
    raise SystemExit(send_main("keyboard"))
