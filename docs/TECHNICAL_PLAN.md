# LabTrack — Technical Architecture & Implementation Plan

**Version:** 1.2  
**Date:** November 14, 2026  
**Status:** MVP Implemented (Sprints 1–6 complete)  
**Project:** LabTrack — Laboratory Equipment & Reagent Management System  
**Institution:** Faculty of Pharmacy, Universitas Indonesia (FFUI)  
**Academic Context:** AI Farmasi (Semester 5) Academic Prototype  

---

## 1. Project Overview & Context

LabTrack is a centralized web-based laboratory management platform designed for the Faculty of Pharmacy, Universitas Indonesia (FFUI). It unifies laboratory equipment inventories, reagent monitoring, timeslot-based equipment reservations, incident reporting, and repair/replacement proposal workflows across six specialized laboratory units.

### 1.1 Academic Prototype Constraints
- **Fictional Data**: All laboratory equipment, reagent batches, and incident records utilize fictional sample data representing realistic pharmaceutical instrumentation and chemicals.
- **Simulated Governance**: Financial approvals, repair decisions, and responsibility determinations simulate administrative workflows for demonstration purposes and do not interface with live university procurement, accounting, or SSO infrastructure.
- **Participating Laboratory Units (FFUI)**:
  1. Laboratorium Farmakologi – Farmasi Klinik
  2. Laboratorium Farmasetika dan Teknologi Farmasi
  3. Laboratorium Farmasi Klinis dan Farmasi Sosial
  4. Laboratorium Kimia Farmasi-Medisinal dan Bioanalisis
  5. Laboratorium Mikrobiologi dan Bioteknologi Farmasi
  6. Laboratorium Fitokimia dan Farmakognosi

---

## 2. Technical Architecture & Technology Stack

LabTrack is implemented as a **unified, server-side rendered (SSR) web application** in Python. It avoids decoupled client-server micro-architectures (such as separate React frontends) to eliminate CORS overhead, client-side state synchronization issues, and dual-server orchestration, maintaining an approachable codebase suitable for an individual university project.

```mermaid
flowchart TD
    Client["Browser (HTML5, Tailwind CSS, Alpine.js)"]
    
    subgraph UnifiedApp ["Unified FastAPI Application (Python 3.11+)"]
        Router["Routers / Controllers<br/>(Auth, Labs, Equipment, Reagents, Reservations, Incidents)"]
        Service["Service Layer<br/>(Transactional Reservation Engine, Incident State Machine)"]
        Jinja["Jinja2 Template Engine<br/>(HTML SSR + Tailwind Components)"]
        ORM["SQLAlchemy ORM 2.0"]
    end
    
    Database[("SQLite Database<br/>(labtrack.db)")]
    
    Client -->|Form POST / Request GET| Router
    Router -->|Orchestrates| Service
    Service -->|Atomic Transactions| ORM
    ORM <-->|Read / Write| Database
    Service -->|Context Data| Jinja
    Jinja -->|Compiled HTML| Client
```

### 2.1 Technology Stack Specifications

| Layer | Technology | Version / Rationale |
| :--- | :--- | :--- |
| **Backend Framework** | **Python (FastAPI)** | Version 3.11+. High execution speed, native async support, strict data typing with Pydantic v2, and modular routing. |
| **View / Rendering** | **Jinja2** | Integrated server-side templating. Renders secure HTML with layout inheritance, macros, and dynamic components. |
| **Styling Framework** | **Tailwind CSS** | Modern utility-first CSS via CDN. Provides a responsive UI layout across mobile, tablet, and desktop screens without an npm build pipeline. |
| **Client Interactivity** | **Alpine.js** | Lightweight JavaScript micro-framework (~15kB) loaded via CDN. Drives interactive elements (modals, dropdowns, tab toggles, form helpers) directly within HTML markup. |
| **Database & ORM** | **SQLite 3 + SQLAlchemy 2.0 + Alembic** | Zero-configuration file database (`labtrack.db`). SQLAlchemy provides type-annotated declarative models and relational integrity; Alembic is the sole schema migration mechanism. |
| **Session & Security** | **Signed Cookies (`itsdangerous`) + Passlib (`bcrypt`) + CSRF** | Signed, HTTP-only session cookies storing only `user_id` and CSRF state. Passwords, password hashes, roles, and sensitive user data must never be stored in cookies. Session secret key must be loaded securely from environment variables (`SECRET_KEY`), never hardcoded in source code. State-changing forms protected against Cross-Site Request Forgery (CSRF). |

### 2.2 Security & Session Architecture
- **Session Cookie Safeguards**: Session cookies are signed with HMAC-SHA256 and configured with `HttpOnly=True`, `SameSite="Lax"`, and `Secure=True` in production. The current cookie payload contains only `user_id` and `csrf_token`; the current role is loaded from the database on each request. Roles, passwords, password hashes, and other profile information are not trusted or stored in the cookie.
- **Authorization Dependencies and Scope**: `get_current_user` validates the session user ID and loads the database user and role for each request. Central permission dependencies return `401` for missing or invalid identities and `403` for authenticated users without the requested permission. Resource queries apply database-backed laboratory and owner filters to both collections and individual records. Admin scope is faculty-wide; Laboran scope is limited to current `UserLaboratory` assignments; Students and Researchers receive cross-laboratory catalog visibility and owner-only reservation and incident visibility. Reservations derive laboratory scope through equipment; incidents require their laboratory to match the equipment laboratory; incident logs and repair proposals inherit their parent incident scope. Out-of-scope individual records return `404` where appropriate.
- **Demo Login**: Demo login is disabled by default and requires `DEMO_LOGIN_ENABLED=true`. It is allowed only in the explicitly permitted `development` or `demo` environment (after trimming and case normalization); `production` and every other environment reject it regardless of the flag. The login page offers Admin (`admin@ui.ac.id`, `ADMIN`), Laboran (`laboran@ui.ac.id`, `LAB_ASSISTANT`), Student (`student@ui.ac.id`, `STUDENT`), and Researcher (`researcher@ui.ac.id`, `RESEARCHER`) controls backed by a fixed server-side account-key allowlist. The handler validates CSRF, confirms the allowlisted account and expected role, then uses the normal session clearing and CSRF rotation flow. It never trusts client-supplied identity data and does not write to the database.
- **Stateless Logout Limitation**: Clearing the browser's session cookie does not revoke a copied authenticated cookie. A copy can remain usable until the eight-hour cookie lifetime expires; stronger revocation should be considered before protected routes are introduced.
- **Environment-Based Secret Management**: The application secret key (`SECRET_KEY`) is read from environment variables or a local `.env` file via `pydantic-settings`. The application enforces a startup check to prevent booting with missing or default dummy secrets in non-development modes.
- **CSRF Protection**: The `/login`, `/demo-login`, and `/logout` POST handlers validate the submitted CSRF token directly against the session, as do the reservation submission, approval, rejection, and cancellation POST handlers. CSRF validation is not global FastAPI middleware. Every future state-changing route (POST, PUT, or DELETE) must also validate the session CSRF token before processing the request.
- **Administrative Demo Reset Protection**: The reset endpoint (`POST /admin/reset-demo-data`) is strictly restricted to the `ADMIN` role and requires explicit confirmation (via a dedicated confirmation modal with a deliberate confirmation prompt). It may reset only disposable demonstration or test data, never real operational records; ordinary operational records must be retained, archived, or deactivated rather than hard-deleted.

