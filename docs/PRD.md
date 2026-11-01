# LabTrack — Product Requirements Document (PRD)

**Version:** 0.2  
**Date:** November 1, 2026  
**Project type:** Individual Pharmacy AI Project  
**Application type:** Web Application

## 1. Project Overview

LabTrack is a centralized Laboratory Equipment & Reagent Management System designed to support teaching and research laboratory operations across multiple laboratories within one university.

The application provides a platform for managing laboratory equipment, reagent inventories, equipment reservations, equipment damage incidents, and repair or replacement monitoring.

LabTrack aims to improve resource visibility, inventory organization, reservation coordination, equipment accountability, and administrative efficiency.

## 2. Problem Statement

Laboratories manage various resources, including equipment, instruments, chemicals, and reagents. Managing these resources across multiple laboratories can become challenging when inventory records, reservations, and equipment incidents are documented separately.

Potential operational problems include:

- Difficulty monitoring equipment availability.
- Reservation conflicts caused by decentralized scheduling through informal communication channels.
- Limited visibility of reagent quantities and expiration dates.
- Difficulty documenting damaged equipment and tracking its resolution.
- Complicated repair or replacement processes, particularly for expensive equipment or components requiring institutional approval.
- Limited visibility of laboratory resources across different departments.

LabTrack aims to address these challenges through a centralized digital management platform.

These are proposed problems for the prototype and have not yet been verified through a formal operational assessment of the university laboratories.

## 3. Project Objectives

1. Centralize laboratory equipment and reagent inventory records.
2. Improve equipment reservation coordination and prevent scheduling conflicts.
3. Facilitate documentation and monitoring of equipment damage incidents.
4. Track equipment repair and replacement proposals, including approval status.
5. Monitor reagent quantities, batches, and expiration dates.
6. Provide laboratory-specific and university-wide resource monitoring.

## 4. Target Users

| User role | Main responsibilities |
|---|---|
| University Administrator | Manage laboratories, users, and university-wide resources and oversee incident resolutions |
| Laboratory Assistant | Manage assigned laboratory inventory, reservations, and equipment incidents |
| Student | View equipment availability, submit reservations, and report equipment incidents |
| Researcher | Access laboratory resources, submit reservations, and report equipment incidents |

## 5. Laboratory Structure

The initial prototype will represent six laboratory units at the Faculty of Pharmacy, Universitas Indonesia:

1. Laboratorium Farmakologi – Farmasi Klinik
2. Laboratorium Farmasetika dan Teknologi Farmasi
3. Laboratorium Farmasi Klinis dan Farmasi Sosial
4. Laboratorium Kimia Farmasi-Medisinal dan Bioanalisis
5. Laboratorium Mikrobiologi dan Bioteknologi Farmasi
6. Laboratorium Fitokimia dan Farmakognosi

Each laboratory will have its own equipment inventory, reagent inventory, reservation records, and incident records.

## 6. Functional Requirements

### FR-01: User Management and Access Control

- Users can log in to the application.
- The application distinguishes four user roles.
- Access to features and laboratory records depends on user permissions.

### FR-02: Laboratory Management

- Administrators can manage laboratory records.
- Each laboratory has separate equipment and reagent inventories.
- Users can access laboratories according to their assigned permissions.

### FR-03: Equipment Management

- Authorized users can add, view, edit, and manage equipment records.
- Equipment records include equipment name, identification code, laboratory, quantity, condition, storage location, and availability status.
- Users can search and filter equipment records.
- Equipment status should reflect relevant reservations and reported incidents.

### FR-04: Reagent Management

- Authorized users can add, view, edit, and manage reagent records.
- Reagent records include reagent name, batch number, quantity, unit, laboratory, storage location, and expiration date.
- Users can search and filter reagent records.
- The application identifies reagents with low stock or approaching expiration dates.

### FR-05: Equipment Reservation Management

- Students and researchers can submit equipment reservation requests.
- Reservation requests include the selected equipment, laboratory, intended date, and time.
- Laboratory assistants can approve or reject requests for their assigned laboratories.
- The application checks equipment availability before confirming reservations.
- Conflicting approved reservations must not be allowed.
- Users can view their reservation status and upcoming reservations.

