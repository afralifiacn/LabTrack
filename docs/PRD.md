# LabTrack — Product Requirements Document (PRD)

**Version:** 1.0  
**Date:** November 10, 2026  
**Status:** Approved for Implementation  
**Project Type:** Individual Pharmacy AI Project  
**Application Type:** Web Application (Unified Python / FastAPI / Jinja2 / SQLite)  
**Target Institution:** Faculty of Pharmacy, Universitas Indonesia (FFUI)  

---

## 1. Project Overview

LabTrack is a centralized web-based Laboratory Equipment & Reagent Management System designed to support teaching and research laboratory operations across multiple laboratories within the Faculty of Pharmacy, Universitas Indonesia (FFUI).

The application provides a platform for managing laboratory equipment inventories, reagent stocks and expiration monitoring, timeslot-based equipment reservations, blame-free equipment damage reporting, and repair or replacement approval workflows.

LabTrack aims to improve resource visibility, inventory organization, reservation coordination, equipment accountability, and administrative efficiency.

---

## 2. Problem Statement

Laboratories manage various resources, including heavy analytical instruments, specialized bench equipment, chemicals, and reagents. Managing these resources across multiple laboratories can become challenging when inventory records, reservations, and equipment incidents are documented separately.

Potential operational problems include:
- Difficulty monitoring equipment availability in real time.
- Reservation conflicts caused by decentralized scheduling through informal communication channels.
- Limited visibility of reagent quantities and expiration dates, risking expired chemical usage in student practicums.
- Fear or reluctance to report damaged equipment due to automatic or unwarranted personal blame.
- Complex repair or replacement processes requiring institutional approval, often delayed by untracked paperwork.
- Siloed laboratory resource tracking across different pharmacy departments.

> [!NOTE]
> LabTrack is an academic prototype using fictional sample data for demonstration purposes. It does not represent actual laboratory stock or official university management systems.

---

## 3. Project Objectives

1. Centralize laboratory equipment and reagent inventory records across six pharmacy laboratories.
2. Coordinate timeslot-based equipment reservations and strictly prevent scheduling conflicts.
3. Facilitate objective, blame-free documentation and technical monitoring of equipment damage incidents.
4. Track equipment repair and replacement proposals, separating technical responsibility from administrative funding approvals.
5. Monitor reagent quantities, batch numbers, storage locations, and expiration dates with proactive visual warnings.
6. Provide role-tailored dashboards for university administrators, laboratory assistants, students, and researchers.

---

## 4. Target Users and Access Control

| Capability | University Administrator | Laboratory Assistant (*Laboran*) | Student | Researcher |
|---|---|---|---|---|
| View equipment and reagent catalog | All laboratories | Assigned laboratories only | All laboratories | All laboratories |
| Manage equipment and reagent inventory | All laboratories | Assigned laboratories only | No | No |
| Create reservations | Yes | Yes | Yes | Yes |
| View reservations | All | Assigned laboratories | Own only | Own only |
| Review, approve, or reject reservations | No | Assigned laboratories only | No | No |
| Report incidents | Yes | Yes | Yes | Yes |
| View incidents | All | Assigned laboratories | Own reports only | Own reports only |
| Assess incidents and create repair proposals | No | Assigned laboratories only | No | No |
| Approve or reject repair/funding proposals | All laboratories | No | No | No |
| Manage users and laboratory assignments | Yes | No | No | No |
| Trigger demo reset | Yes | No | No | No |

Authorization is enforced server-side. Laboran assignments and roles are read from database records; no session or form claim grants authority. Users may cancel their own pending reservations but cannot edit submitted reservation details; they may submit a replacement request. Ordinary operational records must not be hard-deleted; use archival or deactivation where appropriate. The Admin-only, explicitly confirmed demo reset is an exception limited to disposable demonstration or test data and must never target real operational records. Admin does not review reservations or perform technical incident assessments.

### 4.1 Demo Authentication
To facilitate academic grading and demonstration without compromising role-based authorization:
- The four seeded accounts are Admin (`admin@ui.ac.id`), Laboran (`laboran@ui.ac.id`), Student (`student@ui.ac.id`), and Researcher (`researcher@ui.ac.id`).
- Demo login is disabled by default and requires the explicit `DEMO_LOGIN_ENABLED=true` setting.
- Demo login is permitted only when `ENVIRONMENT` is `development` or `demo` (case-insensitive, surrounding whitespace ignored). Production and all other environments reject it regardless of the flag.
- Each one-click control selects a fixed server-side allowlisted account; demo login verifies its expected role and authenticates through the normal CSRF-protected session mechanism. It does not create or modify users or bypass role-based authorization.