### 2.3 Database Migration and Legacy Adoption
- Alembic is the sole schema-version authority. Application startup does not run migrations; deployment and local setup apply them explicitly.
- Revision `0001_pre_alembic_baseline` uses the frozen `migrations/legacy_schema.py` schema snapshot for the exact pre-Sprint-3C database. It must not import or derive from the current `Base.metadata`.
- Revision `0002_sprint3c_inventory` contains only Sprint 3C archival columns, normalized keys and constraints, and the inventory audit table/triggers. SQLite batch operations are enabled in Alembic.
- Fresh databases are initialized with `alembic upgrade head`. The seeder may invoke this only when its explicit target has no user schema objects; it does not migrate or stamp existing databases.
- Existing pre-Alembic databases first run `scripts/preflight_inventory_migration.py` using a read-only SQLite connection. The report checks baseline schema compatibility, foreign-key integrity, required values, enum values, finite nonnegative quantities/thresholds, valid dates, and normalized identifier collisions. It does not repair or stamp the database.
- Only after a successful preflight and an externally retained backup may an operator explicitly stamp revision `0001_pre_alembic_baseline`, then run `alembic upgrade head`. Existing databases are never automatically stamped, and must never be stamped directly to `head`.
- Migration upgrade/downgrade tests use in-memory SQLite. Downgrade refuses to discard inventory audit or archive history. Production downgrades that would discard Sprint 3C data are not supported.
- See `docs/INVENTORY_MIGRATIONS.md` for the operational sequence and command examples.

---

## 3. Project Directory Structure

```text
LabTrack/
├── app/
│   ├── core/
│   │   ├── config.py             # Global configurations, secret keys, session parameters
│   │   ├── database.py           # SQLAlchemy engine, sessionmaker, Base class
│   │   ├── authorization.py      # Current-user and permission dependencies
│   │   ├── security.py           # Password hashing, verification, session helpers
│   │   └── migrations.py         # Explicit Alembic command integration
│   ├── models/                   # Declarative SQLAlchemy ORM models
│   │   ├── laboratory.py         # Laboratory and UserLaboratory junction
│   │   ├── user.py               # User accounts and roles
│   │   ├── equipment.py          # Equipment asset records and archive state
│   │   ├── reagent.py            # Reagent batches, thresholds, and archive state
│   │   ├── inventory_audit.py    # Immutable inventory audit records
│   │   ├── reservation.py        # Equipment reservations and audit fields
│   │   └── incident.py           # Incidents, logs, and repair proposals
│   ├── schemas/                  # Pydantic schemas for input validation
│   │   ├── reservation.py        # Reservation creation and approval validation
│   │   ├── incident.py           # Incident report and assessment schemas
│   │   └── inventory.py          # Equipment and reagent form schemas
│   ├── services/                 # Core domain logic
│   │   ├── authorization.py      # Laboratory, ownership, and nested-record scopes
│   │   ├── reservation_service.py # Transactional conflict checking and auto-rejection
│   │   └── incident_service.py   # Severity assessment, equipment restriction, and proposal tracking
│   ├── routers/                  # FastAPI routing endpoints
│   │   ├── auth.py               # Standard login, demo login, logout
│   │   ├── dashboard.py          # Role-tailored dashboards
│   │   ├── laboratories.py       # Laboratory unit browsing and management
│   │   ├── equipment.py          # Equipment catalog and CRUD
│   │   ├── reagents.py           # Reagent inventory and alert queries
│   │   ├── reservations.py       # Reservation submission and Laboran review
│   │   └── incidents.py          # Incident reports, assessments, and admin approvals
│   ├── templates/                # Jinja2 HTML templates
│   │   ├── base.html             # Base layout with navbar, footer, and flash messages
│   │   ├── components/           # Reusable UI partials (badges, modals, tables, demo switcher)
│   │   ├── auth/                 # Login and Demo Login views
│   │   ├── dashboard/            # Dashboards for Admin, Laboran, Student, Researcher
│   │   ├── equipment/            # Catalog, detail views, and CRUD forms
│   │   ├── reagents/             # Inventory list with expiry/stock warning badges
│   │   ├── reservations/         # Booking form, Laboran queue, user booking history
│   │   └── incidents/            # Report form, Laboran assessment, Admin proposal view
│   └── static/                   # Static media, icons, and custom styling overrides
├── migrations/                   # Frozen baseline and forward Alembic revisions
├── scripts/                      # Read-only migration preflight utility
├── alembic.ini                   # Explicit database URL required for CLI migrations
├── docs/                         # Specifications and documentation
│   ├── PRD.md                    # Product Requirements Document
│   └── TECHNICAL_PLAN.md         # This technical plan
├── seed_data.py                  # Database population script with fictional FFUI records
├── requirements.txt              # Production and development dependencies
└── main.py                       # FastAPI entrypoint and middleware assembly
```

---

## 4. Database Entities & Relationships Design

The database schema enforces data integrity, explicit audit trails, role-based laboratory assignments, and strict separation between damage assessment and financial liability. It contains ten domain tables, including the immutable inventory audit table.

```mermaid
erDiagram
    LABORATORIES ||--o{ USER_LABORATORIES : "has"
    USERS ||--o{ USER_LABORATORIES : "assigned to"
    
    LABORATORIES ||--o{ EQUIPMENT : "houses"
    LABORATORIES ||--o{ REAGENTS : "stores"
    LABORATORIES ||--o{ EQUIPMENT_INCIDENTS : "locates"

    USERS ||--o{ RESERVATIONS : "reserves"
    USERS ||--o{ RESERVATIONS : "reviews (Laboran)"
    EQUIPMENT ||--o{ RESERVATIONS : "is booked for"

    USERS ||--o{ EQUIPMENT_INCIDENTS : "reports"
    USERS ||--o{ EQUIPMENT_INCIDENTS : "assesses (Laboran)"
    EQUIPMENT ||--o{ EQUIPMENT_INCIDENTS : "experiences"

    EQUIPMENT_INCIDENTS ||--o{ INCIDENT_LOGS : "logs"
    EQUIPMENT_INCIDENTS ||--o{ REPAIR_PROPOSALS : "generates"
    USERS ||--o{ INVENTORY_AUDITS : "acts"
    EQUIPMENT ||--o{ INVENTORY_AUDITS : "has history"
    REAGENTS ||--o{ INVENTORY_AUDITS : "has history"
    USERS ||--o{ REPAIR_PROPOSALS : "proposes (Laboran)"
    USERS ||--o{ REPAIR_PROPOSALS : "decides (Admin)"
```

### 4.1 Detailed Table Specifications

