"""Secret references -> values, resolved at call time and never logged.

    keychain://<service>/<account>   macOS Keychain via `keyring` (Security framework API;
                                     the value is never put on a command line)
    env://<NAME>                     environment variable (CI / containers)
"""
from __future__ import annotations

import os
import re

from ads_monitor.errors import AdsMonitorError

_REF = re.compile(r"^(keychain|env)://([A-Za-z0-9_.-]+)(?:/([A-Za-z0-9_.-]+))?$")


class SecretNotFoundError(AdsMonitorError):
    code = "SECRET_NOT_FOUND"


def parse_ref(ref: str) -> tuple[str, str, str | None]:
    m = _REF.match(ref or "")
    if not m:
        raise ValueError("secret ref must look like keychain://service/account or env://NAME")
    scheme, a, b = m.groups()
    if scheme == "keychain" and not b:
        raise ValueError("keychain ref needs service and account: keychain://service/account")
    return scheme, a, b


def get_secret(ref: str) -> str:
    scheme, a, b = parse_ref(ref)
    if scheme == "env":
        value = os.environ.get(a)
    else:
        import keyring  # optional dependency: pip install -e ".[live]"
        value = keyring.get_password(a, b or "")
    if not value:
        # the message names the reference, never a value
        raise SecretNotFoundError(f"secret not found for {ref}")
    return value


def set_secret(ref: str, value: str) -> None:
    scheme, a, b = parse_ref(ref)
    if scheme != "keychain":
        raise ValueError("only keychain:// refs can be written")
    import keyring
    keyring.set_password(a, b or "", value)


def has_secret(ref: str) -> bool:
    try:
        get_secret(ref)
        return True
    except SecretNotFoundError:
        return False
