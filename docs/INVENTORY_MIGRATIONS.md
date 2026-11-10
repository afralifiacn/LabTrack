# Inventory Database Migrations

Alembic is the only supported schema-version mechanism. Application startup does not run migrations, and the read-only preflight never changes schema or data.

## Fresh Database

For a new SQLite database, explicitly run the migrations before starting the application:

```sh
./.venv/bin/python -m alembic -x database_url=sqlite:///./labtrack-demo.db upgrade head
```

The seeder can initialize a target only when it contains no user schema objects. It refuses to stamp, migrate, reset, or overwrite an existing unversioned database.

## Existing Pre-Alembic Database

Do not use the protected development database as a test target. Before adopting any existing database, retain an external backup and run the read-only check against an explicitly selected SQLite file:

```sh
./.venv/bin/python scripts/preflight_inventory_migration.py --database-url sqlite:///path/to/existing-labtrack.sqlite
```

Preflight must pass before continuing. It compares the existing schema with the frozen pre-Sprint-3C baseline and checks foreign keys, required inventory values, enum values, quantity/threshold validity, expiration dates, and collisions under the approved normalization rules. It does not alter the database.

Only after a successful preflight may an operator explicitly adopt the baseline and upgrade:

```sh
./.venv/bin/python -m alembic -x database_url=sqlite:///path/to/existing-labtrack.sqlite stamp 0001_pre_alembic_baseline
./.venv/bin/python -m alembic -x database_url=sqlite:///path/to/existing-labtrack.sqlite upgrade head
```

Never stamp an existing database directly to `head`. A failed preflight requires manual resolution of reported schema/data conflicts followed by another preflight; the utility does not repair data.

## Revisions

- `0001_pre_alembic_baseline` creates the frozen nine-table pre-Sprint-3C schema defined in `migrations/legacy_schema.py`. It does not use current ORM metadata.
- `0002_sprint3c_inventory` adds normalized inventory keys, archive metadata, nonnegative quantity/threshold and archival consistency constraints, and the immutable `inventory_audits` table.

Future inventory services must use `normalize_asset_code` and `normalize_inventory_text` from `app/models/normalization.py` when handling identifiers. ORM mapper events also synchronize keys on ordinary object inserts and updates, but bulk SQL/Core updates bypass those events; inventory services must not use bulk updates for these display fields. SQLite constraints enforce key uniqueness and basic value shape, not full Unicode NFKC/casefold equivalence.

Downgrade tests use in-memory SQLite only. Downgrading to `0001_pre_alembic_baseline` removes Sprint 3C structures and is potentially destructive. Downgrading to `base` removes the original schema and its data. Such downgrades are appropriate only for disposable databases or controlled recovery procedures after a verified backup. Revision 0002 refuses downgrade when audit rows or archived records exist because doing so would discard history.