#### 1. `laboratories`
Stores the six designated laboratory units within the Faculty of Pharmacy.
- `id` (INTEGER, PK): Primary key.
- `name` (TEXT, NOT NULL): Official name (e.g., *"Laboratorium Kimia Farmasi-Medisinal dan Bioanalisis"*).
- `code` (TEXT, UNIQUE, NOT NULL): Short code (e.g., `LAB-KFM`, `LAB-FARMASETIKA`, `LAB-MIKRO`, `LAB-FARKLIN`, `LAB-FITOKIMIA`, `LAB-SOSTIK`).
- `room_location` (TEXT, NOT NULL): Floor and building identifier.
- `description` (TEXT): Scope of academic activity.
- `created_at` (DATETIME, DEFAULT CURRENT_TIMESTAMP).

#### 2. `users`
System accounts across all four authorized roles.
- `id` (INTEGER, PK): Primary key.
- `name` (TEXT, NOT NULL): Full name.
- `email` (TEXT, UNIQUE, NOT NULL): Institutional email address.
- `password_hash` (TEXT, NOT NULL): Bcrypt password hash.
- `role` (TEXT, NOT NULL): Role identifier: `ADMIN`, `LAB_ASSISTANT`, `STUDENT`, `RESEARCHER`.
- `created_at` (DATETIME, DEFAULT CURRENT_TIMESTAMP).

#### 3. `user_laboratories`
Flexible Many-to-Many junction enabling Laboratory Assistants to be assigned to one or more laboratories.
- `id` (INTEGER, PK).
- `user_id` (INTEGER, FK -> `users.id`, NOT NULL).
- `laboratory_id` (INTEGER, FK -> `laboratories.id`, NOT NULL).
- `assigned_at` (DATETIME, DEFAULT CURRENT_TIMESTAMP).
- *Constraint*: `UNIQUE(user_id, laboratory_id)`.

#### 4. `equipment`
Individual physical instrument records. Each physical machine is tracked as a distinct asset.
- `id` (INTEGER, PK).
- `laboratory_id` (INTEGER, FK -> `laboratories.id`, NOT NULL).
- `asset_code` (TEXT, UNIQUE, NOT NULL): Display asset tag (e.g., `EQ-KFM-001`, `EQ-FAR-003`).
- `asset_code_key` (TEXT, UNIQUE, NOT NULL): NFKC-normalized, trimmed, uppercase key enforcing case-insensitive uniqueness.
- `name` (TEXT, NOT NULL): Instrument name (e.g., *"UV-Vis Spectrophotometer"*).
- `brand_model` (TEXT): Manufacturer and model (e.g., *"Shimadzu UV-1800"*).
- `storage_location` (TEXT, NOT NULL): Room/bench location (e.g., *"Meja Analisis 2"*).
- `condition` (TEXT, NOT NULL): Physical state: `EXCELLENT`, `GOOD`, `FAIR`, `DAMAGED`.
- `operational_status` (TEXT, NOT NULL): Operational availability: `AVAILABLE`, `NEEDS_INSPECTION`, `OUT_OF_SERVICE`, `UNDER_MAINTENANCE`.
- `is_manually_restricted` (BOOLEAN, DEFAULT FALSE): Set to `TRUE` if a Laboran manually restricts the asset.
- `created_at` (DATETIME, DEFAULT CURRENT_TIMESTAMP).
- `archived_at` (DATETIME, NULLABLE) and `archived_by_id` (FK -> `users.id`, NULLABLE): Paired archival metadata; both are null or both are set.

#### 5. `reagents`
Chemical substances and laboratory consumables.
- `id` (INTEGER, PK).
- `laboratory_id` (INTEGER, FK -> `laboratories.id`, NOT NULL).
- `name` (TEXT, NOT NULL): Chemical name (e.g., *"Metanol Grade HPLC"*).
- `name_key` (TEXT, NOT NULL): NFKC-normalized, trimmed, case-folded uniqueness key.
- `batch_number` (TEXT, NOT NULL): Lot/batch identification.
- `batch_number_key` (TEXT, NOT NULL): NFKC-normalized, trimmed, case-folded uniqueness key.
- *Constraints*: Unique `(laboratory_id, name_key, batch_number_key)`; `quantity` and `min_threshold` are finite and nonnegative.
- `quantity` (REAL, NOT NULL): Remaining stock balance.
- `unit` (TEXT, NOT NULL): Measurement unit (`mL`, `L`, `g`, `kg`, `bottle`).
- `min_threshold` (REAL, NOT NULL): Threshold quantity triggering low-stock alerts.
- `storage_location` (TEXT, NOT NULL): Storage environment (e.g., *"Lemari Asam 1"*, *"Chiller 4°C"*).
- `expiration_date` (DATE, NOT NULL): Chemical expiration date.
- `created_at` (DATETIME, DEFAULT CURRENT_TIMESTAMP).
- `archived_at` (DATETIME, NULLABLE) and `archived_by_id` (FK -> `users.id`, NULLABLE): Paired archival metadata; both are null or both are set.

#### 6. `reservations`
Equipment timeslot booking records.
- `id` (INTEGER, PK).
- `equipment_id` (INTEGER, FK -> `equipment.id`, NOT NULL).
- `user_id` (INTEGER, FK -> `users.id`, NOT NULL): The reserving student or researcher.
- `start_time` (DATETIME, NOT NULL): Requested start time.
- `end_time` (DATETIME, NOT NULL): Requested end time.
- `purpose` (TEXT, NOT NULL): Research or practicum experiment purpose.
- `status` (TEXT, NOT NULL): Enum (`PENDING`, `APPROVED`, `REJECTED`, `CANCELLED`, `COMPLETED`).
- `reviewed_by_id` (INTEGER, FK -> `users.id`, NULLABLE): Laboran who approved or rejected the request.
- `reviewed_at` (DATETIME, NULLABLE): Timestamp of decision.
- `rejection_reason` (TEXT, NULLABLE): Detailed rejection reason (manual or system-generated).
- `created_at` (DATETIME, DEFAULT CURRENT_TIMESTAMP).

#### 7. `equipment_incidents`
Documentation of reported equipment damage, operational faults, and technical evaluations.
- `id` (INTEGER, PK).
- `equipment_id` (INTEGER, FK -> `equipment.id`, NOT NULL).
- `laboratory_id` (INTEGER, FK -> `laboratories.id`, NOT NULL).
- `reported_by_id` (INTEGER, FK -> `users.id`, NOT NULL): Reporter account (blame-free).
- `incident_date` (DATETIME, NOT NULL): Time of failure or observation.
- `initial_severity` (TEXT, NOT NULL): Reporter's assessment: `MINOR`, `MODERATE`, `CRITICAL`.
- `description` (TEXT, NOT NULL): Observed fault symptoms and context.
- `status` (TEXT, NOT NULL): Lifecycle state: `REPORTED`, `UNDER_ASSESSMENT`, `PROPOSAL_SUBMITTED`, `REPAIR_IN_PROGRESS`, `RESOLVED`, `CLOSED`.
- **Technical Assessment Fields (Completed by Laboran)**:
  - `technical_findings` (TEXT, NULLABLE): Diagnosis of the cause and mechanism of failure.
  - `verified_severity` (TEXT, NULLABLE): Laboran's verified assessment: `MINOR`, `MODERATE`, `CRITICAL`.
  - `assessed_by_id` (INTEGER, FK -> `users.id`, NULLABLE): Laboran performing the assessment.
  - `assessed_at` (DATETIME, NULLABLE): Assessment timestamp.
