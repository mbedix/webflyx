"""Queue a mouse command, for example: KMS_mouse.py up right-click."""

from kms_client import send_main


if __name__ == "__main__":
    raise SystemExit(send_main("mouse"))