### FR-06: Equipment Incident Management

- Authorized users can report damaged, broken, or malfunctioning equipment.
- Incident reports include equipment identification, laboratory, date, description, reporter, and supporting documentation where available.
- Laboratory assistants can review and update incident records.
- The application can record assessment findings and proposed responsible parties, where applicable.
- The application tracks incident status and resolution progress.

### FR-07: Equipment Repair and Replacement Tracking

- Equipment incidents can have proposed resolutions, including repair, individual replacement, laboratory-funded replacement, or institutionally funded replacement.
- The application records estimated costs where applicable.
- Incidents requiring administrative or institutional approval can be marked as awaiting approval.
- Authorized administrators can record approval or rejection decisions.
- The application tracks the progress of approved repairs or replacements.
- Resolved incidents can be closed and linked to updated equipment records.

### FR-08: Dashboard and Notifications

- The dashboard displays relevant laboratory resource information.
- Administrators can view university-wide summaries.
- Laboratory assistants can view summaries for assigned laboratories.
- The dashboard highlights low-stock reagents, approaching expiration dates, pending reservations, and unresolved equipment incidents.

## 7. Non-Functional Requirements

### NFR-01: Usability
The interface should be intuitive, organized, and accessible to users with different levels of technical experience.

### NFR-02: Data Integrity
The application should prevent conflicting reservations, invalid inventory quantities, and inconsistent equipment status records.

### NFR-03: Access Control
Users should only be able to perform actions permitted by their assigned roles and laboratory access.

### NFR-04: Maintainability
The application should use a modular structure that allows future features and modifications without unnecessarily affecting existing functionality.

### NFR-05: Responsiveness
The application should provide a usable interface on common desktop and mobile screen sizes.

## 8. Data Requirements

The application will manage the following primary data entities:

- Users
- Laboratories
- Equipment
- Reagents
- Reservations
- Equipment Incidents
- Repair and Replacement Proposals

Relationships include:

- Each laboratory can contain multiple equipment and reagent records.
- Each reservation is associated with a user, equipment item, and requested time.
- Each incident is associated with an equipment item, laboratory, and reporting user.
- Each incident may have one or more proposed resolution records.
- Each resolution proposal can have an approval status and estimated cost.

## 9. MVP Scope and Limitations

**Included in the MVP:**

- Four user roles.
- Six laboratory units with fictional sample inventory data.
- Equipment inventory management.
- Reagent inventory management.
- Equipment reservation and approval.
- Basic reservation conflict prevention.
- Equipment incident reporting and monitoring.
- Basic repair and replacement proposal tracking.
- Dashboard with inventory alerts and pending activities.

**Excluded from the initial MVP:**

- Real university authentication integration.
- Actual FFUI inventory database integration.
- Automated email or WhatsApp notifications.
- Full financial and procurement management.
- Advanced maintenance scheduling and calibration management.
- Direct integration with laboratory instruments.
- Complex chemical hazard and regulatory compliance management.

All initial inventory records will use fictional sample data.

The incident management module will simulate administrative approval workflows. It will not represent an actual university financial or procurement approval system.

## 10. Acceptance Criteria

The MVP will be considered functional when:

1. Users can log in and access features according to their roles.
2. Administrators can manage all six laboratories.
3. Authorized users can perform basic equipment and reagent inventory operations.
4. Students and researchers can submit equipment reservation requests.
5. Laboratory assistants can approve or reject reservation requests.
6. The application prevents overlapping approved reservations for the same equipment.
7. Users can report equipment damage incidents.
8. Authorized users can review incidents and record proposed resolutions.
9. The application can track repair or replacement approval statuses.
10. The dashboard displays relevant inventory alerts, reservation activities, and unresolved incidents.

## 11. Future Development Possibilities

- Equipment maintenance and calibration scheduling.
- Reagent stock movement and usage tracking.
- Chemical safety information and Safety Data Sheet management.
- Advanced usage analytics.
- QR code-based equipment identification.
- Cross-laboratory equipment transfers.
- More detailed procurement and financial approval integration.