- **Responsibility Assessment Fields (Independent of Reporter & Funding)**:
  - `responsibility_verdict` (TEXT, DEFAULT 'PENDING_ASSESSMENT'):  
    Enum (`PENDING_ASSESSMENT`, `NORMAL_WEAR_AND_TEAR`, `MANUFACTURER_DEFECT`, `OPERATIONAL_ACCIDENT`, `USER_NEGLIGENCE`, `UNRESOLVED`).
  - `responsibility_notes` (TEXT, NULLABLE): Technical justification for responsibility finding.
  - `responsible_party_id` (INTEGER, FK -> `users.id`, NULLABLE): Assigned strictly when negligence is verified; never defaulted to reporter.
  - `responsibility_determined_by_id` (INTEGER, FK -> `users.id`, NULLABLE).
  - `responsibility_determined_at` (DATETIME, NULLABLE).
- `created_at` (DATETIME, DEFAULT CURRENT_TIMESTAMP).

#### 8. `incident_logs`
Audit history recording status changes and operational actions over an incident's lifecycle.
- `id` (INTEGER, PK).
- `incident_id` (INTEGER, FK -> `equipment_incidents.id`, NOT NULL).
- `actor_id` (INTEGER, FK -> `users.id`, NOT NULL): User triggering the action.
- `action_type` (TEXT, NOT NULL): e.g., `REPORTED`, `AUTO_RESTRICTED`, `ASSESSED`, `PROPOSAL_CREATED`, `APPROVED`, `RESOLVED`.
- `summary` (TEXT, NOT NULL): Human-readable log entry.
- `timestamp` (DATETIME, DEFAULT CURRENT_TIMESTAMP).

#### 9. `repair_proposals`
Proposals for equipment repair, servicing, or replacement and their administrative review.
- `id` (INTEGER, PK).
- `incident_id` (INTEGER, FK -> `equipment_incidents.id`, NOT NULL).
- **Proposal Stage (Laboran)**:
  - `proposed_resolution_type` (TEXT, NOT NULL): `INTERNAL_REPAIR`, `VENDOR_SERVICE`, `EQUIPMENT_REPLACEMENT`.
  - `proposed_estimated_cost` (REAL, NOT NULL): Estimated cost in IDR.
  - `proposed_funding_source` (TEXT, NOT NULL): `LAB_BUDGET`, `FACULTY_BUDGET`, `EQUIPMENT_WARRANTY`, `INDIVIDUAL_RESTITUTION`.
  - `proposal_notes` (TEXT, NOT NULL): Technical and budgetary justification.
  - `created_by_id` (INTEGER, FK -> `users.id`, NOT NULL): Laboran authoring the proposal.
- **Administrative Decision Stage (University Administrator)**:
  - `approval_status` (TEXT, NOT NULL): `PENDING_APPROVAL`, `APPROVED`, `REJECTED`.
  - `final_approved_cost` (REAL, NULLABLE): Approved expenditure limit.
  - `final_funding_source` (TEXT, NULLABLE): Confirmed funding source allocation.
  - `admin_notes` (TEXT, NULLABLE): Decision notes or rejection rationale.
  - `decided_by_id` (INTEGER, FK -> `users.id`, NULLABLE): Administrator account.
  - `decided_at` (DATETIME, NULLABLE).
- `created_at` (DATETIME, DEFAULT CURRENT_TIMESTAMP).

#### 10. `inventory_audits`
Immutable audit events for inventory lifecycle changes.
- `id` (INTEGER, PK).
- `equipment_id` and `reagent_id` (nullable FKs with `RESTRICT`): Exactly one identifies the audited inventory record.
- `actor_id` (FK -> `users.id`, `RESTRICT`, NOT NULL): Authenticated database user who performed the operation.
- `action` (TEXT, NOT NULL): `CREATE`, `UPDATE`, or `ARCHIVE`.
- `occurred_at` (DATETIME, NOT NULL): UTC event time.
- `before_values` / `after_values` (TEXT, nullable): Deterministic JSON snapshots made from explicit server-side field allowlists; no credentials or session data.
- SQLite triggers reject audit-row updates and deletes. Audit events share the inventory mutation transaction.

---

## 5. Reservation & Incident Workflow Rules

### 5.1 Equipment Reservation Eligibility Rules

The reservation service enforces strict eligibility checks accounting for both `operational_status` and the `is_manually_restricted` safety flag. An equipment asset is reservable if and only if:
1. Its operational status is `AVAILABLE`, OR
2. Its operational status is `NEEDS_INSPECTION` AND `is_manually_restricted == FALSE`.

If `is_manually_restricted == TRUE`, or if `operational_status` is in `['OUT_OF_SERVICE', 'UNDER_MAINTENANCE']`, the equipment is deemed unsafe/ineligible; both reservation request submission and Laboran reservation approval **must be blocked**.

| Equipment Operational Status | `is_manually_restricted` | Reservation Submission Allowed? | Laboran Approval Allowed? | System Behavior |
| :--- | :---: | :---: | :---: | :--- |
| **AVAILABLE** | False | **Yes** | **Yes** | Normal operation; open for scheduling. |
| **AVAILABLE** | True | **No** | **No** | Manually locked by Laboran (e.g., pre-maintenance quarantine). Submissions & approvals blocked. |
| **NEEDS_INSPECTION** | False | **Yes** | **Yes** | Minor incident reported; usable pending inspection. Allowed with informational advisory. |
| **NEEDS_INSPECTION** | True | **No** | **No** | Restricted by Laboran upon preliminary inspection. Submissions & approvals blocked. |
| **OUT_OF_SERVICE** | Any | **No** | **No** | Major/critical incident reported or confirmed. Form disabled; approvals blocked with validation error. |
| **UNDER_MAINTENANCE** | Any | **No** | **No** | Active repair or servicing underway. Form disabled; approvals blocked with validation error. |

### 5.2 Reservation Validation & Conflict Engine

1. **Submission Validations**:
   - Start time must be in the future: $S_{\text{req}} > T_{\text{current}}$.
   - End time must be later than start time: $E_{\text{req}} > S_{\text{req}}$.
   - Minimum reservation duration is **30 minutes**: $(E_{\text{req}} - S_{\text{req}}) \ge 30 \text{ minutes}$.
   - Operating hours are flexible (any 24/7 datetime window permitted for the prototype).
   - Equipment must satisfy the eligibility criteria above at submission time.
2. **Pending Request Coexistence**:
   - Multiple students/researchers may submit overlapping reservation requests for the same equipment, all entering the `PENDING` state.
3. **Transactional Approval & Overlap Definition**:
   - An existing approved reservation $(S_{\text{app}}, E_{\text{app}})$ and a candidate reservation $(S_{\text{cand}}, E_{\text{cand}})$ conflict if:
     $$\max(S_{\text{app}}, S_{\text{cand}}) < \min(E_{\text{app}}, E_{\text{cand}})$$
     Or equivalently:
     $$S_{\text{cand}} < E_{\text{app}} \quad \text{AND} \quad E_{\text{cand}} > S_{\text{app}}$$
   - **Adjacent Slots**: Slots where $S_{\text{cand}} = E_{\text{app}}$ or $E_{\text{cand}} = S_{\text{app}}$ have zero overlap duration and are **explicitly allowed**.