---

## 5. Laboratory Coverage

The prototype represents six laboratory units at the Faculty of Pharmacy, Universitas Indonesia:

1. **Laboratorium Farmakologi – Farmasi Klinik** (`LAB-FARKLIN`)
2. **Laboratorium Farmasetika dan Teknologi Farmasi** (`LAB-FARMASETIKA`)
3. **Laboratorium Farmasi Klinis dan Farmasi Sosial** (`LAB-SOSTIK`)
4. **Laboratorium Kimia Farmasi-Medisinal dan Bioanalisis** (`LAB-KFM`)
5. **Laboratorium Mikrobiologi dan Bioteknologi Farmasi** (`LAB-MIKRO`)
6. **Laboratorium Fitokimia dan Farmakognosi** (`LAB-FITOKIMIA`)

Each laboratory maintains its own inventory of equipment assets, reagent batches, reservation schedules, and incident records. Laboratory Assistants can be assigned to one or more laboratories via a flexible relationship.

---

## 6. Functional Requirements

### FR-01: User Management, Access Control & Demo Authentication
- The application distinguishes four user roles: University Administrator, Laboratory Assistant, Student, and Researcher.
- Access to features, administrative approvals, and laboratory records depends on user permissions.
- Laboratory Assistants can be assigned to one or multiple laboratory units.
- A Demo Login interface provides 1-click authentication into seeded demo accounts for each role without bypassing authorization logic.

### FR-02: Laboratory Management
- Administrators can view and manage laboratory records.
- Each laboratory segregates equipment and reagent inventories.
- Users can view laboratory profiles, room locations, and resource listings.

### FR-03: Equipment Management
- Each physical equipment item is tracked as an individual reservable asset with a unique asset code (e.g., `EQ-KFM-001`).
- Equipment records include name, asset code, laboratory, brand/model, storage location, physical condition (`EXCELLENT`, `GOOD`, `FAIR`, `DAMAGED`), operational status (`AVAILABLE`, `NEEDS_INSPECTION`, `OUT_OF_SERVICE`, `UNDER_MAINTENANCE`), and a manual restriction flag (`is_manually_restricted`).
- Users can search and filter equipment records by laboratory, operational status, and condition.
- Equipment operational status reflects reported incidents and administrative actions.

### FR-04: Reagent Management (Inventory & Alerts Only)
- Reagent management is strictly scoped to inventory tracking and alerts; borrowing, checkout, and consumption tracking are out of scope.
- Reagent records include reagent name, batch number, quantity, measurement unit (`mL`, `L`, `g`, `kg`, `bottle`), laboratory, storage location, expiration date, and minimum stock threshold.
- The application automatically displays visual warning badges for:
  - Low stock (`quantity <= min_threshold`).
  - Approaching expiration (within 30 days).
  - Expired reagents.
- Users can search and filter reagents across laboratories.

### FR-05: Equipment Reservation Management
- Timeslot-based reservations coordinate on-site bench usage of stationary laboratory instruments.
- Reservation requests require the selected equipment asset, intended date, start time, end time, and research/practicum purpose.
- **Validation Rules**: Start time must be in the future, end time must be later than start time, minimum duration is 30 minutes, and flexible 24/7 operating hours are supported.
- **Equipment Eligibility**: Equipment can be reserved and approved if `operational_status == 'AVAILABLE'`, or if `operational_status == 'NEEDS_INSPECTION'` AND `is_manually_restricted == FALSE`. Equipment that is `OUT_OF_SERVICE`, `UNDER_MAINTENANCE`, or flagged `is_manually_restricted == TRUE` cannot be booked or approved.
- **Pending Coexistence**: Multiple users may submit overlapping reservation requests for the same equipment, entering the `PENDING` state.
- **Option A Conflict Prevention**:
  - Laboratory Assistants review requests for their assigned laboratories.
  - Approval executes inside an atomic `BEGIN IMMEDIATE` database transaction that re-verifies availability and checks for conflicting approved bookings.
  - Upon approval, the application automatically rejects all competing `PENDING` reservations that overlap with the approved slot for that equipment, recording a clear system-generated rejection reason.
  - Exact adjacent non-overlapping slots (e.g., 09:00–11:00 and 11:00–13:00) are explicitly permitted.
  - Rejected reservation records are preserved for historical reference and user notification.
  - All decisions record reviewer ID, review timestamp, and rejection reasons.

