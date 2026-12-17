"""A keeper process for tests (ssh_keeper.CHILD): the real keeper with an in-memory keyring, so a test that starts
one never reads or writes the keyring of whoever runs the tests (conftest's _never_the_real_keyring covers only the
test process itself). Each keyring call is written to $HPC_HUB_TEST_KEYRING_LOG, so the test can see it was this one."""

import os
import sys

from hpc_hub.core import credentials, ssh_keeper

_store: dict = {}


def _key(attrs: dict) -> tuple:
    return tuple(sorted(attrs.items()))


def _note(what: str) -> None:
    if log := os.environ.get("HPC_HUB_TEST_KEYRING_LOG"):
        with open(log, "a", encoding="utf-8") as f:
            f.write(what + "\n")


def _fake_store(attrs: dict, label: str, secret: str) -> None:
    _note("store")
    _store[_key(attrs)] = secret


def _fake_lookup(attrs: dict) -> str | None:
    _note("lookup")
    return _store.get(_key(attrs))


def _fake_clear(attrs: dict) -> None:
    _note("clear")
    _store.pop(_key(attrs), None)


def _no_vault(*_args, **_kwargs):
    raise RuntimeError("a test keeper must never reach the real keyring")


credentials._store, credentials._lookup, credentials._clear = _fake_store, _fake_lookup, _fake_clear
credentials._vault = _no_vault

if __name__ == "__main__":
    sys.exit(ssh_keeper.main(sys.argv[1:]))