4. **Option A: Auto-Rejection of Competing Pending Reservations via `BEGIN IMMEDIATE`**:
   - SQLite uses file-level locking. To eliminate `SQLITE_BUSY` concurrency deadlocks and race conditions where two Laborans might simultaneously approve overlapping requests, the reservation service employs an explicit **`BEGIN IMMEDIATE`** transaction strategy.
   - When a Laboran approves Reservation $R_A$:
     1. The service begins an atomic transaction using `BEGIN IMMEDIATE` (via SQLAlchemy connection execution option or raw connection). In SQLite, `BEGIN IMMEDIATE` reserves the database write lock immediately before executing any queries, blocking other connections from beginning write transactions while allowing non-conflicting reads.
     2. **In-Transaction Overlap Query**: Inside this isolated transaction, the service queries existing `APPROVED` reservations for that `equipment_id` overlapping with $R_A$. If an overlapping approved reservation is found (e.g., approved a millisecond prior by another process), the transaction rolls back immediately and returns a validation error.
     3. **In-Transaction Eligibility Re-Validation**: The service re-checks the target equipment's `operational_status` and `is_manually_restricted` flag. If the machine was restricted or set to `OUT_OF_SERVICE` while the reservation was pending, approval is rejected.
     4. Reservation $R_A$ is updated to `status = 'APPROVED'`, recording `reviewed_by_id` and `reviewed_at = NOW()`.
     5. All overlapping pending reservations are updated within the same BEGIN IMMEDIATE transaction, ensuring the approval and automatic rejections are committed or rolled back together.
     6. The `rejection_reason` on all auto-rejected records is populated with:  
        `"Automatically rejected: Timeslot conflict with approved reservation #<R_A.id> (<start> - <end>)."`
     7. The transaction commits atomically. Rejected records are preserved in the database for historical and user-transparency purposes.

```mermaid
sequenceDiagram
    autonumber
    actor Laboran
    participant Service as ReservationService
    participant DB as SQLite Engine (BEGIN IMMEDIATE)

    Laboran->>Service: Approve Reservation #10 (09:00 - 11:00)
    Service->>DB: Execute BEGIN IMMEDIATE (Acquires Write Lock Upfront)
    Service->>DB: Query existing APPROVED overlaps for Equipment
    alt Overlap Detected (Race Condition)
        Service-->>Laboran: Error: Overlapping reservation approved concurrently
        Service->>DB: ROLLBACK Transaction
    else No approved conflict
        Service->>DB: Check Equipment Eligibility (Status & is_manually_restricted)
        alt Equipment Ineligible (Restricted / Out of Service)
            Service-->>Laboran: Error: Equipment is restricted or out of service
            Service->>DB: ROLLBACK Transaction
        else Equipment Eligible
            Service->>DB: UPDATE Reservation #10 -> 'APPROVED'
            Service->>DB: SELECT & UPDATE overlapping PENDING reservations -> 'REJECTED'<br/>(System Reason: Conflict with approved #10)
            Service->>DB: COMMIT Transaction (Releases Lock)
            Service-->>Laboran: Success: Approved #10, Auto-rejected #12
        end
    end
```

### 5.3 Incident Severity, Equipment Restriction & Responsibility Separation

To maintain psychological safety and ensure transparent reporting, the system maintains three distinct concepts:
1. **Initial Severity (Reported by User)**: `MINOR`, `MODERATE`, or `CRITICAL`.
2. **Verified Severity (Assessed by Laboran)**: `MINOR`, `MODERATE`, or `CRITICAL`.
3. **Operational Restriction (Applied to Equipment)**: `AVAILABLE`, `NEEDS_INSPECTION`, or `OUT_OF_SERVICE`.

```mermaid
stateDiagram-v2
    [*] --> IncidentReported: Student reports incident

    state IncidentReported {
        [*] --> CheckInitialSeverity
        CheckInitialSeverity --> PrecautionaryLockout: initial_severity == CRITICAL
        CheckInitialSeverity --> FlagInspection: initial_severity in [MINOR, MODERATE]
        
        PrecautionaryLockout --> EquipmentOutOfService: Equipment -> OUT_OF_SERVICE
        FlagInspection --> EquipmentNeedsInspection: Equipment -> NEEDS_INSPECTION
    }

    IncidentReported --> LaboranAssessment: Laboran inspects asset
    
    state LaboranAssessment {
        [*] --> VerifyTechnicalSeverity
        VerifyTechnicalSeverity --> DetermineRestriction: Set verified_severity
        DetermineRestriction --> ManualOverride: Laboran can restrict/unrestrict
        DetermineRestriction --> IndependentResponsibility: Set responsibility_verdict<br/>(Wear & tear, defect, accident, negligence)
    }

    LaboranAssessment --> ProposalDrafting: Create Repair/Replacement Proposal
    ProposalDrafting --> AdminDecision: Admin reviews cost & funding source
    AdminDecision --> Resolved: Repair complete & asset verified
    Resolved --> [*]
```

- **Precautionary Auto-Restriction**:
  - When a user submits an incident with `initial_severity = 'CRITICAL'`, the system immediately sets the equipment's `operational_status = 'OUT_OF_SERVICE'`. An automated entry is written to `incident_logs`.
  - When reported with `initial_severity` as `MINOR` or `MODERATE`, the equipment's `operational_status` is updated to `NEEDS_INSPECTION`. Reservations remain permissible unless manually restricted.
- **Laboran Manual Restriction & Assessment**:
  - During inspection, the Laboran determines the `verified_severity` and has the authority to toggle `is_manually_restricted` and set `operational_status` to `OUT_OF_SERVICE` or restore it to `AVAILABLE`.
- **Decoupled Responsibility Assessment**:
  - The reporting user is **never** automatically assigned responsibility.
  - The Laboran assigns a `responsibility_verdict` (`NORMAL_WEAR_AND_TEAR`, `MANUFACTURER_DEFECT`, `OPERATIONAL_ACCIDENT`, `USER_NEGLIGENCE`, `UNRESOLVED`).
  - `responsible_party_id` remains `NULL` unless the Laboran explicitly identifies a specific party under a verified finding of negligence.
- **Decoupled Funding Allocation**:
  - Laboran specifies a proposed resolution and funding source (`proposed_funding_source`).
  - The University Administrator independently reviews the proposal and selects the `final_funding_source` (`FACULTY_BUDGET`, `LAB_BUDGET`, `EQUIPMENT_WARRANTY`, `INDIVIDUAL_RESTITUTION`) upon approval or rejection.

---

## 6. Confirmed MVP Scope & Excluded Features

