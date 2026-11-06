#!/usr/bin/env python3
"""Send a plain-text email via QQ Mail SMTP."""

import argparse
import json
import os
import smtplib
import ssl
import sys
from email.message import EmailMessage
from pathlib import Path


CONFIG_PATH = Path(os.environ.get(
    "EXPERIMENT_SMTP_CONFIG", str(Path.home() / ".config/experiment-console/smtp.json")
)).expanduser()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recipient", help="Recipient email address")
    parser.add_argument("subject", help="Email subject")
    parser.add_argument("message", help="Plain-text message, or - to read stdin")
    args = parser.parse_args()

    try:
        config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        sender = config["sender"]
        code = config["authorization_code"]
        if not all(isinstance(value, str) and value.strip() for value in (sender, code)):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError):
        print(f"Cannot load SMTP credentials from {CONFIG_PATH}.", file=sys.stderr)
        return 1

    try:
        email = EmailMessage()
        email["From"] = sender
        email["To"] = args.recipient
        email["Subject"] = args.subject
        email.set_content(sys.stdin.read() if args.message == "-" else args.message)
        with smtplib.SMTP_SSL(
            "smtp.qq.com", 465, timeout=15, context=ssl.create_default_context()
        ) as smtp:
            smtp.login(sender, code)
            smtp.send_message(email, from_addr=sender, to_addrs=[args.recipient])
    except smtplib.SMTPResponseException as error:
        print(f"Email failed (SMTP {error.smtp_code}).", file=sys.stderr)
        return 1
    except (OSError, ValueError) as error:
        print(f"Email failed ({type(error).__name__}).", file=sys.stderr)
        return 1

    print("Email accepted by SMTP server.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
