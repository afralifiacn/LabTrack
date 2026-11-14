# LabTrack Walkthrough

A visual tour of LabTrack for reviewers who want to see the application without installing it. Every screenshot comes from the real app running on the seeded demo dataset, after a short scripted story: a student and a researcher book equipment, the Laboran approves a booking, a researcher reports a faulty dissolution tester that the Laboran assesses and proposes to repair, and a student reports a minor spectrophotometer issue that is still awaiting assessment.

All inventory data is fictional. Times are shown in Western Indonesian Time (WIB, UTC+7).

**Contents**

1. [Public pages](#1-public-pages)
2. [Dashboards by role](#2-dashboards-by-role)
3. [Inventory catalogs](#3-inventory-catalogs)
4. [Reservations](#4-reservations)
5. [Incident management](#5-incident-management)
6. [Demo administration](#6-demo-administration)
7. [Regenerating these screenshots](#regenerating-these-screenshots)

## 1. Public pages

### Home page

The main page for everyone, before and after signing in. It introduces LabTrack and the six participating laboratory units of the Faculty of Pharmacy.

![Home page](screenshots/01-home.png)

### Sign in

Email and password sign-in. In demo mode, one-click buttons sign in as each demo role.

![Sign-in page with demo login buttons](screenshots/02-login.png)

## 2. Dashboards by role

Each role sees a dashboard at `/dashboard` scoped to what it is responsible for.

### Administrator

Faculty-wide summary across all six laboratories, critical incidents, and repair or replacement proposals waiting for a funding decision.

![Administrator dashboard](screenshots/03-dashboard-admin.png)

### Laboran (Laboratory Assistant)

Operational view of the assigned laboratories: the reservation review queue, incidents awaiting technical assessment, equipment alerts, and reagent stock and expiry alerts.

![Laboran dashboard](screenshots/04-dashboard-laboran.png)

### Student / Researcher

The member's own approved and pending bookings and the incidents they reported. Members never see other users' bookings or internal assessment details.

![Student dashboard](screenshots/05-dashboard-student.png)

## 3. Inventory catalogs

### Equipment catalog

All equipment across the six laboratories with filters for laboratory, condition, and operational status.

![Equipment catalog](screenshots/06-equipment-catalog.png)

### Equipment details

Asset information, current availability, a shortcut to reserve, and the equipment's incident history.

![Equipment details](screenshots/07-equipment-detail.png)

### Reagent catalog

Reagent batches with quantity, low-stock thresholds, and expiry status (expired, expiring soon, or OK).

![Reagent catalog](screenshots/10-reagent-catalog.png)

## 4. Reservations

### Booking form

Members request a time slot for on-site use of a piece of equipment. Overlapping requests are allowed while pending; the Laboran decides.

![New reservation form](screenshots/08-reservation-form.png)

### Laboran review queue

Pending requests for the Laboran's laboratories. Approving one automatically rejects any overlapping pending request for the same equipment.

![Reservation review queue](screenshots/09-reservation-review.png)

## 5. Incident management

### Reporting an incident

Blame-free reporting: anyone who uses equipment can report a problem. A report immediately flags the equipment for inspection, or takes it out of service when critical.

![Incident report form](screenshots/11-incident-report.png)

### Laboran technical assessment

The Laboran records technical findings, the verified severity, and an internal responsibility verdict, and can manually restrict the equipment.

![Incident awaiting technical assessment](screenshots/12-incident-assessment.png)

### Administrator funding decision

After assessment, the Laboran proposes a repair or replacement with an estimated cost and funding source. The Administrator approves it with a final cost and funding source, recorded separately from the proposal, or rejects it.

![Repair proposal awaiting the Administrator's decision](screenshots/13-repair-proposal-decision.png)

## 6. Demo administration

### Demo data reset

Administrators can restore a disposable demo database to its seeded state after typing `RESET` to confirm. It is disabled by default and always refused for the protected `labtrack.db`.

![Demo data reset](screenshots/14-demo-reset.png)

## Regenerating these screenshots

The screenshots are produced by [`scripts/capture_screenshots.py`](../scripts/capture_screenshots.py). The script builds a throwaway demo database, runs the app on a free local port, plays the scripted story through the real UI, and saves every page to `docs/screenshots/`. It never touches `labtrack.db` or your own demo database.

Playwright is a developer-only dependency and is not part of `requirements.txt`:

```sh
pip install playwright
python -m playwright install chromium
python scripts/capture_screenshots.py
```

Date and number inputs follow the capturing computer's regional format; these were captured with Indonesian settings.
