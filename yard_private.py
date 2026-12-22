"""Bind a trusted personal file selection to the native private history API."""

import json
import os
import stat
from pathlib import Path


def unique(pairs):
    data = {}
    for name, value in pairs:
        if name in data:
            raise ValueError("duplicate private profile field")
        data[name] = value
    return data


def arguments(filename, op, args, protected):
    """Return literal command arguments. No keys or file contents are read here."""
    profile = Path(filename).resolve(strict=True)
    info = profile.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
        raise ValueError("expected a private profile up to 64 KiB")
    data = json.loads(profile.read_text(encoding="utf-8"), object_pairs_hook=unique)
    fields = {"type", "vault", "root", "files", "age", "recipients", "identity", "check_identity"}
    if (not isinstance(data, dict) or data.get("type") != "yard.private.v1"
            or "vault" not in data or data.keys() - fields):
        raise ValueError("expected a yard.private.v1 profile with a vault")

    def local(field):
        value = data.get(field)
        if not isinstance(value, str) or not value or "\0" in value:
            raise ValueError(f"expected a path for private profile field {field}")
        # Keep symlinks in the argument so the native bridge can reject them.
        return profile.parent / value

    vault = local("vault")
    files = data.get("files", [])
    if ("files" in data and (not isinstance(files, list) or not 1 <= len(files) <= 64 or
            any(not isinstance(f, str) or not f or "\0" in f for f in files)
            or len(files) != len(set(files)))):
        raise ValueError("expected 1 to 64 distinct private file paths")
    roots = [Path(p).resolve() for p in protected]
    if "root" in data:
        roots.append(local("root").resolve())
    separate = [profile, *(local(k) for k in ("age", "identity", "recipients", "check_identity") if k in data)]
    for path in separate:
        actual = path.resolve()
        if any(actual.is_relative_to(root) for root in [*roots, vault.resolve()]):
            raise ValueError("keep the personal profile, tools and keys outside project and vault trees")

    def outside(path):
        actual = path.resolve()
        if any(actual.is_relative_to(root) or root.is_relative_to(actual) for root in roots):
            raise ValueError("keep personal storage and restored files separate from project trees")
        if any(item.resolve().is_relative_to(actual) for item in separate):
            raise ValueError("choose a location separate from the personal profile, tools and keys")

    outside(vault)
    result = [op, vault]
    if op in ("current", "history") and not args:
        return result
    if op == "save" and (not args or (len(args) == 2 and args[0] == "--expect")):
        if not files:
            raise ValueError("declare the files to save in the personal profile")
        result.extend([local("root"), "--age", local("age"), "--recipients", local("recipients"), *args])
        for path in files:
            result.extend(["--file", path])
        return result
    if op == "verify" and (len(args) == 1 or (len(args) == 2 and args[1] == "--decrypt")):
        result.append(args[0])
        if len(args) == 1:
            return result
    elif op == "rekey" and len(args) == 1:
        result.append(args[0])
    elif op in ("transfer", "restore", "export") and len(args) == 2 and args[1]:
        # Unlike profile settings, the explicit destination is caller-relative.
        dest = Path.cwd() / args[1]
        outside(dest)
        result.extend([args[0], dest])
        if op == "transfer":
            return result
    else:
        raise ValueError("invalid personal operation, see ./dev --help")
    if op in ("rekey", "export"):
        result.extend(["--recipients", local("recipients")])
        if "check_identity" in data:
            result.extend(["--check-identity", local("check_identity")])
    return [*result, "--age", local("age"), "--identity", local("identity")]
