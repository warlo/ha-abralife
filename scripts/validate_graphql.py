#!/usr/bin/env python3
"""Validate the integration's GraphQL documents against Abra's schema.

Run this when Abra publishes a new schema, or after changing a query:

    pip install graphql-core
    python3 scripts/validate_graphql.py                 # downloads the schema
    python3 scripts/validate_graphql.py --schema schema.graphql
"""

from __future__ import annotations

import argparse
import importlib.util
from pathlib import Path
import re
import sys
import urllib.request

from graphql import build_schema, parse, validate

SCHEMA_URL = "https://developer.abralife.com/schema.graphql"
CLIENT = (
    Path(__file__).resolve().parent.parent
    / "custom_components"
    / "abralife"
    / "abra_client.py"
)
BUILTIN_DIRECTIVES = {"deprecated", "skip", "include", "specifiedBy", "oneOf"}
AWS_SCALARS = [
    "AWSDateTime",
    "AWSDate",
    "AWSTime",
    "AWSTimestamp",
    "AWSEmail",
    "AWSJSON",
    "AWSURL",
    "AWSPhone",
    "AWSIPAddress",
]


def load_schema(sdl: str):
    """Build a schema, declaring AppSync directives and scalars it leaves out."""
    used = set(re.findall(r"@(\w+)", sdl))
    defined = set(re.findall(r"directive\s+@(\w+)", sdl))
    extra = [
        f"directive @{name}(mutations: [String]) repeatable on FIELD_DEFINITION | OBJECT | FIELD"
        for name in sorted(used - BUILTIN_DIRECTIVES - defined)
    ]
    extra += [
        f"scalar {scalar}"
        for scalar in AWS_SCALARS
        if re.search(rf"\b{scalar}\b", sdl)
        and not re.search(rf"scalar\s+{scalar}\b", sdl)
    ]
    return build_schema(sdl + "\n" + "\n".join(extra), assume_valid_sdl=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--schema", type=Path, help="local schema file")
    args = parser.parse_args()

    if args.schema:
        sdl = args.schema.read_text()
    else:
        with urllib.request.urlopen(SCHEMA_URL, timeout=30) as resp:
            sdl = resp.read().decode()
    schema = load_schema(sdl)

    spec = importlib.util.spec_from_file_location("abra_client_check", CLIENT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)

    failures = 0
    for name in sorted(dir(module)):
        value = getattr(module, name)
        if not (name.isupper() and isinstance(value, str)):
            continue
        if not re.search(r"^\s*(query|mutation)\b", value, re.MULTILINE):
            continue
        errors = validate(schema, parse(value))
        print(("OK   " if not errors else "FAIL ") + name)
        for error in errors:
            print("      " + error.message)
            failures += 1
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
