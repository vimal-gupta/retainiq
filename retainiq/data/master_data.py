"""Treatment master data: categories, master treatments, each clinic's own list, and the episode -> treatment reference.

Tables live in the base schema (retainiq_schema.sql):
  treatment_categories   MASTER categories (dental, dermatology, ...)
  master_treatments      MASTER treatments of a category
  clinic_settings        a clinic's category
  clinic_treatments      a clinic's own list; master_treatment_id links an entry to master data (NULL = custom / in use)
  treatment_episodes.clinic_treatment_id   the episode's treatment (the name columns are only a snapshot)

Master data comes from a reviewed seed file (treatment_master.json) through an idempotent loader. A new master
treatment is offered to every clinic of its category (active) and a clinic can retire it; a reload never undoes a
retirement and never deletes. Everything here takes a plain connection (retainiq.data.db), so the dataset generator
and the app share one implementation.
"""
import hashlib
import json
import re
import uuid
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SEED_PATH = Path(__file__).parent / "treatment_master.json"
SCHEMA_PATH = Path(__file__).parent / "retainiq_schema.sql"
FALLBACK_CATEGORY = "general"
KEY_RE = re.compile(r"^[a-z][a-z_]{1,30}$")
NAME_MIN, NAME_MAX = 2, 60
DEFAULT_TREATMENT = "Consultation"      # used when a new episode is created without a chosen treatment


class AlreadyExists(ValueError):
    """The thing being created is already there (maps to HTTP 409)."""


def norm(name: str | None) -> str:
    return " ".join((name or "").split())


# ---- seed file ----------------------------------------------------------------------------------------------
def load_seed(path: Path | str | None = None) -> dict:
    data = json.loads(Path(path or SEED_PATH).read_text(encoding="utf-8"))
    validate_seed(data)
    return data


def validate_seed(data: dict) -> None:
    cats = data.get("categories")
    if not isinstance(cats, list) or not cats:
        raise ValueError("seed needs a non-empty 'categories' list")
    keys = set()
    for cat in cats:
        key, label = cat.get("key", ""), (cat.get("label") or "").strip()
        if not KEY_RE.match(key) or key in keys:
            raise ValueError(f"bad or duplicate category key: {key!r}")
        if not label:
            raise ValueError(f"category {key!r} needs a label")
        keys.add(key)
        seen = set()
        for name in cat.get("treatments", []):
            n = norm(str(name))
            if not NAME_MIN <= len(n) <= NAME_MAX or n.lower() in seen:
                raise ValueError(f"bad or duplicate treatment in {key!r}: {name!r}")
            seen.add(n.lower())
    if FALLBACK_CATEGORY not in keys:
        raise ValueError(f"seed must define the fallback category {FALLBACK_CATEGORY!r}")
    for slug, key in (data.get("clinic_categories") or {}).items():
        if key not in keys:
            raise ValueError(f"clinic {slug!r} uses unknown category {key!r}")


# ---- schema ----------------------------------------------------------------------------------------------------------
def schema_fingerprint() -> str:
    from retainiq.data.platform_views import PLATFORM_VIEWS
    from retainiq.data.views import VIEWS
    h = hashlib.sha256(SCHEMA_PATH.read_text().encode())
    for name, spec in {**VIEWS, **PLATFORM_VIEWS}.items():
        h.update(name.encode())
        h.update(spec["sql"].encode())
    return h.hexdigest()


def apply_schema(c, master: dict | None = None) -> None:
    """Bring a database up to the current schema (tables, functions, triggers, roles, views). Safe to run repeatedly, and
    cheap when nothing changed: a fingerprint of the schema and views is stored, and DDL only runs when it differs (the
    view re-creation briefly locks the views, which is not something every start should do). Serialised with an advisory
    lock so several app instances starting together do not race."""
    from retainiq.data.platform_views import install_platform_views
    from retainiq.data.views import install_views
    want = schema_fingerprint()
    c.execute("SELECT pg_advisory_lock(?)", (7_410_001,))
    try:
        have = None
        if c.execute("SELECT to_regclass('public.rq_meta')").fetchone()[0] is not None:
            row = c.execute("SELECT value FROM rq_meta WHERE key = 'schema_fingerprint'").fetchone()
            have = row[0] if row else None
        if have == want:
            return
        c.execute(SCHEMA_PATH.read_text())          # every statement is idempotent
        install_views(c)
        install_platform_views(c)
        c.execute("INSERT INTO rq_meta (key, value) VALUES ('schema_fingerprint', ?) "
                  "ON CONFLICT (key) DO UPDATE SET value = excluded.value", (want,))
    finally:
        c.execute("SELECT pg_advisory_unlock(?)", (7_410_001,))


