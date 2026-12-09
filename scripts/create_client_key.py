"""Create a private client token file; print only its non-secret server configuration."""

import argparse
import hashlib
import json
import os
import re
import secrets
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("user")
parser.add_argument("--output", required=True, type=Path)
args = parser.parse_args()
if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", args.user):
    parser.error("User ID must contain 1–64 letters, digits, hyphens or underscores")
path = args.output.expanduser()
path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
token = secrets.token_urlsafe(32)
# Exclusive creation avoids silently replacing a credential used by an existing client.
fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w") as output:
    output.write(token + "\n")
print(json.dumps({args.user: [hashlib.sha256(token.encode()).hexdigest()]}))
