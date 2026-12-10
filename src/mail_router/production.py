"""What production refuses: with HORIZON_ENV=prod the mail handler does not start when a
setting is meant only for test data (the same rules as every AI app's backend/production.py)

HORIZON_ENV is local (the default), dev, test or prod. In prod:
  * DEMO_MODE must be off (Horizon's demo controls could reset or pause real work);
  * DATABASE_URL must be PostgreSQL (SQLite inside a container is lost on every restart);
  * the mail handler must read the real mailbox, not a folder of .eml test files;
  * every outside service that sees the documents must be approved for customer data:
    the LLM providers and the PDF parser in hyperparams.py (provider=..., engine=...).
    Services that run on our own machines (LOCAL_SERVICES) are always allowed; any other
    must be named in APPROVED_SERVICES, e.g. APPROVED_SERVICES=anthropic,llamaparse, once
    there is an agreement for customer data with it (no free tiers: they may keep or train
    on what they are sent, and promise nothing about where it is processed).

Refusing is the point: a wrong setting stops the container with the reason in its log,
instead of real policyholder data reaching a demo control or a free tier.
"""

from __future__ import annotations

import dataclasses
from typing import Any, Iterable, Mapping

ENVIRONMENTS = ("local", "dev", "test", "prod")
# Nothing leaves our own machines: no customer data is sent anywhere.
LOCAL_SERVICES = frozenset({"rules", "pymupdf", "keywords", "ollama"})
# The hyperparameter fields that name an outside service.
SERVICE_FIELDS = ("provider", "engine")


class UnsafeForProduction(SystemExit):
    """Raised when starting: the message is the reason, and the process exits with it."""


def environment(env: Mapping[str, str]) -> str:
    value = (env.get("HORIZON_ENV") or "local").strip().lower()
    if value not in ENVIRONMENTS:
        raise UnsafeForProduction(f"HORIZON_ENV must be one of {', '.join(ENVIRONMENTS)}, got {value!r}")
    return value


def services_in(cfg: Any) -> set[str]:
    """Every provider/engine named in the hyperparameters (nested dataclasses)."""
    found: set[str] = set()
    if dataclasses.is_dataclass(cfg) and not isinstance(cfg, type):
        for f in dataclasses.fields(cfg):
            value = getattr(cfg, f.name)
            if f.name in SERVICE_FIELDS and isinstance(value, str) and value:
                found.add(value.strip().lower())
            else:
                found |= services_in(value)
    return found


def approved(env: Mapping[str, str]) -> set[str]:
    named = {s.strip().lower() for s in (env.get("APPROVED_SERVICES") or "").split(",") if s.strip()}
    return set(LOCAL_SERVICES) | named


def problems(env: Mapping[str, str], *, demo_mode: bool = False, database_url: str | None = None,
             services: Iterable[str] = (), local_mailbox: bool = False) -> list[str]:
    """What is not allowed in production, as sentences (empty: all is well)."""
    found = []
    if demo_mode:
        found.append("DEMO_MODE is on: Horizon's demo controls could reset or pause real work")
    if database_url is not None and not database_url.startswith("postgresql"):
        found.append("DATABASE_URL is not PostgreSQL: the data would be lost when the container restarts")
    if local_mailbox:
        found.append("the mail comes from a local folder of test mails (LOCAL_MAILBOX_DIR), not the real mailbox")
    allowed = approved(env)
    for service in sorted(set(services) - allowed):
        found.append(f"{service!r} sees the documents but is not in APPROVED_SERVICES "
                     "(add it only once it has an agreement for customer data)")
    return found


def refuse_unsafe(env: Mapping[str, str], **checks: Any) -> str:
    """Call when starting. Returns the environment; in prod, stops on any problem."""
    where = environment(env)
    if where == "prod":
        found = problems(env, **checks)
        if found:
            raise UnsafeForProduction("Refusing to start with HORIZON_ENV=prod:\n  - " + "\n  - ".join(found))
    return where
