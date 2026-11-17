#!/usr/bin/env python3
"""Send a plain-text email via QQ Mail SMTP."""

import argparse
import json
import base64
import http.client
import os
import smtplib
import ssl
import sys
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urlsplit, unquote


CONFIG_PATH = Path(os.environ.get(
    "EXPERIMENT_SMTP_CONFIG", str(Path.home() / ".config/experiment-console/smtp.json")
)).expanduser()



def smtp_connection():
    """Use an explicitly configured HTTP CONNECT proxy, preserving TLS verification."""
    proxy = os.environ.get("EXPERIMENT_SMTP_PROXY")
    if not proxy:
        return smtplib.SMTP_SSL("smtp.qq.com", 465, timeout=15,
                                context=ssl.create_default_context())
    if os.environ.get("EXPERIMENT_SMTP_DIRECT_FIRST") == "1":
        try:
            return smtplib.SMTP_SSL("smtp.qq.com", 465, timeout=5,
                                    context=ssl.create_default_context())
        except OSError:
            pass  # Try the configured proxy if direct TCP/TLS is unavailable.
    parsed = urlsplit(proxy)
    if parsed.scheme != "http" or not parsed.hostname:
        raise ValueError("EXPERIMENT_SMTP_PROXY must be an HTTP proxy URL")

    class ProxiedSMTP(smtplib.SMTP_SSL):
        def _get_socket(self, host, port, timeout):
            connection = http.client.HTTPConnection(parsed.hostname, parsed.port or 80, timeout=timeout)
            headers = {}
            if parsed.username is not None:
                credentials = unquote(parsed.username) + ":" + unquote(parsed.password or "")
                headers["Proxy-Authorization"] = "Basic " + base64.b64encode(credentials.encode()).decode()
            connection.set_tunnel(host, port, headers=headers)
            try:
                connection.connect()
                sock = self.context.wrap_socket(connection.sock, server_hostname=host)
                connection.sock = None
                return sock
            finally:
                connection.close()

    return ProxiedSMTP("smtp.qq.com", 465, timeout=15, context=ssl.create_default_context())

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
        smtp = smtp_connection()
        try:
            smtp.login(sender, code)
            smtp.send_message(email, from_addr=sender, to_addrs=[args.recipient])
        finally:
            # Delivery success must not be reversed by a failed QUIT exchange.
            smtp.close()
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
