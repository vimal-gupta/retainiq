"""Treatment catalog access for the app.

The master data model and its operations live in shared/retainiq_data/master_data.py (the dataset generator uses the
same code). This module re-exports them and adds the platform-level audit trail, which is app-specific and keeps its
own table (agent_platform_audit, defined in the base schema).
"""
import json
import time
import uuid

from shared.retainiq_data.master_data import (  # noqa: F401  (re-exported)
    DEFAULT_TREATMENT, FALLBACK_CATEGORY, KEY_RE, NAME_MAX, NAME_MIN, SEED_PATH, SLUG_RE, AlreadyExists, add_category, add_master,
    create_clinic, default_entry, get, link_existing, load_master, load_seed, norm, overview, rename_master, resolve, retire_master,
    set_category, sync_clinic, validate_seed,
)
from shared.retainiq_data import master_data

def ensure(c, tenants: dict[str, str], master: dict | None = None) -> None:
    """Apply the schema, load master data and sync every tenant."""
    master_data.ensure(c, tenants, master)


def record_platform_audit(c, actor: str, action: str, target: str, detail: dict | None = None) -> None:
    """Platform-level trail for master-data changes (the clinic audit log is per clinic, these are not)."""
    c.execute("INSERT INTO agent_platform_audit (id, actor, action, target, detail_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
              (str(uuid.uuid4()), actor, action, target, json.dumps(detail) if detail else None, time.time()))


def canonical(c, org: str, raw: str | None, *, active_only: bool = True) -> str | None:
    """The catalog's spelling of `raw` (case/space-insensitive), or None if the clinic has no such treatment."""
    entry = resolve(c, org, name=raw, active_only=active_only)
    return entry["name"] if entry else None