### 6.1 Included in MVP (Core Requirements)
1. **Multi-Role Access Control**: 4 roles (`ADMIN`, `LAB_ASSISTANT`, `STUDENT`, `RESEARCHER`) with route protection and menu filtering.
2. **Demo Login Interface**: Dedicated demo section on the login screen authenticating against 4 seeded accounts (`admin@ui.ac.id`, `laboran@ui.ac.id`, `student@ui.ac.id`, `researcher@ui.ac.id`).
3. **Six FFUI Laboratory Records**: Dedicated inventory separation across all six official pharmacy labs.
4. **Equipment Inventory with Asset Codes**: Unique asset tracking, condition tracking, and operational status management.
5. **Reagent Inventory & Alerts**: Batch numbers, quantities, storage units, low-stock visual badges, and approaching-expiry / expired alerts.
6. **Reservation Management Engine**: Future timeslot booking, 30-minute minimum duration, and Option A transactional conflict resolution with automatic rejection of competing pending slots.
7. **Incident Management & Tracking**: Blame-free reporting, precautionary critical auto-restriction, Laboran manual overrides, and audit timeline logs.
8. **Repair/Replacement Approvals**: Separation of responsibility from funding, draft proposal submission, and simulated administrator approval/rejection.
9. **Role-Tailored Dashboards**: Summary metrics tailored to Admin, Laboran, and Student/Researcher needs.
10. **Demo Reset Utility**: Administrative endpoint/interface (`POST /admin/reset-demo-data`) strictly restricted to the `ADMIN` role and disposable demonstration or test data. Requires explicit user confirmation (via a confirmation modal with a deliberate confirmation prompt) before execution to eliminate accidental triggers during presentations. It must never reset real operational records. Re-executes the database seeder inside an atomic transaction.

### 6.2 Excluded from MVP (Deferred Future Scope)
- Real University of Indonesia Single Sign-On (SSO / LDAP integration).
- Real integration with FFUI financial, procurement, or ERP software.
- Automated email, SMS, or WhatsApp notification gateways.
- Reagent checkout, borrowing, consumption logging, or pipette-level decrementing.
- Direct hardware/IoT integration with laboratory instruments.
- Barcode/QR code camera scanner integration.
- Chemical safety data sheet (MSDS/SDS) document parsing.

---

## 7. Implementation Roadmap

The development is divided into six sequential major sprints. Sprint 1's A-C items and Sprint 2's A-D items are implementation subdivisions, not additional major sprints.

### Delivery Timeline

The phases of the project in the order they were delivered. Each phase is shown as an equal step rather than to scale, and the red line marks the current stage.

```mermaid
gantt
    title LabTrack Delivery Timeline
    dateFormat YYYY-MM-DD
    axisFormat ​
    todayMarker stroke-width:3px,stroke:#dc2626,opacity:0.9
    %% Phases are shown in order with equal slots, not real durations.
    %% Every bar chains from plan1, so only its start date anchors the chart.
    %% Shift that date to keep the red today line on the current phase.

    section Planning
    Requirements, README & PRD                 :done, plan1, 2026-11-04, 1d
    Documentation aligned with technical plan  :done, plan2, after plan1, 1d

    section Sprint 1
    Foundation, models & demo seeder           :done, s1, after plan2, 1d

    section Sprint 2
    Auth, demo login & role authorization      :done, s2, after s1, 1d

    section Sprint 3
    Catalogs, migrations & inventory mgmt      :done, s3, after s2, 1d

    section Phase 0
    Preview polish                             :done, p0, after s3, 1d

    section Sprint 4
    Reservations                               :done, s4, after p0, 1d

    section Sprint 5
    Incident management                        :done, s5, after s4, 1d

    section Sprint 6
    Role dashboards & demo reset               :done, s6, after s5, 1d
    MVP feature-complete                       :milestone, m1, after s6, 0d

    section Post-MVP
    Branding & visual refresh                  :done, pm1, after s6, 1d
    Home page & documentation                  :active, pm2, after pm1, 1d
```

### Sprint Deliverables

- **Sprint 1: Project Foundation, Database Models & Cleanup, and Database Seeder (complete)**
  - **Sprint 1A: Project Foundation (complete).** Initialize the FastAPI project layout, configurations, and SQLite database engine.
  - **Sprint 1B: Database Models & Cleanup (complete).** Implement the SQLAlchemy models and database cleanup work.
  - **Sprint 1C: Database Seeder (complete).** Create `seed_data.py` populating the 6 FFUI labs, 4 role-based demo accounts, representative pharmacy equipment (e.g., UV-Vis Spectrophotometer, Dissolution Tester, HPLC), and sample reagent batches.
- **Sprint 2: Authentication & Authorization (complete)**
  - Sprint 2A-2D are internal implementation subdivisions of this sprint.
  - Build the Login view featuring the **Demo Login** section with 1-click authentication for all 4 roles.
  - **Sprint 2D: Role-Based Authorization Infrastructure (complete).**
    - Resolve authenticated users and roles from database-backed session identities.
    - Centralize permission dependencies and reusable database-backed laboratory, owner, and nested-resource scopes.
- **Sprint 3: Core Inventory (complete)**
  - **Sprint 3A: Read-Only Equipment Catalog (complete).**
    - Implement an equipment listing and individual detail view for authenticated catalog users.
    - Support search by equipment name or asset code, plus laboratory, operational-status, and physical-condition filters using the model's defined enum values.
    - Apply the `VIEW_CATALOG` permission and existing equipment-scope helpers to collection and detail routes. Admin, Student, and Researcher have faculty-wide catalog visibility; Laboran visibility follows current laboratory assignments.
    - Keep this slice strictly read-only; do not add equipment or reagent mutation, reservation, incident, or repair workflows.
  - **Sprint 3B: Read-Only Reagent Catalog & Stock/Expiry Alerts (complete).**
    - Add batch listing and detail views with name/batch search, accessible-laboratory and unit filtering, stock/expiry status filtering, and stable expiry-first sorting.
    - Display each reagent batch separately with quantity, threshold, laboratory, storage location, expiration date, and text-based low-stock/expiry indicators.
    - Apply `VIEW_CATALOG` and the existing reagent/laboratory scope helpers to list data, filter options, and detail routes. Admin, Student, and Researcher have faculty-wide catalog visibility; Laboran visibility follows current laboratory assignments.
    - Cover authentication, role scope, query validation, search/filter behavior, alert boundaries, distinct batches, ordering, and empty states in `tests/test_reagent_catalog.py`.
    - Keep this slice read-only; borrowing, checkout, consumption tracking, and inventory mutation are not included.
  - **Inventory management:** create/edit/archive operations are complete in Sprint 3C; hard deletion of operational inventory is prohibited.
  - **Sprint 3C-1: Database & Migration Foundation (complete).** Add Alembic baseline/adoption workflow, archival and normalized-key schema, inventory audit records, read-only preflight, and migration/model tests.
  - **Sprint 3C-2: Inventory Management Service Layer (complete).**
    - Add scoped equipment and reagent-batch create/edit/archive services with shared authenticated actor resolution via a database reload.
    - Enforce `MANAGE_INVENTORY` from the database-loaded role, laboratory scope, normalized identifiers, partial updates through a shared `UNSET` sentinel, and HTTP 401/403/404/409/422 mappings.
    - Keep `laboratory_id` immutable on update and exclude `is_manually_restricted` from inventory create/update APIs.
    - Block equipment archival only on pending reservations or approved reservations ending in the future; unresolved incidents do not block.
    - Write immutable inventory audit rows in the same transaction as each mutation, with the service owning the commit/rollback boundary.
    - Cover service behavior and all six audit-failure rollback cases in `tests/test_inventory_services.py`.
    - This slice is service-layer only; routes, forms, templates, and frontend integration are not included.
  - **Sprint 3C-3: UI Integration & Regression Verification (complete).** Delivered catalog management UI and cross-role regression coverage.
