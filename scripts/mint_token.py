#!/usr/bin/env python3
"""Mint a test JWT. For local testing only.

A real deployment would not run this. Users would sign in through an SSO
provider and the service would verify that provider's tokens.

Example: python scripts/mint_token.py --tenant tenant_alder --user ana --role admin
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.auth import ROLES, mint_token  # noqa: E402
from app.config import Settings  # noqa: E402

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--tenant", required=True)
parser.add_argument("--user", required=True)
parser.add_argument("--role", required=True, choices=ROLES)
parser.add_argument("--ttl", type=int, default=3600, help="lifetime in seconds")
args = parser.parse_args()
print(mint_token(Settings(), args.tenant, args.user, args.role, args.ttl))
