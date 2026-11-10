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

Technical planning and requirements definition are complete and approved. The project is prepared for implementation beginning with Sprint 1.

## Technology

- Backend: Python 3.11+ (FastAPI)
- Frontend: Jinja2 SSR, Tailwind CSS, Alpine.js
- Database: SQLite with SQLAlchemy 2.0 ORM
- Development environment: Google Antigravity
- Source code repository: GitHub

## Demo Database

The demo seeder requires an explicit SQLite URL and the `LABTRACK_DEMO_PASSWORD` environment variable. Set the password in the process environment; do not pass it as a command-line argument or commit it. Reagent expiry examples use a fixed dataset reference date so reruns remain deterministic. For example, from the project root:

```sh
python seed_data.py --database-url 'sqlite:///./labtrack-demo.db'
```

The seeder refuses the protected `labtrack.db` filename, creates tables only for an empty database, and never resets or overwrites existing records. Generated SQLite files are ignored by Git.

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
