#!/usr/bin/env python3
"""Check your Abra account against the API, without Home Assistant.

Signs in exactly like the integration does, lists your homes, hubs, devices
and alarms, checks that token refresh works, and can save a redacted dump you
can share when reporting a problem.

Usage:
    pip install aiohttp
    python3 scripts/abra_probe.py
    python3 scripts/abra_probe.py --email you@example.com --dump abra-dump.json

The password is read with getpass and only sent to Abra's login service
(as an SRP proof, not in clear text). Nothing is stored.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import importlib.util
import json
import logging
from pathlib import Path
import sys
from types import ModuleType
from typing import Any

try:
    import aiohttp
except ImportError:  # pragma: no cover
    sys.exit("This script needs aiohttp:  pip install aiohttp")

PACKAGE = Path(__file__).resolve().parent.parent / "custom_components" / "abralife"
# Removed from the dump. Home nicknames are often street addresses.
REDACT = {
    "serialNumber",
    "macAddress",
    "imei",
    "ipAddress",
    "email",
    "firstName",
    "lastName",
    "nickname",
}


def _mask_email(email: str) -> str:
    """``someone@example.com`` -> ``s***@example.com`` (for shareable output)."""
    name, _, domain = email.partition("@")
    return f"{name[:1]}***@{domain}" if domain else "***"


def _load(name: str) -> ModuleType:
    """Load a module from the integration without importing Home Assistant."""
    spec = importlib.util.spec_from_file_location(
        f"abra_probe_{name}", PACKAGE / f"{name}.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


abra = _load("abra_client")
models = _load("models")


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: ("**REDACTED**" if key in REDACT and item else _redact(item))
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


def _short(typename: str) -> str:
    return typename.removeprefix("TraitAttribute")


def _attribute_values(attr: dict[str, Any]) -> str:
    skip = {"__typename", "editable", "dataType"}
    parts = [f"{key}={value}" for key, value in attr.items() if key not in skip]
    if attr.get("dataType"):
        parts.append(f"[{attr['dataType']}]")
    return ", ".join(parts)


def _print_device(device: dict[str, Any], indent: str) -> None:
    area = (device.get("area") or {}).get("areaName") or "no area"
    print(
        f"{indent}- {device.get('name')!r}  type={device.get('deviceType')}  area={area}"
    )
    for trait in models.iter_traits(device):
        for attr in trait.get("attributes") or []:
            if not attr:
                continue
            typename = attr.get("__typename", "?")
            control = (
                "  (controllable)"
                if models.is_controllable(device, typename)
                and typename in models.COMMAND_FOR_ATTRIBUTE
                else ""
            )
            print(f"{indent}    {_short(typename)}: {_attribute_values(attr)}{control}")
        if not trait.get("attributes"):
            print(f"{indent}    trait {trait.get('traitType')} (no attributes we read)")


async def _sign_in(auth: Any, email: str, password: str) -> Any:
    result = await auth.login(email, password)
    while isinstance(result, abra.MfaChallenge):
        where = result.destination or "your authenticator app"
        code = await asyncio.to_thread(
            input, f"Abra wants a {result.name} code (sent to {where}): "
        )
        result = await auth.respond_to_mfa(result, code)
    return result


def main() -> int:
    """Parse arguments, ask for credentials, run the checks."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--email", help="Abra account e-mail")
    parser.add_argument("--dump", type=Path, help="write a redacted JSON dump here")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    email = args.email or input("Abra e-mail: ").strip()
    password = getpass.getpass("Abra password (not shown): ")
    return asyncio.run(run(email, password, args.dump))


async def run(email: str, password: str, dump: Path | None) -> int:
    """Sign in, refresh, and list everything."""
    async with aiohttp.ClientSession() as session:
        auth = abra.AbraAuth(session)
        print("\n1. Signing in...")
        try:
            tokens = await _sign_in(auth, email, password)
        except abra.AbraAuthError as err:
            print(f"   FAILED: {err} ({err.code})")
            return 1
        except abra.AbraError as err:
            print(f"   FAILED: {err}")
            return 1
        print(f"   OK. Signed in as {_mask_email(tokens.email or email)}.")

        print("\n2. Refreshing the token (Home Assistant does this every hour)...")
        try:
            refreshed = await auth.refresh(tokens.refresh_token)
        except abra.AbraError as err:
            print(f"   FAILED: {err}")
            print("   Home Assistant would ask you to sign in again after one hour.")
            return 1
        print("   OK.")

        client = abra.AbraClient(
            session, refreshed.refresh_token, auth=auth, tokens=refreshed
        )

        print("\n3. Loading homes, hubs and devices...")
        try:
            homes = await client.get_homes()
        except abra.AbraAuthError as err:
            print(f"   FAILED: the API refused this account: {err}")
            return 1
        except abra.AbraError as err:
            print(f"   FAILED: {err}")
            return 1
        print(f"   OK. {len(homes)} home(s).")

        alarms: dict[str, Any] = {}
        for number, home in enumerate(homes, start=1):
            info = home.get("homeInfo") or {}
            # No nickname here: it is often a street address.
            print(f"\n   Home {number} ({info.get('homeType')})")
            for hub in home.get("hubs") or []:
                connected = (
                    models.find_attribute(hub, models.T_IS_CONNECTED) or {}
                ).get("isConnected")
                guard = (hub.get("waterGuard") or {}).get("mode")
                print(
                    f"     Hub {hub.get('name')!r}  connected={connected}  water guard={guard}"
                )
                for device in hub.get("devices") or []:
                    _print_device(device, "       ")
            try:
                alarms[home["id"]] = await client.get_alarms(home["id"])
            except abra.AbraError as err:
                alarms[home["id"]] = f"error: {err}"
            home_alarms = alarms[home["id"]]
            if isinstance(home_alarms, str):
                print(f"     Alarms: {home_alarms}")
            else:
                print(f"     Alarms: {len(home_alarms)}")
                for alarm in home_alarms:
                    print(
                        f"       - {alarm.get('__typename')}: state={alarm.get('state')}"
                        f" triggered={alarm.get('triggeredAt')}"
                        + (f" armed={alarm['isArmed']}" if "isArmed" in alarm else "")
                    )

        if dump:
            text = json.dumps(_redact({"homes": homes, "alarms": alarms}), indent=2)
            await asyncio.to_thread(dump.write_text, text)
            print(
                f"\nWrote a redacted dump to {dump} (serial numbers and MACs removed)."
            )

    print(
        "\nAll checks passed. The Home Assistant integration should work with this account."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