- **Phase 0: Preview Polish (complete)**
  - Normalize blank optional equipment and reagent catalog filters while preserving strict validation for invalid nonempty values.
  - Resolve navigation identity from the database-backed session, display Admin, Laboran, Student, and Researcher role labels, and provide CSRF-protected logout.
  - Synchronize status indicators and documentation with completed Sprint 1–3 work ahead of reservation implementation.
- **Sprint 4: Reservations (complete)**
  - Implement booking submission interface (start/end datetime picker, purpose, duration validation $\ge 30$ mins).
    - Delivered authenticated booking and submission routes with reservation-eligible equipment selection, WIB date/time parsing, future-start validation, end-after-start enforcement, and a required purpose limited to 2,000 characters.
    - Store reservation timestamps in UTC and render WIB values consistently in forms, lists, details, and automatic-rejection explanations.
  - Build Laboran reservation review queue.
    - Delivered a database-scoped reservation list with pending-first ordering and status/equipment filters, plus reservation detail pages with approval and manual-rejection controls for Laboran reviewers.
    - Admin visibility is faculty-wide; Laboran visibility follows current laboratory assignments; Students and Researchers see only their own reservations. Manual rejection is limited to pending reservations and requires a reason of at most 500 characters.
  - Implement atomic database approval transaction: verifying availability, setting `APPROVED`, and automatically rejecting overlapping `PENDING` bookings with system-generated explanations.
    - Approval runs inside a `BEGIN IMMEDIATE` transaction that rechecks permission, pending status, equipment eligibility, and approved overlaps before committing the approval and all automatic rejections together.
    - Overlapping pending reservations are transitioned to `REJECTED` with a system-generated explanation that identifies the approved reservation and its WIB timeslot. Owners may cancel their own pending reservations; cancellation clears review metadata.
    - `tests/test_timezone.py`, `tests/test_reservation_services.py`, `tests/test_reservation_routes.py`, and `tests/test_reservation_concurrency.py` cover WIB/UTC behavior, validation, role-based visibility, CSRF, transactional rollback, and file-backed SQLite concurrency.
- **Sprint 5: Incident Management (complete)**
  - Implement blame-free damage reporting interface for Students and Researchers.
  - Implement automatic precautionary status update: `CRITICAL` reports immediately set equipment to `OUT_OF_SERVICE`.
  - Build Laboran assessment interface: technical diagnosis, verified severity, manual restriction toggle, and audit log generation.
  - Implement Laboran proposal interface: record technical responsibility verdict, proposal resolution type, estimated IDR cost, and proposed funding source.
  - Implement Administrator review screen: approve or reject proposals, adjust funding source allocation, and transition equipment status to `UNDER_MAINTENANCE`.
  - Implement repair completion action: restoring equipment operational status to `AVAILABLE` and closing the incident.
    - Delivered in `app/services/incidents.py` and `app/routers/incidents.py`. Every transition runs in a `BEGIN IMMEDIATE` transaction and appends `incident_logs` entries.
    - Equipment status is derived by `evaluate_equipment_status` from all open incidents, approved active repairs, and the manual restriction flag (precedence: `UNDER_MAINTENANCE` > `OUT_OF_SERVICE` > `NEEDS_INSPECTION` > `AVAILABLE`). Minor/moderate reports never lower an existing restrictive status.
    - Proposal rejection requires a reason and returns the incident to `UNDER_ASSESSMENT`; only one pending proposal per incident is allowed. Completion records the final condition (`EXCELLENT`/`GOOD`/`FAIR`), closes the incident, and recalculates equipment status.
    - Reporters see their own incidents with a reporter-safe timeline; responsibility data and proposals are internal to Admin and Laboran. Covered by `tests/test_incident_services.py` and `tests/test_incident_routes.py`.
- **Sprint 6: Role Dashboards, Verification & Demo Polish (complete)**
  - Implement role-specific dashboards (Admin global metrics, Laboran lab operational status and reagent alerts, Student active bookings).
    - `app/services/dashboard.py` builds read-only, scope-filtered dashboards rendered at `/dashboard` (`app/templates/dashboard/home.html`); `/` always serves the public Home page (`/home` redirects there), and anonymous or invalid session identities requesting `/dashboard` are redirected to `/login?next=/dashboard`.
    - Admin: faculty-wide equipment and reagent alert totals, a six-laboratory summary table, pending funding proposals, and open `CRITICAL` incidents (by verified severity when assessed). Laboran: the same summary for assigned laboratories, the pending reservation queue, equipment and reagent alerts, and incidents awaiting assessment. Student/Researcher: own upcoming approved and pending reservations and own incidents with the latest reporter-safe update.
    - Archived inventory is excluded from all dashboard metrics. The navigation bar gains a Dashboard link; the stale Phase 0 badges were removed.
  - Implement `/admin/reset-demo-data` endpoint strictly restricted to the `ADMIN` role, disposable demonstration or test data, and an explicit confirmation modal; it must never target real operational records.
    - `GET` renders the reset page and Alpine.js confirmation modal; `POST` requires `RESET_DEMO`, a valid CSRF token, and the typed phrase `RESET`.
    - Safety gates (`app/services/demo_reset.py`): `DEMO_RESET_ENABLED=true` (default `false`), `ENVIRONMENT` in `development`/`demo`, a SQLite database whose file is not `labtrack.db`, and all four seeded demo accounts present with their expected roles. Failing gates return HTTP 409 without changes.
    - The reset runs in one `BEGIN IMMEDIATE` transaction: it temporarily drops the inventory-audit immutability triggers, deletes all rows except the four demo users (which keep their IDs and password hashes), restores their seeded names/roles, re-inserts laboratories, Laboran assignments, equipment, and reagents through the shared seeder steps in `seed_data.py`, and re-creates the triggers. Any error rolls everything back.
  - Execute end-to-end testing across all edge cases.
    - `tests/test_dashboard.py` (service metrics, scope isolation, reporter-safe output, role rendering), `tests/test_demo_reset.py` (TC-ADM-01/02, CSRF, confirmation, every gate, rollback, trigger restoration, repeatability), and `tests/test_end_to_end.py` (HTTP walkthrough of TC-RES-01/02/03/07A/07B, TC-INC-02/04, TC-FIN-02/04 with dashboard checks). The full suite runs against migrated, file-backed SQLite databases where triggers matter.

---

## 8. Testing & Verification Checklist

### 8.1 Reservation Conflict & Concurrency Matrix