### FR-06: Equipment Incident Management
- Authorized users (students, researchers, staff) can report damaged, broken, or malfunctioning equipment.
- **Blame-Free Reporting**: Reporting requires equipment identification, date, observed symptoms, and initial severity (`MINOR`, `MODERATE`, `CRITICAL`). The reporter is **never** automatically assigned responsibility or financial liability.
- **Precautionary Equipment Restriction**:
  - A user-reported `CRITICAL` incident immediately sets equipment operational status to `OUT_OF_SERVICE`.
  - A user-reported `MINOR` or `MODERATE` incident sets equipment operational status to `NEEDS_INSPECTION`, allowing normal operation until technical inspection.
- **Laboran Technical Assessment**:
  - The Laboratory Assistant inspects the equipment, diagnoses technical findings, verifies severity (`MINOR`, `MODERATE`, `CRITICAL`), and can manually toggle `is_manually_restricted` or set operational status.
  - The Laboran assigns an independent technical responsibility verdict (`NORMAL_WEAR_AND_TEAR`, `MANUFACTURER_DEFECT`, `OPERATIONAL_ACCIDENT`, `USER_NEGLIGENCE`, `UNRESOLVED`). `responsible_party_id` remains `NULL` unless verified negligence is established.
- **Incident Audit Timeline**: All status transitions, restrictions, and assessments are recorded in `incident_logs`.

### FR-07: Equipment Repair and Replacement Tracking
- Equipment incidents with damage can have proposed resolutions drafted by the Laboratory Assistant: Internal Repair, Vendor Service, or Full Equipment Replacement.
- The proposal records estimated cost (IDR), justification, and a proposed funding source (`LAB_BUDGET`, `FACULTY_BUDGET`, `EQUIPMENT_WARRANTY`, `INDIVIDUAL_RESTITUTION`).
- **Simulated Administrative Approval**:
  - Authorized Administrators review pending proposals, recording approval or rejection decisions, final approved cost caps, and confirmed funding sources independently of the Laboran's draft.
  - Approved proposals transition equipment status to `UNDER_MAINTENANCE`.
  - When repairs are verified complete, the Laboran marks the incident as `RESOLVED`/`CLOSED`, restoring equipment operational status to `AVAILABLE`.

### FR-08: Dashboard and Administration
- Role-tailored dashboards display relevant operational metrics:
  - **Administrator**: University-wide inventory summary, pending funding proposals, critical incidents across all 6 laboratories.
  - **Laboratory Assistant**: Assigned laboratory metrics, pending reservation queue, active equipment alerts, reagents near expiry or low in stock.
  - **Student / Researcher**: Upcoming approved reservations, pending booking statuses, reported incident resolution updates.
- **Administrative Demo Reset Utility**: Administrators can reset only disposable demonstration or test data to its initial seed state via `POST /admin/reset-demo-data`. The action requires explicit confirmation via a confirmation modal to prevent accidental data erasure. It is not intended for real operational records; ordinary operational records must be retained, archived, or deactivated rather than hard-deleted.

---

## 7. Non-Functional Requirements

### NFR-01: Usability
The user interface must be clean, structured, and accessible to students, laboratory assistants, and faculty staff without requiring technical training. Visual badges and status indicators provide immediate clarity on inventory and booking states.

### NFR-02: Data Integrity & Concurrency Safety
The application must strictly prevent conflicting approved reservations, invalid inventory states, and race conditions. Reservation approvals must utilize SQLite `BEGIN IMMEDIATE` transaction locking with in-transaction conflict queries.

### NFR-03: Security & Access Control
- Access to routes, forms, and actions is enforced server-side through reusable permission dependencies and laboratory/resource-scope checks.
- Signed session cookies must use `HttpOnly=True` and `SameSite="Lax"`, storing only `user_id` and CSRF state. The current role is resolved from the database for each request; role claims in cookies are not trusted. Passwords, password hashes, and sensitive personal data must never be stored in cookies.
- Application secret keys must be loaded securely from environment variables (`SECRET_KEY`), never hardcoded in source code.
- All state-changing HTML form submissions (POST/PUT/DELETE) must incorporate CSRF token protection.

