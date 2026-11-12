# LabTrack

**Laboratory Equipment & Reagent Management System**

LabTrack is a web-based laboratory management platform designed to support teaching and research laboratory operations across multiple laboratories within one university.

## Project Overview

LabTrack aims to centralize laboratory resource management, including:

- Laboratory equipment inventory
- Reagent inventory and expiration monitoring
- Equipment reservations and scheduling
- Equipment incident reporting
- Repair and replacement tracking

## Target Users

- University Administrator
- Laboratory Assistant
- Student
- Researcher

## Laboratory Coverage

The initial prototype represents six laboratory units at the Faculty of Pharmacy, Universitas Indonesia.

## Project Status

Sprints 1–4 and Phase 0 — Preview Polish are complete. Sprint 3 — Core Inventory — delivered the read-only equipment and reagent catalogs, database/migration foundation, inventory management services, and catalog management UI. Phase 0 completed the preview polish work for catalog filters, database-backed navigation identity, CSRF-protected logout, and status synchronization. Sprint 4 — Reservations — delivered booking submission and validation, WIB date/time input and display with UTC storage, role-scoped reservation visibility, the Laboran review queue with manual rejection, atomic approval with automatic rejection of overlapping pending reservations, and owner cancellation of pending reservations. Reservation authorization, CSRF, and concurrency behavior are covered by regression tests. Sprint 5 — Incident Management is the next planned feature.

## Implementation Roadmap

- **Sprint 1: Project Foundation, Database Models & Cleanup, and Database Seeder** — complete (subdivisions 1A-1C).
- **Sprint 2: Authentication & Authorization** — complete (internal subdivisions 2A-2D).
- **Sprint 3: Core Inventory** — complete (3A, 3B, and 3C-1 through 3C-3).
- **Phase 0 — Preview Polish** — complete: catalog filter normalization, shared database-backed navigation identity and logout, and status/documentation synchronization.
- **Sprint 4: Reservations** — complete: booking submission and validation, WIB input/display with UTC storage, role-scoped visibility, Laboran review with manual rejection, atomic approval with automatic rejection of overlapping pending requests, owner cancellation, and authorization/CSRF/concurrency regression coverage.
- **Sprint 5: Incident Management**, including repair/replacement proposals and approval workflows — planned.
- **Sprint 6: Role Dashboards, Verification & Demo Polish** — scope defined in the technical plan.

## Technology

- Backend: Python 3.11+ (FastAPI)
- Frontend: Jinja2 SSR, Tailwind CSS, Alpine.js
- Database: SQLite with SQLAlchemy 2.0 ORM
- Development environment: Google Antigravity
- Source code repository: GitHub

## Demo Database

The demo seeder requires an explicit SQLite URL and the `LABTRACK_DEMO_PASSWORD` environment variable. Set the password in the process environment; do not pass it as a command-line argument or commit it. Reagent expiry examples use a fixed dataset reference date so reruns remain deterministic. For example, from the project root:

```sh
./.venv/bin/python seed_data.py --database-url 'sqlite:///./labtrack-demo.db'
```

The seeder refuses the protected `labtrack.db` filename, initializes a truly empty target through Alembic, and never resets or overwrites existing records. To initialize explicitly before running the application, apply the schema first:

```sh
./.venv/bin/python -m alembic -x database_url=sqlite:///./labtrack-demo.db upgrade head
```

Existing pre-Alembic databases require the read-only migration preflight and an explicit baseline stamp before upgrading. The seeder never stamps or upgrades an existing unversioned database. See [the migration guide](docs/INVENTORY_MIGRATIONS.md) before adopting one. Generated SQLite files are ignored by Git.

To run the application against the same seeded demo database, configure `DATABASE_URL` in the process environment:

```sh
DATABASE_URL='sqlite:///./labtrack-demo.db' uvicorn main:app --reload
```

## Documentation

Comprehensive project documentation is available in the `docs/` directory:
- [Product Requirements Document (PRD)](docs/PRD.md)
- [Technical Architecture & Implementation Plan](docs/TECHNICAL_PLAN.md)

## Disclaimer

This project is an academic prototype. It uses fictional inventory data and does not represent actual laboratory stock or official university management systems.