| Test ID | Test Scenario | Input Time Range | Existing Database State | Expected Outcome |
| :--- | :--- | :--- | :--- | :--- |
| **TC-RES-01** | Coexisting Pending Requests | User A: 09:00 - 11:00<br>User B: 10:00 - 12:00 | Both submitted for same equipment | **PASS**: Both records saved as `PENDING`. |
| **TC-RES-02** | Exact Adjacent Booking | 11:00 - 13:00 | Existing `APPROVED`: 09:00 - 11:00 | **PASS**: Allowed and approved; zero overlap detected. |
| **TC-RES-03** | Option A Auto-Rejection | Laboran approves User A (09:00 - 11:00) | User B is `PENDING` (10:00 - 12:00) | **PASS**: User A becomes `APPROVED`. User B is automatically transitioned to `REJECTED` with system explanation. |
| **TC-RES-04** | Partial Start Overlap Approval | 08:30 - 09:30 | Existing `APPROVED`: 09:00 - 11:00 | **BLOCKED**: Laboran approval blocked by transaction validation. |
| **TC-RES-05** | Enclosing Interval Approval | 08:00 - 12:00 | Existing `APPROVED`: 09:00 - 11:00 | **BLOCKED**: Overlap detected across entire existing slot. |
| **TC-RES-06** | Contained Interval Approval | 09:30 - 10:30 | Existing `APPROVED`: 09:00 - 11:00 | **BLOCKED**: Overlap detected within existing slot. |
| **TC-RES-07A** | Out-of-Service Asset Booking | Any timeslot | Equipment `operational_status == 'OUT_OF_SERVICE'` | **BLOCKED**: Submission form disabled; approval rejected. |
| **TC-RES-07B** | Under-Maintenance Asset Booking | Any timeslot | Equipment `operational_status == 'UNDER_MAINTENANCE'` | **BLOCKED**: Submission form disabled; approval rejected. |
| **TC-RES-07C** | Manually Restricted Asset Booking | Any timeslot | Equipment `NEEDS_INSPECTION` with `is_manually_restricted == TRUE` | **BLOCKED**: Submission form disabled; approval rejected. |
| **TC-RES-07D** | Unrestricted Inspection Booking | Any timeslot | Equipment `NEEDS_INSPECTION` with `is_manually_restricted == FALSE` | **ALLOWED**: Submission permitted with informational advisory notice. |
| **TC-RES-08** | Minimum Duration Check | 09:00 - 09:20 (20 mins) | Empty calendar | **BLOCKED**: Fails 30-minute minimum duration validation. |
| **TC-RES-09** | Past Date Booking | 2020-01-01 09:00 - 11:00 | Empty calendar | **BLOCKED**: Fails future-time validation. |

### 8.2 Incident & Restriction Verification Matrix

| Test ID | Test Scenario | Trigger Action | Initial Equipment Status | Expected Final States |
| :--- | :--- | :--- | :--- | :--- |
| **TC-INC-01** | Minor Incident Report | Student reports minor surface stain | `AVAILABLE` | Incident: `REPORTED`<br>Equipment: `NEEDS_INSPECTION`, `is_manually_restricted = FALSE` (Reservations allowed). |
| **TC-INC-02** | Critical Incident Report | Student reports burning motor odor | `AVAILABLE` | Incident: `REPORTED`<br>Equipment: `OUT_OF_SERVICE` (Reservations blocked). |
| **TC-INC-03** | Laboran Manual Restriction | Laboran determines equipment is unsafe during inspection | `NEEDS_INSPECTION` | Equipment `is_manually_restricted` set to `TRUE`, `operational_status` set to `OUT_OF_SERVICE`. Entry appended to `incident_logs`. |
| **TC-INC-04** | Blame-Free Reporting | Student submits incident report | N/A | Incident created; `responsible_party_id` is `NULL`. |

### 8.3 Responsibility & Funding Separation Matrix

| Test ID | Test Scenario | Action | Expected Behavior |
| :--- | :--- | :--- | :--- |
| **TC-FIN-01** | Wear-and-Tear Finding | Laboran diagnoses motor brush depletion | `responsibility_verdict` = `NORMAL_WEAR_AND_TEAR`. `responsible_party_id` is `NULL`. |
| **TC-FIN-02** | Funding Source Divergence | Laboran proposes `LAB_BUDGET`; Admin approves under `FACULTY_BUDGET` | `proposed_funding_source` remains `LAB_BUDGET`. `final_funding_source` set to `FACULTY_BUDGET`. Both preserved. |
| **TC-FIN-03** | Admin Proposal Rejection | Admin rejects high-cost vendor replacement | Proposal -> `REJECTED`. Equipment remains `OUT_OF_SERVICE`. Incident remains open. |
| **TC-FIN-04** | Incident Resolution Closure | Laboran confirms repair completed | Equipment condition -> `GOOD`, operational status -> `AVAILABLE`. Incident status -> `CLOSED`. |

### 8.4 Security, Access Control & Administration Matrix

| Test ID | Test Scenario | Action | Expected Behavior |
| :--- | :--- | :--- | :--- |
| **TC-SEC-01** | Session Cookie Inspection | Inspect signed session cookie in browser DevTools | Cookie contains only `user_id` and CSRF state; role is resolved from the database. Zero plaintext passwords, hashes, role claims, or sensitive fields. |
| **TC-SEC-02** | CSRF Token Validation | Submit state-changing POST request without valid CSRF token | Request rejected with `403 Forbidden` / CSRF validation error. |
| **TC-ADM-01** | Unauthorized Demo Reset | Student or Laboran sends POST to `/admin/reset-demo-data` | Access denied with `403 Forbidden`. |
| **TC-ADM-02** | Admin Demo Reset with Confirmation | Admin triggers reset and confirms prompt against disposable demonstration or test data | Disposable data is reset and cleanly re-seeded with initial FFUI sample records; real operational records are never targeted. |
| **TC-ADM-03** | Demo Reset Safety Gates | Admin submits a confirmed reset with `DEMO_RESET_ENABLED` unset, in a non-demo environment, against `labtrack.db`, or with a missing demo account | **BLOCKED** with `409 Conflict`; no records are changed. |
| **TC-ADM-04** | Demo Reset Confirmation | Admin submits without typing `RESET` exactly | **BLOCKED** with `422`; no records are changed. |

---

## 9. Remaining Assumptions & Notes

The following points represent operational assumptions adopted to ensure realistic delivery of the academic prototype:

> [!NOTE]
> **Academic Simulation Notice**: The operational and financial workflows outlined below are assumed simplifications for the purpose of demonstrating software capabilities in a university assignment. They do not represent official, verified institutional policies of the Faculty of Pharmacy, Universitas Indonesia.

1. **Flexible Operating Hours**: Reservations are permitted 24 hours a day, 7 days a week, with a minimum 30-minute block. Enforcing departmental working hours (e.g., 08:00 - 17:00 WIB) is deferred as a future configuration setting.
2. **Deterministic Conflict Cancellation**: When an approved booking causes competing pending bookings to be rejected, the system does not automatically attempt to reschedule rejected users to adjacent open slots. Users must submit a new request.
3. **Reagent Scope**: Reagent quantities in the MVP serve as inventory records and alert indicators. They do not automatically decrement upon equipment reservations.
4. **Demo Account Persistence**: Demo accounts are seeded with predefined credentials. When an evaluator clicks a Demo Login button, the system authenticates the seeded user account through normal session authentication, rather than artificially mutating an active session's role.
5. **Timezone Representation**: All datetime records are stored in UTC and rendered in Western Indonesia Time (WIB / UTC+7) across the user interface.

---
*End of Technical Architecture and Implementation Plan.*