### NFR-04: Maintainability
The application must follow a modular structure separating models, schemas, services, routers, and templates, allowing future expansions without breaking core functionality.

### NFR-05: Responsiveness
The user interface must render cleanly and remain usable on desktop, tablet, and mobile web browsers using Tailwind CSS utility styling.

---

## 8. Data Requirements

The application manages nine primary data entities:

1. **`laboratories`**: The 6 Faculty of Pharmacy laboratory units.
2. **`users`**: System user accounts across all 4 roles.
3. **`user_laboratories`**: M:N junction mapping Laboratory Assistants to assigned laboratories.
4. **`equipment`**: Individual physical assets tracked by unique asset codes.
5. **`reagents`**: Chemical batches, stock quantities, and expiry dates.
6. **`reservations`**: Timeslot booking records with audit timestamps and reviewer notes.
7. **`equipment_incidents`**: Damage and malfunction reports, technical assessments, and responsibility verdicts.
8. **`incident_logs`**: Audit trail timeline of status changes and restriction actions.
9. **`repair_proposals`**: Repair and replacement proposals with separate proposed and final approved funding sources.

---

## 9. MVP Scope and Limitations

### Included in the MVP:
- Four user roles with role-based route protection.
- Demo Login interface with 4 dedicated seeded accounts.
- Six laboratory units pre-populated with fictional sample data.
- Equipment inventory with unique asset codes, condition tracking, and operational statuses.
- Reagent inventory with batch numbers, units, low-stock warnings, and expiration alerts.
- Timeslot-based equipment reservation with 30-minute minimum duration and flexible operating hours.
- Reservation conflict engine with `BEGIN IMMEDIATE` transaction safety and Option A auto-rejection of competing pending slots.
- Blame-free incident reporting with precautionary critical lockout and Laboran manual restriction overrides.
- Incident assessment separating technical responsibility from funding decisions.
- Simulated repair and replacement proposal tracking with Administrator approval workflows.
- Role-tailored dashboards and an Admin-only, explicitly confirmed reset utility for disposable demonstration or test data only.

### Excluded from the MVP:
- Real University of Indonesia Single Sign-On (SSO / LDAP integration).
- Integration with official FFUI accounting, procurement, or ERP databases.
- Automated email, SMS, or WhatsApp notification delivery.
- Reagent borrowing, checkout, usage tracking, or automatic stock decrementing upon reservation.
- Advanced maintenance calibration schedules or live instrument telemetry.
- Direct barcode/QR code camera scanner integration.
- Chemical Safety Data Sheet (MSDS/SDS) document parsing.

---

## 10. Acceptance Criteria

The MVP will be considered fully functional when:

1. Users can authenticate via standard login or the 1-click Demo Login panel for all 4 roles.
2. Administrators can view and manage all six laboratories and execute confirmed resets of disposable demonstration or test data only.
3. Authorized users can perform equipment and reagent inventory operations, observing stock and expiry warning badges.
4. Students and researchers can submit equipment reservation requests meeting the 30-minute minimum and future-time constraints.
5. Ineligible equipment (`OUT_OF_SERVICE`, `UNDER_MAINTENANCE`, or `is_manually_restricted == TRUE`) cannot be reserved or approved.
6. Laboran approval of a reservation atomically transitions the record to `APPROVED` and automatically rejects all overlapping `PENDING` reservations on the same asset with an explanatory note.
7. Exact adjacent non-overlapping reservations are successfully permitted.
8. Users can report equipment damage without automatic blame; critical reports immediately set equipment to `OUT_OF_SERVICE`, while minor reports flag equipment as `NEEDS_INSPECTION`.
9. Laboratory Assistants can verify technical severity, record an independent responsibility verdict, manually restrict equipment, and submit repair/replacement proposals.
10. Administrators can independently approve or reject proposals, adjust funding allocations, and transition equipment back to `AVAILABLE` upon verified repair completion.

---

## 11. Future Development Possibilities

- Configurable laboratory operating hours and holiday schedules.
- Reagent stock movement, usage logs, and automated consumption calculation.
- Chemical safety information and Safety Data Sheet (SDS) management.
- Equipment maintenance and calibration scheduling.
- QR code asset scanning for quick check-ins.
- Cross-laboratory equipment borrowing and transfer workflows.
- Formal procurement and financial approval integration.

---
*End of Product Requirements Document.*