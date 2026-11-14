# LabTrack

**Laboratory Equipment & Reagent Management System**

LabTrack is a web-based laboratory management platform designed to support teaching and research laboratory operations across multiple laboratories within one university.

## Screenshots

| Home page | Laboran dashboard |
| --- | --- |
| ![Home page](docs/screenshots/01-home.png) | ![Laboran dashboard](docs/screenshots/04-dashboard-laboran.png) |
| **Equipment catalog** | **Repair proposal decision** |
| ![Equipment catalog](docs/screenshots/06-equipment-catalog.png) | ![Repair proposal awaiting the Administrator's decision](docs/screenshots/13-repair-proposal-decision.png) |

See the full **[visual walkthrough](docs/WALKTHROUGH.md)** for every role and workflow, no installation needed.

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

Sprints 1–6 and Phase 0 — Preview Polish are complete. Sprint 3 — Core Inventory — delivered the read-only equipment and reagent catalogs, database/migration foundation, inventory management services, and catalog management UI. Phase 0 completed the preview polish work for catalog filters, database-backed navigation identity, CSRF-protected logout, and status synchronization. Sprint 4 — Reservations — delivered booking submission and validation, WIB date/time input and display with UTC storage, role-scoped reservation visibility, the Laboran review queue with manual rejection, atomic approval with automatic rejection of overlapping pending reservations, and owner cancellation of pending reservations. Reservation authorization, CSRF, and concurrency behavior are covered by regression tests. Sprint 5 — Incident Management — delivered blame-free incident reporting, precautionary equipment restriction, Laboran assessment and manual restriction, repair/replacement proposals with separate Admin funding decisions, and repair completion. Sprint 6 — Role Dashboards, Verification & Demo Polish — delivered role-tailored dashboards (now at `/dashboard`, with the public Home page at `/`), the Admin-only confirmed demo reset, and end-to-end lifecycle tests. All six planned sprints are complete.

## Implementation Roadmap

- **Sprint 1: Project Foundation, Database Models & Cleanup, and Database Seeder** — complete (subdivisions 1A-1C).
- **Sprint 2: Authentication & Authorization** — complete (internal subdivisions 2A-2D).
- **Sprint 3: Core Inventory** — complete (3A, 3B, and 3C-1 through 3C-3).
- **Phase 0 — Preview Polish** — complete: catalog filter normalization, shared database-backed navigation identity and logout, and status/documentation synchronization.
- **Sprint 4: Reservations** — complete: booking submission and validation, WIB input/display with UTC storage, role-scoped visibility, Laboran review with manual rejection, atomic approval with automatic rejection of overlapping pending requests, owner cancellation, and authorization/CSRF/concurrency regression coverage.
- **Sprint 5: Incident Management** — complete: blame-free reporting, automatic precautionary status, Laboran assessment and restriction, repair/replacement proposals, Admin approval with independent funding decisions, and repair completion.
- **Sprint 6: Role Dashboards, Verification & Demo Polish** — complete: Admin, Laboran, and Student/Researcher dashboards, the gated Admin demo reset, and end-to-end lifecycle tests.

## Technology

- Backend: Python 3.11+ (FastAPI)
- Frontend: Jinja2 SSR, Tailwind CSS, Alpine.js
- Database: SQLite with SQLAlchemy 2.0 ORM
- Development environment: Google Antigravity
- Source code repository: GitHub

## Quick Start (Run Locally)

These steps take a fresh clone to a running, seeded demo on your own computer. You need **Python 3.11+** and **Git**.

### 1. Clone and install

```sh
git clone https://github.com/afralifiacn/LabTrack.git
cd LabTrack
python3 -m venv .venv
```

Activate the virtual environment and install dependencies:

| macOS / Linux | Windows (PowerShell) |
| --- | --- |
| `source .venv/bin/activate` | `.venv\Scripts\Activate.ps1` |

```sh
pip install -r requirements.txt
```

### 2. Create your `.env`

Copy the example file (`cp .env.example .env` on macOS/Linux, `copy .env.example .env` on Windows), then edit these lines in `.env`:

```ini
DATABASE_URL="sqlite:///./labtrack-demo.db"
SECRET_KEY="<paste a random key here>"
LOCAL_HTTP_DEVELOPMENT=true
DEMO_LOGIN_ENABLED=true
```

Generate the random key with:

```sh
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

- `SECRET_KEY` must be your own random value; the placeholder in `.env.example` is rejected on startup.
- `LOCAL_HTTP_DEVELOPMENT=true` lets the login session work over plain `http://127.0.0.1` (keep `ENVIRONMENT="development"` and `HOST="127.0.0.1"`).
- `DEMO_LOGIN_ENABLED=true` adds one-click demo account buttons to the login page.

### 3. Seed the demo database

Choose any password for the demo accounts and pass it through the `LABTRACK_DEMO_PASSWORD` environment variable:

| macOS / Linux | Windows (PowerShell) |
| --- | --- |
| `LABTRACK_DEMO_PASSWORD='choose-a-password' python seed_data.py --database-url 'sqlite:///./labtrack-demo.db'` | `$env:LABTRACK_DEMO_PASSWORD='choose-a-password'; python seed_data.py --database-url 'sqlite:///./labtrack-demo.db'` |

### 4. Run the app

```sh
python main.py
```

Open <http://127.0.0.1:8000> and sign in, either with the **Demo Login** buttons or with one of these accounts and the password you chose in step 3:

| Role | Email |
| --- | --- |
| Administrator | `admin@ui.ac.id` |
| Laboratory Assistant (Laboran) | `laboran@ui.ac.id` |
| Student | `student@ui.ac.id` |
| Researcher | `researcher@ui.ac.id` |

Stop the server with `Ctrl+C`. To run the automated tests: `pip install pytest` then `python -m pytest`.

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

### Resetting Demo Data

Administrators can restore a disposable demo database to its seed state from **Dashboard → Demo reset** (`/admin/reset-demo-data`) by typing `RESET` in the confirmation dialog. It is off by default and only works when all of these hold:

- `DEMO_RESET_ENABLED=true` and `ENVIRONMENT` is `development` or `demo`;
- `DATABASE_URL` points at a SQLite file other than the protected `labtrack.db`;
- the four seeded demo accounts exist.

```sh
ENVIRONMENT=demo DEMO_RESET_ENABLED=true DEMO_LOGIN_ENABLED=true \
  DATABASE_URL='sqlite:///./labtrack-demo.db' uvicorn main:app --reload
```

The reset deletes all reservations, incidents, proposals, and inventory audit history, restores the seeded laboratories, equipment, and reagents, and keeps the demo accounts' passwords.

## Documentation

Comprehensive project documentation is available in the `docs/` directory:
- [Product Requirements Document (PRD)](docs/PRD.md)
- [Technical Architecture & Implementation Plan](docs/TECHNICAL_PLAN.md)
- [Visual Walkthrough (screenshots)](docs/WALKTHROUGH.md)

## Disclaimer

This project is an academic prototype. It uses fictional inventory data and does not represent actual laboratory stock or official university management systems.