# ---- loading / syncing -----------------------------------------------------------------------------------------
def load_master(c, data: dict) -> None:
    """Idempotent upsert of master data. Never resurrects what an admin retired and never deletes."""
    for cat in data["categories"]:
        c.execute("INSERT INTO treatment_categories (key, label) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET label = excluded.label",
                  (cat["key"], cat["label"].strip()))
        for i, name in enumerate(cat.get("treatments", [])):
            c.execute("INSERT INTO master_treatments (category, name, sort_order) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                      (cat["key"], norm(str(name)), i))


def link_existing(c, org: str) -> None:
    """Attach clinic entries that share a name with a master treatment of the clinic's category."""
    c.execute("UPDATE clinic_treatments SET master_treatment_id = ("
              "  SELECT m.id FROM master_treatments m JOIN clinic_settings s ON s.category = m.category "
              "  WHERE s.organization_id = clinic_treatments.organization_id AND m.name = clinic_treatments.name) "
              "WHERE organization_id = ? AND master_treatment_id IS NULL", (org,))


def sync_clinic(c, org: str) -> None:
    """Offer the clinic every active master treatment of its category. Existing rows (even retired ones) are left alone."""
    for mid, name in c.execute("SELECT m.id, m.name FROM master_treatments m JOIN clinic_settings s ON s.category = m.category "
                               "WHERE s.organization_id = ? AND m.active = 1 ORDER BY m.sort_order", (org,)).fetchall():
        c.execute("INSERT INTO clinic_treatments (organization_id, name, source, master_treatment_id) VALUES (?, ?, 'default', ?) ON CONFLICT DO NOTHING",
                  (org, name, mid))
    link_existing(c, org)


def ensure_clinic(c, slug: str, org: str, master: dict) -> None:
    category = (master.get("clinic_categories") or {}).get(slug, FALLBACK_CATEGORY)
    c.execute("INSERT INTO clinic_settings (organization_id, category) VALUES (?, ?) ON CONFLICT DO NOTHING", (org, category))
    sync_clinic(c, org)


def seed_existing_types(c, org: str) -> None:
    """Treatments already used by a clinic's episodes become entries of its list ('existing') if the clinic lacks them."""
    for (name,) in c.execute("SELECT DISTINCT treatment_type FROM treatment_episodes WHERE organization_id = ? "
                             "AND clinic_treatment_id IS NULL AND treatment_type IS NOT NULL AND TRIM(treatment_type) != ''", (org,)).fetchall():
        c.execute("INSERT INTO clinic_treatments (organization_id, name, source) VALUES (?, ?, 'existing') ON CONFLICT DO NOTHING", (org, norm(name)))
    link_existing(c, org)


def backfill_episodes(c, org: str) -> int:
    """Point episodes at their clinic_treatments entry by name (snapshot text). Unmatched ones stay NULL."""
    n = c.execute("SELECT COUNT(*) FROM treatment_episodes e WHERE e.organization_id = ? AND e.clinic_treatment_id IS NULL AND EXISTS ("
                  "SELECT 1 FROM clinic_treatments t WHERE t.organization_id = e.organization_id AND t.name = TRIM(COALESCE(e.treatment_type, e.title))::citext)",
                  (org,)).fetchone()[0]
    if n:
        # the touch trigger would stamp updated_at on every backfilled row; this is a maintenance change, not an edit
        with c.transaction():
            c.execute("SELECT set_config('rq.skip_touch', '1', true)")
            c.execute("UPDATE treatment_episodes SET clinic_treatment_id = (SELECT t.id FROM clinic_treatments t WHERE t.organization_id = "
                      "treatment_episodes.organization_id AND t.name = TRIM(COALESCE(treatment_episodes.treatment_type, treatment_episodes.title))::citext) "
                      "WHERE organization_id = ? AND clinic_treatment_id IS NULL AND EXISTS (SELECT 1 FROM clinic_treatments t "
                      "WHERE t.organization_id = treatment_episodes.organization_id AND t.name = TRIM(COALESCE(treatment_episodes.treatment_type, treatment_episodes.title))::citext)",
                      (org,))
    return n


def ensure(c, tenants: dict[str, str], master: dict | None = None) -> None:
    """Migrate, load master data and bring every tenant up to date. Safe on every start."""
    master = master or load_seed()
    apply_schema(c, master)
    load_master(c, master)
    for slug, org in tenants.items():
        ensure_clinic(c, slug, org, master)
        seed_existing_types(c, org)
        backfill_episodes(c, org)


# ---- reads --------------------------------------------------------------------------------------------------------
def get(c, org: str) -> dict:
    row = c.execute("SELECT s.category, COALESCE(k.label, s.category) FROM clinic_settings s "
                    "LEFT JOIN treatment_categories k ON k.key = s.category WHERE s.organization_id = ?", (org,)).fetchone()
    category, label = row if row else (FALLBACK_CATEGORY, "General")
    items = [{"id": i, "name": n, "active": bool(a), "source": "standard" if m is not None else s, "from_master": m is not None}
             for i, n, a, s, m in c.execute("SELECT id, name, active, source, master_treatment_id FROM clinic_treatments "
                                            "WHERE organization_id = ? ORDER BY active DESC, lower(name)", (org,))]
    return {"category": category, "label": label, "treatments": items}


def resolve(c, org: str, treatment_id: int | None = None, name: str | None = None, *, active_only: bool = True) -> dict | None:
    """The clinic's list entry for an id or a name (case/space-insensitive): {id, name, master_treatment_id} or None."""
    extra = " AND active = 1" if active_only else ""
    if treatment_id is not None:
        row = c.execute("SELECT id, name, master_treatment_id FROM clinic_treatments WHERE organization_id = ? AND id = ?" + extra,
                        (org, treatment_id)).fetchone()
    else:
        n = norm(name)
        row = c.execute("SELECT id, name, master_treatment_id FROM clinic_treatments WHERE organization_id = ? AND name = ?" + extra,
                        (org, n)).fetchone() if n else None
    return {"id": row[0], "name": row[1], "master_treatment_id": row[2]} if row else None


def default_entry(c, org: str) -> dict | None:
    return resolve(c, org, name=DEFAULT_TREATMENT)


# ---- platform operations ----------------------------------------------------------------------------------------------
def _category_exists(c, category: str) -> bool:
    return c.execute("SELECT 1 FROM treatment_categories WHERE key = ?", (category,)).fetchone() is not None


def add_category(c, key: str, label: str) -> None:
    label = norm(label)
    if not KEY_RE.match(key or ""):
        raise ValueError("category key must be lowercase letters and underscores, 2-31 characters")
    if not 2 <= len(label) <= 40:
        raise ValueError("category label must be 2-40 characters")
    if _category_exists(c, key):
        raise AlreadyExists(f"category {key!r} already exists")
    c.execute("INSERT INTO treatment_categories (key, label) VALUES (?, ?)", (key, label))


def add_master(c, category: str, name: str) -> int:
    """Add (or reactivate) a master treatment and offer it to every clinic of the category. Returns clinics updated."""
    name = norm(name)
    if not _category_exists(c, category):
        raise ValueError(f"unknown category {category!r}")
    if not NAME_MIN <= len(name) <= NAME_MAX:
        raise ValueError(f"treatment name must be {NAME_MIN}-{NAME_MAX} characters")
    row = c.execute("SELECT id FROM master_treatments WHERE category = ? AND name = ?", (category, name)).fetchone()
    if row:
        c.execute("UPDATE master_treatments SET active = 1 WHERE id = ?", (row[0],))
    else:
        (top,) = c.execute("SELECT COALESCE(MAX(sort_order), -1) FROM master_treatments WHERE category = ?", (category,)).fetchone()
        c.execute("INSERT INTO master_treatments (category, name, sort_order) VALUES (?, ?, ?)", (category, name, top + 1))
    orgs = [r[0] for r in c.execute("SELECT organization_id FROM clinic_settings WHERE category = ?", (category,))]
    for org in orgs:
        sync_clinic(c, org)
    return len(orgs)


def retire_master(c, category: str, name: str) -> bool:
    """Stop offering a master treatment to new clinics. Clinics' own entries are untouched: they decide for themselves."""
    return c.execute("UPDATE master_treatments SET active = 0 WHERE category = ? AND name = ? AND active = 1",
                     (category, norm(name))).rowcount > 0


def rename_master(c, category: str, old: str, new: str) -> dict:
    """Rename a master treatment and every clinic entry linked to it: one UPDATE each, because episodes reference ids.
    A clinic that already has a different entry with the new name is skipped (and reported)."""
    old, new = norm(old), norm(new)
    if not NAME_MIN <= len(new) <= NAME_MAX:
        raise ValueError(f"treatment name must be {NAME_MIN}-{NAME_MAX} characters")
    row = c.execute("SELECT id, name FROM master_treatments WHERE category = ? AND name = ?", (category, old)).fetchone()
    if not row:
        raise ValueError(f"no master treatment {old!r} in category {category!r}")
    mid = row[0]
    clash = c.execute("SELECT id FROM master_treatments WHERE category = ? AND name = ? AND id != ?", (category, new, mid)).fetchone()
    if clash:
        raise AlreadyExists(f"{new!r} already exists in {category!r}")
    c.execute("UPDATE master_treatments SET name = ? WHERE id = ?", (new, mid))
    updated = skipped = 0
    for tid, org in c.execute("SELECT id, organization_id FROM clinic_treatments WHERE master_treatment_id = ?", (mid,)).fetchall():
        if c.execute("SELECT 1 FROM clinic_treatments WHERE organization_id = ? AND name = ? AND id != ?", (org, new, tid)).fetchone():
            skipped += 1
        else:
            c.execute("UPDATE clinic_treatments SET name = ? WHERE id = ?", (new, tid))
            updated += 1
    return {"from": row[1], "to": new, "clinics_updated": updated, "clinics_skipped": skipped}


SLUG_RE = re.compile(r"^[a-z][a-z0-9-]{2,39}$")


def create_clinic(c, slug: str, name: str, category: str, *, timezone: str = "Asia/Kolkata", currency: str = "INR") -> str:
    """Onboard a clinic: the organization, its category, and its treatment list (the category's master treatments).
    Returns the new organization id. Runs inside the caller's transaction, so a failure leaves nothing behind."""
    slug, name = (slug or "").strip().lower(), norm(name)
    if not SLUG_RE.match(slug):
        raise ValueError("clinic slug must be 3-40 characters: lowercase letters, digits and hyphens, starting with a letter")
    if not 2 <= len(name) <= 100:
        raise ValueError("clinic name must be 2-100 characters")
    if not re.fullmatch(r"[A-Z]{3}", currency or ""):
        raise ValueError("currency must be a three-letter code such as INR")
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        raise ValueError(f"unknown timezone {timezone!r}") from None
    if not _category_exists(c, category):
        raise ValueError(f"unknown category {category!r}")
    if c.execute("SELECT 1 FROM organizations WHERE slug = ?", (slug,)).fetchone():
        raise AlreadyExists(f"a clinic with the slug {slug!r} already exists")
    org = str(uuid.uuid4())
    c.execute("INSERT INTO organizations (id, name, slug, timezone, currency_code) VALUES (?, ?, ?, ?, ?)", (org, name, slug, timezone, currency))
    c.execute("INSERT INTO clinic_settings (organization_id, category) VALUES (?, ?)", (org, category))
    sync_clinic(c, org)
    return org


def set_category(c, org: str, category: str) -> None:
    if not _category_exists(c, category):
        raise ValueError(f"unknown category {category!r}")
    c.execute("INSERT INTO clinic_settings (organization_id, category) VALUES (?, ?) "
              "ON CONFLICT(organization_id) DO UPDATE SET category = excluded.category", (org, category))
    sync_clinic(c, org)    # the new category's treatments are added; entries from the old one stay (clinic can retire them)


def overview(c) -> dict:
    """Master data and clinic metadata for the admin console. No patient or visit data."""
    cats = []
    for key, label in c.execute("SELECT key, label FROM treatment_categories ORDER BY label"):
        cats.append({"key": key, "label": label,
                     "clinics": c.execute("SELECT COUNT(*) FROM clinic_settings WHERE category = ?", (key,)).fetchone()[0],
                     "treatments": [{"name": n, "active": bool(a)} for n, a in c.execute(
                         "SELECT name, active FROM master_treatments WHERE category = ? ORDER BY active DESC, sort_order, name", (key,))]})
    clinics = [{"slug": slug, "name": name, "category": category, "active_treatments": active}
               for slug, name, category, active in c.execute(
                   "SELECT o.slug, o.name, s.category, (SELECT COUNT(*) FROM clinic_treatments t "
                   "WHERE t.organization_id = o.id AND t.active = 1) FROM organizations o "
                   "JOIN clinic_settings s ON s.organization_id = o.id ORDER BY o.name")]
    return {"categories": cats, "clinics": clinics}
