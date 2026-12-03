"""Create a deployment .env without emitting credentials."""
import argparse
import base64
import os
import secrets
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec


def encode(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("destination", type=Path)
args = parser.parse_args()
key = ec.generate_private_key(ec.SECP256R1())
private = key.private_bytes(
    serialization.Encoding.DER, serialization.PrivateFormat.TraditionalOpenSSL,
    serialization.NoEncryption(),
)
public = key.public_key().public_bytes(
    serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint,
)
values = {
    "SESSION_SECRET": secrets.token_urlsafe(48),
    "SUMMARY_TOKEN": secrets.token_urlsafe(32),
    "PUSH_PRIVATE_KEY": encode(private),
    "PUSH_PUBLIC_KEY": encode(public),
}
fd = os.open(args.destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w") as f:
    f.writelines(f"{name}={value}\n" for name, value in values.items())
