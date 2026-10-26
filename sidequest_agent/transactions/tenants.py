"""slug -> organization id, looked up on demand.

The services share one mapping object. A plain dict loaded at startup would not know about a clinic onboarded later, so
this one asks the database when it meets an unknown slug (and remembers the answer). Slugs only ever come from trusted
code (a signed-in session's clinic, configuration), never from a request field.
"""
from shared.retainiq_data import db


class TenantRegistry(dict):
    def __init__(self, dsn: str):
        super().__init__()
        self.dsn = str(dsn)
        self.refresh()

    def refresh(self) -> None:
        with db.read(self.dsn) as c:
            rows = c.execute("SELECT slug, id FROM organizations").fetchall()
        self.clear()
        self.update(rows)

    def __missing__(self, slug):
        with db.read(self.dsn) as c:
            row = c.execute("SELECT id FROM organizations WHERE slug = ?", (slug,)).fetchone()
        if row is None:
            raise KeyError(slug)
        self[slug] = row[0]
        return row[0]

    def __contains__(self, slug) -> bool:
        if dict.__contains__(self, slug):
            return True
        try:
            self[slug]
            return True
        except KeyError:
            return False

    def get(self, slug, default=None):
        try:
            return self[slug]
        except KeyError:
            return default
