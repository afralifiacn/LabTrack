import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

import app.services.incidents as incidents_module
from app.core.database import Base, create_database_engine
from app.models import (
    Equipment,
    EquipmentCondition,
    EquipmentIncident,
    FundingSource,
    IncidentActionType,
    IncidentLog,
    IncidentSeverity,
    IncidentStatus,
    InventoryAudit,
    Laboratory,
    OperationalStatus,
    ProposalApprovalStatus,
    RepairProposal,
    Reservation,
    ReservationStatus,
    ResolutionType,
    ResponsibilityVerdict,
    User,
    UserLaboratory,
    UserRole,
)
from app.services.incidents import (
    approve_repair_proposal,
    assess_incident,
    complete_incident,
    create_incident,
    create_repair_proposal,
    evaluate_equipment_status,
    reject_repair_proposal,
    restrict_incident_equipment,
    restore_incident_equipment,
)
from app.services.inventory import update_equipment


NOW = datetime(2026, 11, 13, 0, 0, tzinfo=timezone.utc)
HISTORICAL_WIB = "2026-11-01T09:30"
HISTORICAL_UTC = datetime(2026, 11, 1, 2, 30, tzinfo=timezone.utc)


class IncidentServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_database_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        self._seed()

    def tearDown(self) -> None:
        self.session.close()
        self.engine.dispose()

    def _seed(self) -> None:
        laboratories = [
            Laboratory(
                name=f"Laboratory {index}",
                code=f"LAB-{index}",
                room_location=f"Room {index}",
            )
            for index in range(1, 3)
        ]
        self.session.add_all(laboratories)
        self.session.flush()
        self.laboratory_ids = [laboratory.id for laboratory in laboratories]

        roles = {
            "admin": UserRole.ADMIN,
            "laboran": UserRole.LAB_ASSISTANT,
            "student": UserRole.STUDENT,
            "researcher": UserRole.RESEARCHER,
        }
        users = {
            key: User(
                name=key,
                email=f"{key}@incident-service.test",
                password_hash="not-used-by-incident-tests",
                role=role,
            )
            for key, role in roles.items()
        }
        self.session.add_all(users.values())
        self.session.flush()
        self.session.add(
            UserLaboratory(
                user_id=users["laboran"].id,
                laboratory_id=laboratories[0].id,
            )
        )
        self.user_ids = {key: user.id for key, user in users.items()}

        equipment = {
            "available": self._equipment("EQ-AVAILABLE", "Available Analyzer", 1),
            "second_lab": self._equipment("EQ-SECOND", "Second Lab Analyzer", 2),
            "restricted": self._equipment(
                "EQ-RESTRICTED",
                "Restricted Analyzer",
                1,
                operational_status=OperationalStatus.OUT_OF_SERVICE.value,
                is_manually_restricted=True,
            ),
            "archived": self._equipment(
                "EQ-ARCHIVED",
                "Archived Analyzer",
                1,
                archived=True,
            ),
        }
        self.session.add_all(equipment.values())
        self.session.commit()
        self.equipment_ids = {
            key: value.id for key, value in equipment.items()
        }

    def _equipment(
        self,
        asset_code: str,
        name: str,
        laboratory_index: int,
        *,
        operational_status: str = OperationalStatus.AVAILABLE.value,
        is_manually_restricted: bool = False,
        archived: bool = False,
    ) -> Equipment:
        return Equipment(
            laboratory_id=self.laboratory_ids[laboratory_index - 1],
            asset_code=asset_code,
            name=name,
            storage_location=f"Bench {laboratory_index}",
            condition=EquipmentCondition.GOOD.value,
            operational_status=operational_status,
            is_manually_restricted=is_manually_restricted,
            archived_at=NOW - timedelta(days=1) if archived else None,
            archived_by_id=self.user_ids["admin"] if archived else None,
        )

    def _actor(self, key: str) -> User:
        return self.session.get(User, self.user_ids[key])

    def _equipment_record(self, key: str) -> Equipment:
        return self.session.get(
            Equipment,
            self.equipment_ids[key],
            populate_existing=True,
        )

    def _open_incident(
        self,
        equipment_key: str,
        *,
        severity: str,
        status: str = IncidentStatus.REPORTED.value,
        approved_repair: bool = False,
    ) -> EquipmentIncident:
        equipment = self._equipment_record(equipment_key)
        incident = EquipmentIncident(
            equipment_id=equipment.id,
            laboratory_id=equipment.laboratory_id,
            reported_by_id=self.user_ids["student"],
            incident_date=HISTORICAL_UTC,
            initial_severity=severity,
            description="Seeded incident.",
            status=status,
            responsibility_verdict=ResponsibilityVerdict.PENDING_ASSESSMENT.value,
        )
        self.session.add(incident)
        self.session.flush()
        if approved_repair:
            self.session.add(
                RepairProposal(
                    incident_id=incident.id,
                    proposed_resolution_type=ResolutionType.VENDOR_SERVICE.value,
                    proposed_estimated_cost=100000.0,
                    proposed_funding_source=FundingSource.LAB_BUDGET.value,
                    proposal_notes="Seeded approved repair.",
                    created_by_id=self.user_ids["laboran"],
                    approval_status=ProposalApprovalStatus.APPROVED.value,
                )
            )
        self.session.commit()
        return incident

    def _report(
        self,
        equipment_key: str,
        *,
        severity: str = IncidentSeverity.MINOR.value,
        actor_key: str = "student",
        incident_date: str = HISTORICAL_WIB,
    ) -> EquipmentIncident:
        return create_incident(
            self.session,
            self._actor(actor_key),
            equipment_id=self.equipment_ids[equipment_key],
            incident_date=incident_date,
            initial_severity=severity,
            description="Unexpected fault during routine use.",
            now=NOW,
        )

    def _assess(
        self,
        incident: EquipmentIncident,
        *,
        findings: str = "Diagnostic review completed.",
        severity: str = IncidentSeverity.MINOR.value,
        verdict: str = ResponsibilityVerdict.NORMAL_WEAR_AND_TEAR.value,
        notes: str | None = None,
        actor_key: str = "laboran",
        now: datetime = NOW,
    ) -> EquipmentIncident:
        return assess_incident(
            self.session,
            self._actor(actor_key),
            incident_id=incident.id,
            technical_findings=findings,
            verified_severity=severity,
            responsibility_verdict=verdict,
            responsibility_notes=notes,
            now=now,
        )

    def _restrict(
        self,
        incident: EquipmentIncident,
        *,
        reason: str = "Operational safety concern.",
        actor_key: str = "laboran",
        now: datetime = NOW,
    ) -> EquipmentIncident:
        return restrict_incident_equipment(
            self.session,
            self._actor(actor_key),
            incident_id=incident.id,
            reason=reason,
            now=now,
        )

    def _restore(
        self,
        incident: EquipmentIncident,
        *,
        note: str | None = None,
        actor_key: str = "laboran",
        now: datetime = NOW,
    ) -> EquipmentIncident:
        return restore_incident_equipment(
            self.session,
            self._actor(actor_key),
            incident_id=incident.id,
            note=note,
            now=now,
        )

    def _assessed_incident(
        self,
        equipment_key: str = "available",
        *,
        severity: str = IncidentSeverity.MINOR.value,
        verdict: str = ResponsibilityVerdict.NORMAL_WEAR_AND_TEAR.value,
        actor_key: str = "laboran",
    ) -> EquipmentIncident:
        incident = self._open_incident(equipment_key, severity=severity)
        self._assess(
            incident,
            severity=severity,
            verdict=verdict,
            actor_key=actor_key,
        )
        return incident

    def _propose(
        self,
        incident: EquipmentIncident,
        *,
        resolution_type: str = ResolutionType.INTERNAL_REPAIR.value,
        notes: str = "Replace the failed controller board.",
        cost: float = 100000.0,
        funding_source: str = FundingSource.LAB_BUDGET.value,
        actor_key: str = "laboran",
        now: datetime = NOW,
    ) -> RepairProposal:
        return create_repair_proposal(
            self.session,
            self._actor(actor_key),
            incident_id=incident.id,
            proposed_resolution_type=resolution_type,
            proposal_notes=notes,
            proposed_estimated_cost=cost,
            proposed_funding_source=funding_source,
            now=now,
        )

    def _approve(
        self,
        incident: EquipmentIncident,
        proposal: RepairProposal,
        *,
        cost: float = 100000.0,
        funding_source: str = FundingSource.LAB_BUDGET.value,
        admin_notes: str | None = None,
        actor_key: str = "admin",
        now: datetime = NOW,
    ) -> RepairProposal:
        return approve_repair_proposal(
            self.session,
            self._actor(actor_key),
            incident_id=incident.id,
            proposal_id=proposal.id,
            final_approved_cost=cost,
            final_funding_source=funding_source,
            admin_notes=admin_notes,
            now=now,
        )

    def _reject(
        self,
        incident: EquipmentIncident,
        proposal: RepairProposal,
        *,
        reason: str = "Budget is not available this period.",
        actor_key: str = "admin",
        now: datetime = NOW,
    ) -> RepairProposal:
        return reject_repair_proposal(
            self.session,
            self._actor(actor_key),
            incident_id=incident.id,
            proposal_id=proposal.id,
            rejection_reason=reason,
            now=now,
        )

    def _complete(
        self,
        incident: EquipmentIncident,
        *,
        final_condition: str = EquipmentCondition.GOOD.value,
        resolution_notes: str = "Repair verified and calibration passed.",
        resolution_type: str | None = None,
        actor_key: str = "laboran",
        now: datetime = NOW,
    ) -> EquipmentIncident:
        return complete_incident(
            self.session,
            self._actor(actor_key),
            incident_id=incident.id,
            final_condition=final_condition,
            resolution_notes=resolution_notes,
            resolution_type=resolution_type,
            now=now,
        )

    def _logs(self, incident_id: int) -> list[IncidentLog]:
        return list(
            self.session.scalars(
                select(IncidentLog)
                .where(IncidentLog.incident_id == incident_id)
                .order_by(IncidentLog.id)
            ).all()
        )

    def _incident_count(self) -> int:
        return self.session.scalar(select(func.count()).select_from(EquipmentIncident))

    def _log_count(self) -> int:
        return self.session.scalar(select(func.count()).select_from(IncidentLog))

    def _audit_count(self) -> int:
        return self.session.scalar(select(func.count()).select_from(InventoryAudit))

    def _proposal_count(self) -> int:
        return self.session.scalar(select(func.count()).select_from(RepairProposal))

    def _reservation_count(self) -> int:
        return self.session.scalar(select(func.count()).select_from(Reservation))

    def _failing_append(self, failing_action: IncidentActionType):
        original_append = incidents_module._append_log

        def append(db, incident, actor, action_type, summary, timestamp):
            if action_type == failing_action:
                raise RuntimeError("forced log failure")
            return original_append(db, incident, actor, action_type, summary, timestamp)

        return append

    def test_minor_incident_reporting_flags_inspection(self) -> None:
        incident = self._report(
            "available",
            severity=IncidentSeverity.MINOR.value,
        )

        self.assertEqual(incident.status, IncidentStatus.REPORTED.value)
        self.assertEqual(incident.initial_severity, IncidentSeverity.MINOR.value)
        self.assertEqual(incident.laboratory_id, self.laboratory_ids[0])
        self.assertEqual(incident.reported_by_id, self.user_ids["student"])
        self.assertEqual(
            self._equipment_record("available").operational_status,
            OperationalStatus.NEEDS_INSPECTION.value,
        )
        logs = self._logs(incident.id)
        self.assertEqual(
            [log.action_type for log in logs],
            [
                IncidentActionType.REPORTED.value,
                IncidentActionType.FLAGGED_INSPECTION.value,
            ],
        )
        self.assertEqual(self._audit_count(), 0)

    def test_moderate_incident_reporting_flags_inspection(self) -> None:
        incident = self._report(
            "available",
            severity=IncidentSeverity.MODERATE.value,
        )

        self.assertEqual(incident.initial_severity, IncidentSeverity.MODERATE.value)
        self.assertEqual(
            self._equipment_record("available").operational_status,
            OperationalStatus.NEEDS_INSPECTION.value,
        )
        self.assertEqual(
            self._logs(incident.id)[-1].action_type,
            IncidentActionType.FLAGGED_INSPECTION.value,
        )

    def test_critical_incident_reporting_restricts_equipment(self) -> None:
        incident = self._report(
            "available",
            severity=IncidentSeverity.CRITICAL.value,
        )

        self.assertEqual(
            self._equipment_record("available").operational_status,
            OperationalStatus.OUT_OF_SERVICE.value,
        )
        logs = self._logs(incident.id)
        self.assertEqual(
            [log.action_type for log in logs],
            [
                IncidentActionType.REPORTED.value,
                IncidentActionType.AUTO_RESTRICTED.value,
            ],
        )

    def test_reporting_is_blame_free(self) -> None:
        incident = self._report("available")

        self.assertIsNone(incident.responsible_party_id)
        self.assertIsNone(incident.responsibility_determined_by_id)
        self.assertIsNone(incident.responsibility_notes)
        self.assertEqual(
            incident.responsibility_verdict,
            ResponsibilityVerdict.PENDING_ASSESSMENT.value,
        )

    def test_each_permitted_role_can_report_incidents(self) -> None:
        for index, actor_key in enumerate(
            ("admin", "laboran", "student", "researcher"),
            start=1,
        ):
            laboratory_index = 1 if actor_key in ("admin", "laboran") else 2
            equipment = self._equipment(
                f"EQ-ROLE-{index}",
                f"Role {actor_key} Analyzer",
                laboratory_index,
            )
            self.session.add(equipment)
            self.session.commit()

            incident = create_incident(
                self.session,
                self._actor(actor_key),
                equipment_id=equipment.id,
                incident_date=HISTORICAL_WIB,
                initial_severity=IncidentSeverity.MINOR.value,
                description=f"Reported by {actor_key}.",
                now=NOW,
            )

            self.assertEqual(incident.reported_by_id, self.user_ids[actor_key])
            self.assertEqual(incident.equipment_id, equipment.id)

    def test_historical_wib_incident_date_is_stored_in_utc(self) -> None:
        incident = self._report("available", incident_date=HISTORICAL_WIB)

        self.assertEqual(incident.incident_date, HISTORICAL_UTC)
        self.assertEqual(
            incident.incident_date.astimezone(timezone.utc),
            HISTORICAL_UTC,
        )

    def test_future_incident_date_is_rejected(self) -> None:
        with self.assertRaises(HTTPException) as context:
            self._report("available", incident_date="2026-11-14T00:00")

        self.assertEqual(context.exception.status_code, 422)
        self.assertEqual(self._incident_count(), 0)
        self.assertEqual(
            self._equipment_record("available").operational_status,
            OperationalStatus.AVAILABLE.value,
        )

    def test_archived_equipment_is_rejected(self) -> None:
        with self.assertRaises(HTTPException) as context:
            self._report("archived", actor_key="admin")

        self.assertEqual(context.exception.status_code, 409)
        self.assertEqual(self._incident_count(), 0)
        self.assertEqual(self._log_count(), 0)

    def test_out_of_scope_equipment_is_rejected(self) -> None:
        with self.assertRaises(HTTPException) as context:
            self._report("second_lab", actor_key="laboran")

        self.assertEqual(context.exception.status_code, 404)
        self.assertEqual(self._incident_count(), 0)
        self.assertEqual(self._log_count(), 0)

    def test_minor_incident_does_not_downgrade_critical_restriction(self) -> None:
        self._open_incident("available", severity=IncidentSeverity.CRITICAL.value)
        equipment = self._equipment_record("available")
        equipment.operational_status = OperationalStatus.OUT_OF_SERVICE.value
        self.session.commit()

        self._report("available", severity=IncidentSeverity.MINOR.value)

        self.assertEqual(
            self._equipment_record("available").operational_status,
            OperationalStatus.OUT_OF_SERVICE.value,
        )

    def test_minor_incident_does_not_downgrade_active_maintenance(self) -> None:
        self._open_incident(
            "available",
            severity=IncidentSeverity.MODERATE.value,
            status=IncidentStatus.REPAIR_IN_PROGRESS.value,
            approved_repair=True,
        )
        equipment = self._equipment_record("available")
        equipment.operational_status = OperationalStatus.UNDER_MAINTENANCE.value
        self.session.commit()

        self._report("available", severity=IncidentSeverity.MINOR.value)

        self.assertEqual(
            self._equipment_record("available").operational_status,
            OperationalStatus.UNDER_MAINTENANCE.value,
        )

    def test_critical_incident_preserves_active_maintenance(self) -> None:
        self._open_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
            status=IncidentStatus.REPAIR_IN_PROGRESS.value,
            approved_repair=True,
        )
        equipment = self._equipment_record("available")
        equipment.operational_status = OperationalStatus.UNDER_MAINTENANCE.value
        self.session.commit()

        self._report("available", severity=IncidentSeverity.CRITICAL.value)

        self.assertEqual(
            self._equipment_record("available").operational_status,
            OperationalStatus.UNDER_MAINTENANCE.value,
        )

    def test_status_derivation_considers_all_open_incidents(self) -> None:
        self._open_incident("available", severity=IncidentSeverity.MINOR.value)
        self._report("available", severity=IncidentSeverity.MINOR.value)
        self.assertEqual(
            self._equipment_record("available").operational_status,
            OperationalStatus.NEEDS_INSPECTION.value,
        )

        self._report("available", severity=IncidentSeverity.CRITICAL.value)
        self.assertEqual(
            self._equipment_record("available").operational_status,
            OperationalStatus.OUT_OF_SERVICE.value,
        )

        evaluation = evaluate_equipment_status(
            self.session,
            self._equipment_record("available"),
        )
        self.assertEqual(
            evaluation.derived_status,
            OperationalStatus.OUT_OF_SERVICE.value,
        )
        self.assertTrue(evaluation.is_constrained)

    def test_closed_incident_is_not_considered_open(self) -> None:
        closed = self._open_incident(
            "available",
            severity=IncidentSeverity.CRITICAL.value,
            status=IncidentStatus.CLOSED.value,
        )
        self.assertIsNotNone(closed.id)

        evaluation = evaluate_equipment_status(
            self.session,
            self._equipment_record("available"),
        )

        self.assertEqual(
            evaluation.derived_status,
            OperationalStatus.AVAILABLE.value,
        )
        self.assertFalse(evaluation.is_constrained)

    def test_manual_restriction_is_never_automatically_cleared(self) -> None:
        self._report("restricted", severity=IncidentSeverity.MINOR.value)

        equipment = self._equipment_record("restricted")
        self.assertIs(equipment.is_manually_restricted, True)
        self.assertEqual(
            equipment.operational_status,
            OperationalStatus.OUT_OF_SERVICE.value,
        )

    def test_incident_equipment_and_logs_roll_back_together(self) -> None:
        with patch.object(
            Session,
            "commit",
            side_effect=RuntimeError("forced commit failure"),
        ):
            with self.assertRaises(RuntimeError):
                self._report("available", severity=IncidentSeverity.CRITICAL.value)

        self.assertEqual(self._incident_count(), 0)
        self.assertEqual(self._log_count(), 0)
        self.assertEqual(
            self._equipment_record("available").operational_status,
            OperationalStatus.AVAILABLE.value,
        )

    def test_inventory_guard_blocks_clearing_manual_restriction(self) -> None:
        with self.assertRaises(HTTPException) as context:
            update_equipment(
                self.session,
                self._actor("admin"),
                self.equipment_ids["restricted"],
                operational_status=OperationalStatus.AVAILABLE,
            )

        self.assertEqual(context.exception.status_code, 409)
        self.assertEqual(
            self._equipment_record("restricted").operational_status,
            OperationalStatus.OUT_OF_SERVICE.value,
        )
        self.assertEqual(self._audit_count(), 0)

    def test_inventory_guard_blocks_bypassing_open_incident(self) -> None:
        self._report("available", severity=IncidentSeverity.MINOR.value)

        with self.assertRaises(HTTPException) as context:
            update_equipment(
                self.session,
                self._actor("admin"),
                self.equipment_ids["available"],
                operational_status=OperationalStatus.AVAILABLE,
            )

        self.assertEqual(context.exception.status_code, 409)
        self.assertEqual(
            self._equipment_record("available").operational_status,
            OperationalStatus.NEEDS_INSPECTION.value,
        )

    def test_inventory_guard_blocks_bypassing_active_repair(self) -> None:
        self._open_incident(
            "available",
            severity=IncidentSeverity.MODERATE.value,
            status=IncidentStatus.REPAIR_IN_PROGRESS.value,
            approved_repair=True,
        )
        equipment = self._equipment_record("available")
        equipment.operational_status = OperationalStatus.UNDER_MAINTENANCE.value
        self.session.commit()

        with self.assertRaises(HTTPException) as context:
            update_equipment(
                self.session,
                self._actor("admin"),
                self.equipment_ids["available"],
                operational_status=OperationalStatus.AVAILABLE,
            )

        self.assertEqual(context.exception.status_code, 409)
        self.assertEqual(
            self._equipment_record("available").operational_status,
            OperationalStatus.UNDER_MAINTENANCE.value,
        )

    def test_inventory_guard_preserves_unrelated_and_unconstrained_edits(self) -> None:
        updated = update_equipment(
            self.session,
            self._actor("admin"),
            self.equipment_ids["available"],
            name="Renamed Analyzer",
            operational_status=OperationalStatus.NEEDS_INSPECTION,
        )

        self.assertEqual(updated.name, "Renamed Analyzer")
        self.assertEqual(
            updated.operational_status,
            OperationalStatus.NEEDS_INSPECTION.value,
        )
        self.assertEqual(self._audit_count(), 1)

        restricted = update_equipment(
            self.session,
            self._actor("admin"),
            self.equipment_ids["restricted"],
            name="Renamed Restricted Analyzer",
        )
        self.assertEqual(restricted.name, "Renamed Restricted Analyzer")
        self.assertEqual(
            restricted.operational_status,
            OperationalStatus.OUT_OF_SERVICE.value,
        )


    def _add_equipment(
        self,
        asset_code: str,
        *,
        operational_status: str,
        is_manually_restricted: bool = False,
    ) -> Equipment:
        equipment = self._equipment(
            asset_code,
            f"{asset_code} Analyzer",
            1,
            operational_status=operational_status,
            is_manually_restricted=is_manually_restricted,
        )
        self.session.add(equipment)
        self.session.commit()
        return equipment

    def _assert_preserved_without_status_log(
        self,
        incident: EquipmentIncident,
        equipment: Equipment,
        expected_status: str,
    ) -> None:
        self.session.refresh(equipment)
        self.assertEqual(equipment.operational_status, expected_status)
        self.assertEqual(
            [log.action_type for log in self._logs(incident.id)],
            [IncidentActionType.REPORTED.value],
        )

    def test_minor_report_preserves_existing_out_of_service(self) -> None:
        equipment = self._add_equipment(
            "EQ-PRESERVE-OOS-MINOR",
            operational_status=OperationalStatus.OUT_OF_SERVICE.value,
        )

        incident = create_incident(
            self.session,
            self._actor("student"),
            equipment_id=equipment.id,
            incident_date=HISTORICAL_WIB,
            initial_severity=IncidentSeverity.MINOR.value,
            description="Minor fault on restricted equipment.",
            now=NOW,
        )

        self._assert_preserved_without_status_log(
            incident,
            equipment,
            OperationalStatus.OUT_OF_SERVICE.value,
        )
        self.assertFalse(equipment.is_manually_restricted)

    def test_moderate_report_preserves_existing_out_of_service(self) -> None:
        equipment = self._add_equipment(
            "EQ-PRESERVE-OOS-MODERATE",
            operational_status=OperationalStatus.OUT_OF_SERVICE.value,
        )

        incident = create_incident(
            self.session,
            self._actor("student"),
            equipment_id=equipment.id,
            incident_date=HISTORICAL_WIB,
            initial_severity=IncidentSeverity.MODERATE.value,
            description="Moderate fault on restricted equipment.",
            now=NOW,
        )

        self._assert_preserved_without_status_log(
            incident,
            equipment,
            OperationalStatus.OUT_OF_SERVICE.value,
        )
        self.assertFalse(equipment.is_manually_restricted)

    def test_minor_report_preserves_existing_under_maintenance(self) -> None:
        equipment = self._add_equipment(
            "EQ-PRESERVE-MAINT-MINOR",
            operational_status=OperationalStatus.UNDER_MAINTENANCE.value,
        )

        incident = create_incident(
            self.session,
            self._actor("student"),
            equipment_id=equipment.id,
            incident_date=HISTORICAL_WIB,
            initial_severity=IncidentSeverity.MINOR.value,
            description="Minor fault during maintenance.",
            now=NOW,
        )

        self._assert_preserved_without_status_log(
            incident,
            equipment,
            OperationalStatus.UNDER_MAINTENANCE.value,
        )
        self.assertFalse(equipment.is_manually_restricted)

    def test_moderate_report_preserves_existing_under_maintenance(self) -> None:
        equipment = self._add_equipment(
            "EQ-PRESERVE-MAINT-MODERATE",
            operational_status=OperationalStatus.UNDER_MAINTENANCE.value,
        )

        incident = create_incident(
            self.session,
            self._actor("student"),
            equipment_id=equipment.id,
            incident_date=HISTORICAL_WIB,
            initial_severity=IncidentSeverity.MODERATE.value,
            description="Moderate fault during maintenance.",
            now=NOW,
        )

        self._assert_preserved_without_status_log(
            incident,
            equipment,
            OperationalStatus.UNDER_MAINTENANCE.value,
        )
        self.assertFalse(equipment.is_manually_restricted)

    def test_critical_report_still_applies_precedence_to_preserved_status(self) -> None:
        equipment = self._add_equipment(
            "EQ-PRESERVE-CRITICAL",
            operational_status=OperationalStatus.UNDER_MAINTENANCE.value,
        )

        incident = create_incident(
            self.session,
            self._actor("student"),
            equipment_id=equipment.id,
            incident_date=HISTORICAL_WIB,
            initial_severity=IncidentSeverity.CRITICAL.value,
            description="Critical fault during maintenance.",
            now=NOW,
        )

        self.session.refresh(equipment)
        self.assertEqual(
            equipment.operational_status,
            OperationalStatus.OUT_OF_SERVICE.value,
        )
        self.assertEqual(
            [log.action_type for log in self._logs(incident.id)],
            [
                IncidentActionType.REPORTED.value,
                IncidentActionType.AUTO_RESTRICTED.value,
            ],
        )

    def test_active_approved_repair_still_wins_for_preserved_status(self) -> None:
        self._open_incident(
            "available",
            severity=IncidentSeverity.MODERATE.value,
            status=IncidentStatus.REPAIR_IN_PROGRESS.value,
            approved_repair=True,
        )
        equipment = self._equipment_record("available")
        equipment.operational_status = OperationalStatus.OUT_OF_SERVICE.value
        self.session.commit()

        incident = create_incident(
            self.session,
            self._actor("student"),
            equipment_id=equipment.id,
            incident_date=HISTORICAL_WIB,
            initial_severity=IncidentSeverity.MINOR.value,
            description="Minor fault while repair is active.",
            now=NOW,
        )

        self.session.refresh(equipment)
        self.assertEqual(
            equipment.operational_status,
            OperationalStatus.UNDER_MAINTENANCE.value,
        )
        self.assertEqual(
            [log.action_type for log in self._logs(incident.id)],
            [
                IncidentActionType.REPORTED.value,
                IncidentActionType.EQUIPMENT_STATUS_CHANGED.value,
            ],
        )

    def test_manual_restriction_is_unchanged_by_preservation(self) -> None:
        equipment = self._add_equipment(
            "EQ-PRESERVE-MANUAL",
            operational_status=OperationalStatus.OUT_OF_SERVICE.value,
            is_manually_restricted=True,
        )

        incident = create_incident(
            self.session,
            self._actor("student"),
            equipment_id=equipment.id,
            incident_date=HISTORICAL_WIB,
            initial_severity=IncidentSeverity.MINOR.value,
            description="Minor fault on manually restricted equipment.",
            now=NOW,
        )

        self._assert_preserved_without_status_log(
            incident,
            equipment,
            OperationalStatus.OUT_OF_SERVICE.value,
        )
        self.assertIs(equipment.is_manually_restricted, True)

    def test_non_restrictive_status_follows_normal_derivation(self) -> None:
        equipment = self._add_equipment(
            "EQ-NORMAL-DERIVATION",
            operational_status=OperationalStatus.AVAILABLE.value,
        )

        incident = create_incident(
            self.session,
            self._actor("student"),
            equipment_id=equipment.id,
            incident_date=HISTORICAL_WIB,
            initial_severity=IncidentSeverity.MINOR.value,
            description="Minor fault on available equipment.",
            now=NOW,
        )

        self.session.refresh(equipment)
        self.assertEqual(
            equipment.operational_status,
            OperationalStatus.NEEDS_INSPECTION.value,
        )
        self.assertEqual(
            [log.action_type for log in self._logs(incident.id)],
            [
                IncidentActionType.REPORTED.value,
                IncidentActionType.FLAGGED_INSPECTION.value,
            ],
        )
        self.assertFalse(equipment.is_manually_restricted)


    def test_assessment_records_fields_and_recalculates_status(self) -> None:
        incident = self._open_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
        )

        assessed = self._assess(
            incident,
            findings="Cooling fan seized; thermal cutoff tripped.",
            severity=IncidentSeverity.CRITICAL.value,
            verdict=ResponsibilityVerdict.USER_NEGLIGENCE.value,
            notes="Improper ventilation during use.",
        )

        self.session.refresh(assessed)
        self.assertEqual(assessed.status, IncidentStatus.UNDER_ASSESSMENT.value)
        self.assertEqual(
            assessed.technical_findings,
            "Cooling fan seized; thermal cutoff tripped.",
        )
        self.assertEqual(
            assessed.verified_severity,
            IncidentSeverity.CRITICAL.value,
        )
        self.assertEqual(
            assessed.responsibility_verdict,
            ResponsibilityVerdict.USER_NEGLIGENCE.value,
        )
        self.assertEqual(
            assessed.responsibility_notes,
            "Improper ventilation during use.",
        )
        self.assertEqual(assessed.assessed_by_id, self.user_ids["laboran"])
        self.assertEqual(assessed.assessed_at, NOW)
        self.assertEqual(
            assessed.responsibility_determined_by_id,
            self.user_ids["laboran"],
        )
        self.assertEqual(assessed.responsibility_determined_at, NOW)
        self.assertIsNone(assessed.responsible_party_id)
        self.assertEqual(
            self._equipment_record("available").operational_status,
            OperationalStatus.OUT_OF_SERVICE.value,
        )
        logs = self._logs(incident.id)
        self.assertEqual(
            [log.action_type for log in logs],
            [
                IncidentActionType.ASSESSED.value,
                IncidentActionType.EQUIPMENT_STATUS_CHANGED.value,
            ],
        )
        self.assertNotIn(
            ResponsibilityVerdict.USER_NEGLIGENCE.value,
            logs[0].summary,
        )
        self.assertNotIn("Improper ventilation during use.", logs[0].summary)

    def test_assessment_reassessment_updates_fields_and_logs_again(self) -> None:
        incident = self._open_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
        )
        self._assess(
            incident,
            findings="Initial findings.",
            severity=IncidentSeverity.MINOR.value,
            verdict=ResponsibilityVerdict.NORMAL_WEAR_AND_TEAR.value,
        )
        later = NOW + timedelta(hours=2)

        reassessed = self._assess(
            incident,
            findings="Revised findings after teardown.",
            severity=IncidentSeverity.MODERATE.value,
            verdict=ResponsibilityVerdict.MANUFACTURER_DEFECT.value,
            notes="Faulty controller board.",
            now=later,
        )

        self.session.refresh(reassessed)
        self.assertEqual(
            reassessed.status,
            IncidentStatus.UNDER_ASSESSMENT.value,
        )
        self.assertEqual(
            reassessed.technical_findings,
            "Revised findings after teardown.",
        )
        self.assertEqual(
            reassessed.verified_severity,
            IncidentSeverity.MODERATE.value,
        )
        self.assertEqual(
            reassessed.responsibility_verdict,
            ResponsibilityVerdict.MANUFACTURER_DEFECT.value,
        )
        self.assertEqual(
            reassessed.responsibility_notes,
            "Faulty controller board.",
        )
        self.assertEqual(reassessed.assessed_at, later)
        assessed_logs = [
            log
            for log in self._logs(incident.id)
            if log.action_type == IncidentActionType.ASSESSED.value
        ]
        self.assertEqual(len(assessed_logs), 2)
        self.assertIn("updated", assessed_logs[1].summary)

    def test_assessment_rejects_blank_or_missing_technical_findings(self) -> None:
        incident = self._open_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
        )

        for value in (None, "", "   "):
            with self.subTest(value=value):
                with self.assertRaises(HTTPException) as context:
                    assess_incident(
                        self.session,
                        self._actor("laboran"),
                        incident_id=incident.id,
                        technical_findings=value,
                        verified_severity=IncidentSeverity.MINOR.value,
                        responsibility_verdict=(
                            ResponsibilityVerdict.NORMAL_WEAR_AND_TEAR.value
                        ),
                        now=NOW,
                    )
                self.assertEqual(context.exception.status_code, 422)

        self.session.refresh(incident)
        self.assertEqual(incident.status, IncidentStatus.REPORTED.value)
        self.assertIsNone(incident.technical_findings)
        self.assertEqual(self._logs(incident.id), [])

    def test_assessment_rejects_pending_or_invalid_responsibility_verdict(
        self,
    ) -> None:
        incident = self._open_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
        )

        for value in (
            ResponsibilityVerdict.PENDING_ASSESSMENT.value,
            "NOT_A_VERDICT",
            None,
        ):
            with self.subTest(value=value):
                with self.assertRaises(HTTPException) as context:
                    assess_incident(
                        self.session,
                        self._actor("laboran"),
                        incident_id=incident.id,
                        technical_findings="Diagnostic review completed.",
                        verified_severity=IncidentSeverity.MINOR.value,
                        responsibility_verdict=value,
                        now=NOW,
                    )
                self.assertEqual(context.exception.status_code, 422)

        self.session.refresh(incident)
        self.assertEqual(incident.status, IncidentStatus.REPORTED.value)
        self.assertEqual(self._logs(incident.id), [])

    def test_assessment_rejects_invalid_verified_severity(self) -> None:
        incident = self._open_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
        )

        for value in ("SEVERE", None, ""):
            with self.subTest(value=value):
                with self.assertRaises(HTTPException) as context:
                    assess_incident(
                        self.session,
                        self._actor("laboran"),
                        incident_id=incident.id,
                        technical_findings="Diagnostic review completed.",
                        verified_severity=value,
                        responsibility_verdict=(
                            ResponsibilityVerdict.NORMAL_WEAR_AND_TEAR.value
                        ),
                        now=NOW,
                    )
                self.assertEqual(context.exception.status_code, 422)

        self.session.refresh(incident)
        self.assertEqual(incident.status, IncidentStatus.REPORTED.value)
        self.assertEqual(self._logs(incident.id), [])

    def test_assessment_permissions_and_laboratory_scope(self) -> None:
        incident = self._open_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
        )

        for actor_key in ("student", "admin"):
            with self.subTest(actor_key=actor_key):
                with self.assertRaises(HTTPException) as context:
                    self._assess(incident, actor_key=actor_key)
                self.assertEqual(context.exception.status_code, 403)

        out_of_scope = self._open_incident(
            "second_lab",
            severity=IncidentSeverity.MINOR.value,
        )
        with self.assertRaises(HTTPException) as context:
            self._assess(out_of_scope, actor_key="laboran")
        self.assertEqual(context.exception.status_code, 404)

        self.session.refresh(incident)
        self.assertEqual(incident.status, IncidentStatus.REPORTED.value)
        self.assertEqual(self._logs(incident.id), [])
        self.assertEqual(self._logs(out_of_scope.id), [])

    def test_assessment_rejects_closed_incident(self) -> None:
        incident = self._open_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
            status=IncidentStatus.CLOSED.value,
        )

        with self.assertRaises(HTTPException) as context:
            self._assess(incident)

        self.assertEqual(context.exception.status_code, 409)
        self.assertEqual(self._logs(incident.id), [])

    def test_assessment_rolls_back_atomically(self) -> None:
        incident = self._open_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
        )

        with patch.object(
            Session,
            "commit",
            side_effect=RuntimeError("forced commit failure"),
        ):
            with self.assertRaises(RuntimeError):
                self._assess(incident, severity=IncidentSeverity.CRITICAL.value)

        self.session.refresh(incident)
        self.assertEqual(incident.status, IncidentStatus.REPORTED.value)
        self.assertIsNone(incident.technical_findings)
        self.assertIsNone(incident.verified_severity)
        self.assertEqual(
            incident.responsibility_verdict,
            ResponsibilityVerdict.PENDING_ASSESSMENT.value,
        )
        self.assertIsNone(incident.assessed_by_id)
        self.assertEqual(self._logs(incident.id), [])
        self.assertEqual(
            self._equipment_record("available").operational_status,
            OperationalStatus.AVAILABLE.value,
        )

    def test_manual_restriction_sets_flag_and_logs_reason(self) -> None:
        incident = self._open_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
        )

        self._restrict(
            incident,
            reason="Coolant leak near electrical housing.",
        )

        equipment = self._equipment_record("available")
        self.assertIs(equipment.is_manually_restricted, True)
        self.assertEqual(
            equipment.operational_status,
            OperationalStatus.OUT_OF_SERVICE.value,
        )
        self.session.refresh(incident)
        self.assertEqual(incident.status, IncidentStatus.REPORTED.value)
        logs = self._logs(incident.id)
        self.assertEqual(
            [log.action_type for log in logs],
            [
                IncidentActionType.EQUIPMENT_RESTRICTED.value,
                IncidentActionType.EQUIPMENT_STATUS_CHANGED.value,
            ],
        )
        self.assertIn(
            "Coolant leak near electrical housing.",
            logs[0].summary,
        )

    def test_manual_restriction_rejects_blank_reason(self) -> None:
        incident = self._open_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
        )

        for value in (None, "", "   "):
            with self.subTest(value=value):
                with self.assertRaises(HTTPException) as context:
                    restrict_incident_equipment(
                        self.session,
                        self._actor("laboran"),
                        incident_id=incident.id,
                        reason=value,
                        now=NOW,
                    )
                self.assertEqual(context.exception.status_code, 422)

        equipment = self._equipment_record("available")
        self.assertFalse(equipment.is_manually_restricted)
        self.assertEqual(
            equipment.operational_status,
            OperationalStatus.AVAILABLE.value,
        )
        self.assertEqual(self._logs(incident.id), [])

    def test_manual_restriction_permissions_scope_and_closed_incident(
        self,
    ) -> None:
        incident = self._open_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
        )

        for actor_key in ("student", "admin"):
            with self.subTest(actor_key=actor_key):
                with self.assertRaises(HTTPException) as context:
                    self._restrict(incident, actor_key=actor_key)
                self.assertEqual(context.exception.status_code, 403)

        out_of_scope = self._open_incident(
            "second_lab",
            severity=IncidentSeverity.MINOR.value,
        )
        with self.assertRaises(HTTPException) as context:
            self._restrict(out_of_scope, actor_key="laboran")
        self.assertEqual(context.exception.status_code, 404)

        closed = self._open_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
            status=IncidentStatus.CLOSED.value,
        )
        with self.assertRaises(HTTPException) as context:
            self._restrict(closed)
        self.assertEqual(context.exception.status_code, 409)

        self.assertFalse(
            self._equipment_record("available").is_manually_restricted
        )
        self.assertEqual(self._logs(closed.id), [])

    def test_manual_restriction_defers_to_active_approved_repair(self) -> None:
        incident = self._open_incident(
            "available",
            severity=IncidentSeverity.MODERATE.value,
            status=IncidentStatus.REPAIR_IN_PROGRESS.value,
            approved_repair=True,
        )

        self._restrict(incident)

        equipment = self._equipment_record("available")
        self.assertIs(equipment.is_manually_restricted, True)
        self.assertEqual(
            equipment.operational_status,
            OperationalStatus.UNDER_MAINTENANCE.value,
        )
        self.assertEqual(
            self._logs(incident.id)[0].action_type,
            IncidentActionType.EQUIPMENT_RESTRICTED.value,
        )

    def test_manual_restriction_rolls_back_atomically(self) -> None:
        incident = self._open_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
        )

        with patch.object(
            Session,
            "commit",
            side_effect=RuntimeError("forced commit failure"),
        ):
            with self.assertRaises(RuntimeError):
                self._restrict(incident)

        equipment = self._equipment_record("available")
        self.assertFalse(equipment.is_manually_restricted)
        self.assertEqual(
            equipment.operational_status,
            OperationalStatus.AVAILABLE.value,
        )
        self.assertEqual(self._logs(incident.id), [])

    def test_restoration_clears_flag_and_logs_optional_note(self) -> None:
        incident = self._open_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
        )
        self._restrict(incident)

        self._restore(incident, note="Leak repaired and inspected.")

        equipment = self._equipment_record("available")
        self.assertFalse(equipment.is_manually_restricted)
        self.assertEqual(
            equipment.operational_status,
            OperationalStatus.NEEDS_INSPECTION.value,
        )
        self.session.refresh(incident)
        self.assertEqual(incident.status, IncidentStatus.REPORTED.value)
        unrestrict_logs = [
            log
            for log in self._logs(incident.id)
            if log.action_type == IncidentActionType.EQUIPMENT_UNRESTRICTED.value
        ]
        self.assertEqual(len(unrestrict_logs), 1)
        self.assertIn(
            "Leak repaired and inspected.",
            unrestrict_logs[0].summary,
        )

    def test_restoration_note_is_optional(self) -> None:
        incident = self._open_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
        )
        self._restrict(incident)

        self._restore(incident)

        unrestrict_log = [
            log
            for log in self._logs(incident.id)
            if log.action_type == IncidentActionType.EQUIPMENT_UNRESTRICTED.value
        ][0]
        self.assertEqual(
            unrestrict_log.summary,
            "Equipment manual restriction cleared.",
        )

    def test_restoration_blocked_by_another_open_critical_incident(
        self,
    ) -> None:
        incident = self._open_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
        )
        self._open_incident(
            "available",
            severity=IncidentSeverity.CRITICAL.value,
        )
        self._restrict(incident)

        with self.assertRaises(HTTPException) as context:
            self._restore(incident)

        self.assertEqual(context.exception.status_code, 409)
        equipment = self._equipment_record("available")
        self.assertIs(equipment.is_manually_restricted, True)
        self.assertEqual(
            equipment.operational_status,
            OperationalStatus.OUT_OF_SERVICE.value,
        )

    def test_restoration_blocked_by_active_approved_repair(self) -> None:
        incident = self._open_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
        )
        self._open_incident(
            "available",
            severity=IncidentSeverity.MODERATE.value,
            status=IncidentStatus.REPAIR_IN_PROGRESS.value,
            approved_repair=True,
        )
        self._restrict(incident)

        with self.assertRaises(HTTPException) as context:
            self._restore(incident)

        self.assertEqual(context.exception.status_code, 409)
        equipment = self._equipment_record("available")
        self.assertIs(equipment.is_manually_restricted, True)
        self.assertEqual(
            equipment.operational_status,
            OperationalStatus.UNDER_MAINTENANCE.value,
        )

    def test_restoration_is_the_only_path_that_clears_manual_flag(self) -> None:
        incident = self._open_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
        )
        self._restrict(incident)

        self._assess(
            incident,
            severity=IncidentSeverity.MINOR.value,
            verdict=ResponsibilityVerdict.NORMAL_WEAR_AND_TEAR.value,
        )

        equipment = self._equipment_record("available")
        self.assertIs(equipment.is_manually_restricted, True)
        self.assertEqual(
            equipment.operational_status,
            OperationalStatus.OUT_OF_SERVICE.value,
        )

    def test_restoration_preserves_other_open_incident_derivation(
        self,
    ) -> None:
        incident = self._open_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
        )
        self._open_incident(
            "available",
            severity=IncidentSeverity.MODERATE.value,
        )
        self._restrict(incident)

        self._restore(incident)

        equipment = self._equipment_record("available")
        self.assertFalse(equipment.is_manually_restricted)
        self.assertEqual(
            equipment.operational_status,
            OperationalStatus.NEEDS_INSPECTION.value,
        )

    def test_restoration_permissions_scope_and_closed_incident(self) -> None:
        restricted_incident = self._open_incident(
            "restricted",
            severity=IncidentSeverity.MINOR.value,
        )

        for actor_key in ("student", "admin"):
            with self.subTest(actor_key=actor_key):
                with self.assertRaises(HTTPException) as context:
                    self._restore(restricted_incident, actor_key=actor_key)
                self.assertEqual(context.exception.status_code, 403)

        out_of_scope = self._open_incident(
            "second_lab",
            severity=IncidentSeverity.MINOR.value,
        )
        with self.assertRaises(HTTPException) as context:
            self._restore(out_of_scope, actor_key="laboran")
        self.assertEqual(context.exception.status_code, 404)

        closed = self._open_incident(
            "restricted",
            severity=IncidentSeverity.MINOR.value,
            status=IncidentStatus.CLOSED.value,
        )
        with self.assertRaises(HTTPException) as context:
            self._restore(closed)
        self.assertEqual(context.exception.status_code, 409)

        self.assertIs(
            self._equipment_record("restricted").is_manually_restricted,
            True,
        )
        self.assertEqual(self._logs(closed.id), [])

    def test_restoration_rolls_back_atomically(self) -> None:
        incident = self._open_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
        )
        self._restrict(incident)
        log_count = self._log_count()

        with patch.object(
            Session,
            "commit",
            side_effect=RuntimeError("forced commit failure"),
        ):
            with self.assertRaises(RuntimeError):
                self._restore(incident)

        equipment = self._equipment_record("available")
        self.assertIs(equipment.is_manually_restricted, True)
        self.assertEqual(
            equipment.operational_status,
            OperationalStatus.OUT_OF_SERVICE.value,
        )
        self.assertEqual(self._log_count(), log_count)


    def test_repair_proposal_creation_transitions_incident(self) -> None:
        incident = self._assessed_incident()

        proposal = self._propose(
            incident,
            notes="Replace the failed controller board.",
            cost=125000.0,
            funding_source=FundingSource.LAB_BUDGET.value,
        )

        self.session.refresh(proposal)
        self.session.refresh(incident)
        self.assertEqual(proposal.incident_id, incident.id)
        self.assertEqual(
            proposal.proposed_resolution_type,
            ResolutionType.INTERNAL_REPAIR.value,
        )
        self.assertEqual(
            proposal.proposal_notes,
            "Replace the failed controller board.",
        )
        self.assertEqual(proposal.proposed_estimated_cost, 125000.0)
        self.assertEqual(
            proposal.proposed_funding_source,
            FundingSource.LAB_BUDGET.value,
        )
        self.assertEqual(proposal.created_by_id, self.user_ids["laboran"])
        self.assertEqual(
            proposal.approval_status,
            ProposalApprovalStatus.PENDING_APPROVAL.value,
        )
        self.assertIsNone(proposal.final_approved_cost)
        self.assertIsNone(proposal.final_funding_source)
        self.assertIsNone(proposal.admin_notes)
        self.assertIsNone(proposal.decided_by_id)
        self.assertIsNone(proposal.decided_at)
        self.assertEqual(proposal.created_at, NOW)
        self.assertEqual(
            incident.status,
            IncidentStatus.PROPOSAL_SUBMITTED.value,
        )
        equipment = self._equipment_record("available")
        self.assertEqual(
            equipment.operational_status,
            OperationalStatus.NEEDS_INSPECTION.value,
        )
        self.assertFalse(equipment.is_manually_restricted)
        log = self._logs(incident.id)[-1]
        self.assertEqual(
            log.action_type,
            IncidentActionType.PROPOSAL_CREATED.value,
        )
        self.assertNotIn("125000", log.summary)
        self.assertNotIn(FundingSource.LAB_BUDGET.value, log.summary)
        self.assertNotIn("controller board", log.summary)

    def test_replacement_proposal_creation_is_supported(self) -> None:
        incident = self._assessed_incident()

        proposal = self._propose(
            incident,
            resolution_type=ResolutionType.EQUIPMENT_REPLACEMENT.value,
            notes="Replace the unit with an equivalent model.",
            cost=5000000.0,
            funding_source=FundingSource.FACULTY_BUDGET.value,
        )

        self.assertEqual(
            proposal.proposed_resolution_type,
            ResolutionType.EQUIPMENT_REPLACEMENT.value,
        )
        self.assertEqual(
            proposal.proposed_funding_source,
            FundingSource.FACULTY_BUDGET.value,
        )
        self.session.refresh(incident)
        self.assertEqual(
            incident.status,
            IncidentStatus.PROPOSAL_SUBMITTED.value,
        )

    def test_proposal_creation_requires_completed_assessment(self) -> None:
        unassessed = self._open_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
        )
        with self.assertRaises(HTTPException) as context:
            self._propose(unassessed)
        self.assertEqual(context.exception.status_code, 409)

        incomplete = self._open_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
        )
        incomplete.status = IncidentStatus.UNDER_ASSESSMENT.value
        incomplete.technical_findings = None
        incomplete.verified_severity = IncidentSeverity.MINOR.value
        incomplete.responsibility_verdict = (
            ResponsibilityVerdict.NORMAL_WEAR_AND_TEAR.value
        )
        self.session.commit()
        with self.assertRaises(HTTPException) as context:
            self._propose(incomplete)
        self.assertEqual(context.exception.status_code, 409)

        missing_severity = self._open_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
        )
        missing_severity.status = IncidentStatus.UNDER_ASSESSMENT.value
        missing_severity.technical_findings = "Diagnostic review completed."
        missing_severity.verified_severity = None
        missing_severity.responsibility_verdict = (
            ResponsibilityVerdict.NORMAL_WEAR_AND_TEAR.value
        )
        self.session.commit()
        with self.assertRaises(HTTPException) as context:
            self._propose(missing_severity)
        self.assertEqual(context.exception.status_code, 409)

        pending_verdict = self._open_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
        )
        pending_verdict.status = IncidentStatus.UNDER_ASSESSMENT.value
        pending_verdict.technical_findings = "Diagnostic review completed."
        pending_verdict.verified_severity = IncidentSeverity.MINOR.value
        pending_verdict.responsibility_verdict = (
            ResponsibilityVerdict.PENDING_ASSESSMENT.value
        )
        self.session.commit()
        with self.assertRaises(HTTPException) as context:
            self._propose(pending_verdict)
        self.assertEqual(context.exception.status_code, 409)

        self.assertEqual(self._proposal_count(), 0)

    def test_proposal_creation_rejects_invalid_fields(self) -> None:
        incident = self._assessed_incident()

        cases = (
            ({"resolution_type": "NOT_A_TYPE"}, 422),
            ({"funding_source": "NOT_A_FUNDING"}, 422),
            ({"cost": "100000"}, 422),
            ({"cost": True}, 422),
            ({"cost": None}, 422),
        )
        for overrides, status_code in cases:
            with self.subTest(overrides=overrides):
                with self.assertRaises(HTTPException) as context:
                    self._propose(incident, **overrides)
                self.assertEqual(context.exception.status_code, status_code)

        self.assertEqual(self._proposal_count(), 0)
        self.session.refresh(incident)
        self.assertEqual(
            incident.status,
            IncidentStatus.UNDER_ASSESSMENT.value,
        )

    def test_proposal_creation_rejects_nonfinite_or_negative_costs(self) -> None:
        incident = self._assessed_incident()

        for cost in (-1.0, float("nan"), float("inf"), float("-inf")):
            with self.subTest(cost=cost):
                with self.assertRaises(HTTPException) as context:
                    self._propose(incident, cost=cost)
                self.assertEqual(context.exception.status_code, 422)

        self.assertEqual(self._proposal_count(), 0)

    def test_duplicate_pending_proposal_is_rejected(self) -> None:
        incident = self._assessed_incident()
        first = self._propose(incident)

        incident.status = IncidentStatus.UNDER_ASSESSMENT.value
        self.session.commit()
        with self.assertRaises(HTTPException) as context:
            self._propose(incident, notes="Second proposal.")
        self.assertEqual(context.exception.status_code, 409)

        self.assertEqual(self._proposal_count(), 1)
        self.session.refresh(first)
        self.assertEqual(
            first.proposal_notes,
            "Replace the failed controller board.",
        )
        self.assertEqual(
            first.approval_status,
            ProposalApprovalStatus.PENDING_APPROVAL.value,
        )

    def test_revised_proposal_is_allowed_after_rejection(self) -> None:
        incident = self._assessed_incident()
        rejected = self._propose(
            incident,
            notes="Original proposal.",
            cost=100000.0,
        )
        self._reject(incident, rejected, reason="Budget unavailable.")

        self.session.refresh(rejected)
        self.session.refresh(incident)
        self.assertEqual(
            rejected.approval_status,
            ProposalApprovalStatus.REJECTED.value,
        )
        self.assertEqual(rejected.proposal_notes, "Original proposal.")
        self.assertEqual(rejected.proposed_estimated_cost, 100000.0)
        self.assertEqual(rejected.admin_notes, "Budget unavailable.")
        self.assertEqual(
            incident.status,
            IncidentStatus.UNDER_ASSESSMENT.value,
        )

        revised = self._propose(
            incident,
            notes="Revised proposal.",
            cost=80000.0,
        )

        self.assertEqual(self._proposal_count(), 2)
        self.assertEqual(
            revised.approval_status,
            ProposalApprovalStatus.PENDING_APPROVAL.value,
        )
        self.assertEqual(revised.proposal_notes, "Revised proposal.")
        self.session.refresh(rejected)
        self.assertEqual(
            rejected.approval_status,
            ProposalApprovalStatus.REJECTED.value,
        )
        self.assertEqual(rejected.proposal_notes, "Original proposal.")
        self.assertEqual(rejected.proposed_estimated_cost, 100000.0)

    def test_proposal_creation_permissions_scope_and_state(self) -> None:
        incident = self._assessed_incident()

        for actor_key in ("admin", "student", "researcher"):
            with self.subTest(actor_key=actor_key):
                with self.assertRaises(HTTPException) as context:
                    self._propose(incident, actor_key=actor_key)
                self.assertEqual(context.exception.status_code, 403)

        out_of_scope = self._open_incident(
            "second_lab",
            severity=IncidentSeverity.MINOR.value,
        )
        out_of_scope.status = IncidentStatus.UNDER_ASSESSMENT.value
        out_of_scope.technical_findings = "Diagnostic review completed."
        out_of_scope.verified_severity = IncidentSeverity.MINOR.value
        out_of_scope.responsibility_verdict = (
            ResponsibilityVerdict.NORMAL_WEAR_AND_TEAR.value
        )
        self.session.commit()
        with self.assertRaises(HTTPException) as context:
            self._propose(out_of_scope, actor_key="laboran")
        self.assertEqual(context.exception.status_code, 404)

        reported = self._open_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
        )
        with self.assertRaises(HTTPException) as context:
            self._propose(reported)
        self.assertEqual(context.exception.status_code, 409)

        closed = self._open_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
            status=IncidentStatus.CLOSED.value,
        )
        with self.assertRaises(HTTPException) as context:
            self._propose(closed)
        self.assertEqual(context.exception.status_code, 409)

        self.assertEqual(self._proposal_count(), 0)

    def test_proposal_creation_rolls_back_atomically(self) -> None:
        incident = self._assessed_incident()
        log_count = self._log_count()

        with patch.object(
            Session,
            "commit",
            side_effect=RuntimeError("forced commit failure"),
        ):
            with self.assertRaises(RuntimeError):
                self._propose(incident)

        self.session.refresh(incident)
        self.assertEqual(
            incident.status,
            IncidentStatus.UNDER_ASSESSMENT.value,
        )
        self.assertEqual(self._proposal_count(), 0)
        self.assertEqual(self._log_count(), log_count)
        self.assertEqual(
            self._equipment_record("available").operational_status,
            OperationalStatus.NEEDS_INSPECTION.value,
        )

    def test_approval_with_same_cost_moves_incident_to_repair(self) -> None:
        incident = self._assessed_incident()
        proposal = self._propose(
            incident,
            cost=150000.0,
            funding_source=FundingSource.LAB_BUDGET.value,
            notes="Original proposal notes.",
        )
        later = NOW + timedelta(hours=3)

        approved = self._approve(
            incident,
            proposal,
            cost=150000.0,
            funding_source=FundingSource.FACULTY_BUDGET.value,
            admin_notes="Approved by faculty.",
            now=later,
        )

        self.session.refresh(approved)
        self.session.refresh(incident)
        self.assertEqual(
            approved.approval_status,
            ProposalApprovalStatus.APPROVED.value,
        )
        self.assertEqual(approved.final_approved_cost, 150000.0)
        self.assertEqual(
            approved.final_funding_source,
            FundingSource.FACULTY_BUDGET.value,
        )
        self.assertEqual(approved.admin_notes, "Approved by faculty.")
        self.assertEqual(approved.decided_by_id, self.user_ids["admin"])
        self.assertEqual(approved.decided_at, later)
        self.assertEqual(approved.proposed_estimated_cost, 150000.0)
        self.assertEqual(
            approved.proposed_funding_source,
            FundingSource.LAB_BUDGET.value,
        )
        self.assertEqual(approved.proposal_notes, "Original proposal notes.")
        self.assertEqual(
            incident.status,
            IncidentStatus.REPAIR_IN_PROGRESS.value,
        )
        self.assertEqual(
            self._equipment_record("available").operational_status,
            OperationalStatus.UNDER_MAINTENANCE.value,
        )
        logs = self._logs(incident.id)
        self.assertEqual(
            logs[-2].action_type,
            IncidentActionType.PROPOSAL_APPROVED.value,
        )
        self.assertEqual(
            logs[-1].action_type,
            IncidentActionType.EQUIPMENT_STATUS_CHANGED.value,
        )
        self.assertNotIn("150000", logs[-2].summary)
        self.assertNotIn(
            FundingSource.FACULTY_BUDGET.value,
            logs[-2].summary,
        )
        self.assertNotIn("Approved by faculty.", logs[-2].summary)

    def test_approval_allows_higher_final_cost(self) -> None:
        incident = self._assessed_incident()
        proposal = self._propose(incident, cost=100000.0)

        approved = self._approve(incident, proposal, cost=175000.0)

        self.assertEqual(approved.final_approved_cost, 175000.0)
        self.assertEqual(approved.proposed_estimated_cost, 100000.0)

    def test_approval_allows_lower_final_cost(self) -> None:
        incident = self._assessed_incident()
        proposal = self._propose(incident, cost=100000.0)

        approved = self._approve(incident, proposal, cost=50000.0)

        self.assertEqual(approved.final_approved_cost, 50000.0)
        self.assertEqual(approved.proposed_estimated_cost, 100000.0)

    def test_approval_rejects_missing_or_invalid_decision_values(self) -> None:
        incident = self._assessed_incident()
        proposal = self._propose(incident)

        cases = (
            ({"cost": None}, 422),
            ({"cost": "100000"}, 422),
            ({"cost": True}, 422),
            ({"funding_source": "NOT_A_FUNDING"}, 422),
            ({"funding_source": None}, 422),
        )
        for overrides, status_code in cases:
            with self.subTest(overrides=overrides):
                with self.assertRaises(HTTPException) as context:
                    self._approve(incident, proposal, **overrides)
                self.assertEqual(context.exception.status_code, status_code)

        self.session.refresh(proposal)
        self.assertEqual(
            proposal.approval_status,
            ProposalApprovalStatus.PENDING_APPROVAL.value,
        )
        self.session.refresh(incident)
        self.assertEqual(
            incident.status,
            IncidentStatus.PROPOSAL_SUBMITTED.value,
        )
        self.assertEqual(
            self._equipment_record("available").operational_status,
            OperationalStatus.NEEDS_INSPECTION.value,
        )

    def test_approval_rejects_nonfinite_or_negative_final_cost(self) -> None:
        incident = self._assessed_incident()
        proposal = self._propose(incident)

        for cost in (-1.0, float("nan"), float("inf"), float("-inf")):
            with self.subTest(cost=cost):
                with self.assertRaises(HTTPException) as context:
                    self._approve(incident, proposal, cost=cost)
                self.assertEqual(context.exception.status_code, 422)

        self.session.refresh(proposal)
        self.assertEqual(
            proposal.approval_status,
            ProposalApprovalStatus.PENDING_APPROVAL.value,
        )

    def test_approval_rejects_already_decided_proposal(self) -> None:
        incident = self._assessed_incident()
        proposal = self._propose(incident)
        self._approve(incident, proposal)

        with self.assertRaises(HTTPException) as context:
            self._approve(incident, proposal)
        self.assertEqual(context.exception.status_code, 409)

        rejected_incident = self._assessed_incident()
        rejected_proposal = self._propose(rejected_incident)
        self._reject(rejected_incident, rejected_proposal)

        with self.assertRaises(HTTPException) as context:
            self._approve(rejected_incident, rejected_proposal)
        self.assertEqual(context.exception.status_code, 409)

    def test_approval_permissions_and_proposal_incident_match(self) -> None:
        incident = self._assessed_incident()
        proposal = self._propose(incident)

        for actor_key in ("laboran", "student", "researcher"):
            with self.subTest(actor_key=actor_key):
                with self.assertRaises(HTTPException) as context:
                    self._approve(incident, proposal, actor_key=actor_key)
                self.assertEqual(context.exception.status_code, 403)

        other_incident = self._assessed_incident()
        with self.assertRaises(HTTPException) as context:
            self._approve(other_incident, proposal)
        self.assertEqual(context.exception.status_code, 404)

        self.session.refresh(proposal)
        self.assertEqual(
            proposal.approval_status,
            ProposalApprovalStatus.PENDING_APPROVAL.value,
        )

    def test_admin_can_decide_proposals_across_laboratories(self) -> None:
        lab2_laboran = User(
            name="lab2_laboran",
            email="lab2_laboran@incident-service.test",
            password_hash="not-used-by-incident-tests",
            role=UserRole.LAB_ASSISTANT,
        )
        self.session.add(lab2_laboran)
        self.session.flush()
        self.session.add(
            UserLaboratory(
                user_id=lab2_laboran.id,
                laboratory_id=self.laboratory_ids[1],
            )
        )
        self.session.commit()
        self.user_ids["lab2_laboran"] = lab2_laboran.id

        incident = self._open_incident(
            "second_lab",
            severity=IncidentSeverity.MINOR.value,
        )
        self._assess(incident, actor_key="lab2_laboran")
        proposal = self._propose(incident, actor_key="lab2_laboran")

        approved = self._approve(incident, proposal)

        self.assertEqual(
            approved.approval_status,
            ProposalApprovalStatus.APPROVED.value,
        )
        self.session.refresh(incident)
        self.assertEqual(
            incident.status,
            IncidentStatus.REPAIR_IN_PROGRESS.value,
        )
        self.assertEqual(
            self._equipment_record("second_lab").operational_status,
            OperationalStatus.UNDER_MAINTENANCE.value,
        )

    def test_rejection_with_rationale_returns_incident_to_assessment(self) -> None:
        incident = self._assessed_incident()
        proposal = self._propose(
            incident,
            notes="Original proposal.",
            cost=100000.0,
            funding_source=FundingSource.LAB_BUDGET.value,
        )
        later = NOW + timedelta(hours=4)

        rejected = self._reject(
            incident,
            proposal,
            reason="Budget unavailable this quarter.",
            now=later,
        )

        self.session.refresh(rejected)
        self.session.refresh(incident)
        self.assertEqual(
            rejected.approval_status,
            ProposalApprovalStatus.REJECTED.value,
        )
        self.assertEqual(
            rejected.admin_notes,
            "Budget unavailable this quarter.",
        )
        self.assertEqual(rejected.decided_by_id, self.user_ids["admin"])
        self.assertEqual(rejected.decided_at, later)
        self.assertEqual(rejected.proposed_estimated_cost, 100000.0)
        self.assertEqual(
            rejected.proposed_funding_source,
            FundingSource.LAB_BUDGET.value,
        )
        self.assertEqual(rejected.proposal_notes, "Original proposal.")
        self.assertIsNone(rejected.final_approved_cost)
        self.assertIsNone(rejected.final_funding_source)
        self.assertEqual(
            incident.status,
            IncidentStatus.UNDER_ASSESSMENT.value,
        )
        equipment = self._equipment_record("available")
        self.assertEqual(
            equipment.operational_status,
            OperationalStatus.NEEDS_INSPECTION.value,
        )
        self.assertFalse(equipment.is_manually_restricted)
        log = self._logs(incident.id)[-1]
        self.assertEqual(
            log.action_type,
            IncidentActionType.PROPOSAL_REJECTED.value,
        )
        self.assertNotIn("Budget unavailable this quarter.", log.summary)

    def test_rejection_rejects_blank_rationale(self) -> None:
        incident = self._assessed_incident()
        proposal = self._propose(incident)

        for reason in (None, "", "   "):
            with self.subTest(reason=reason):
                with self.assertRaises(HTTPException) as context:
                    self._reject(incident, proposal, reason=reason)
                self.assertEqual(context.exception.status_code, 422)

        self.session.refresh(proposal)
        self.assertEqual(
            proposal.approval_status,
            ProposalApprovalStatus.PENDING_APPROVAL.value,
        )
        self.session.refresh(incident)
        self.assertEqual(
            incident.status,
            IncidentStatus.PROPOSAL_SUBMITTED.value,
        )

    def test_rejection_preserves_manual_restriction(self) -> None:
        incident = self._assessed_incident()
        self._restrict(incident, reason="Safety quarantine.")
        proposal = self._propose(incident)

        self._reject(incident, proposal)

        equipment = self._equipment_record("available")
        self.assertIs(equipment.is_manually_restricted, True)
        self.assertEqual(
            equipment.operational_status,
            OperationalStatus.OUT_OF_SERVICE.value,
        )
        self.session.refresh(incident)
        self.assertEqual(
            incident.status,
            IncidentStatus.UNDER_ASSESSMENT.value,
        )

    def test_approval_rolls_back_atomically(self) -> None:
        incident = self._assessed_incident()
        proposal = self._propose(incident)
        log_count = self._log_count()

        with patch.object(
            Session,
            "commit",
            side_effect=RuntimeError("forced commit failure"),
        ):
            with self.assertRaises(RuntimeError):
                self._approve(incident, proposal)

        self.session.refresh(proposal)
        self.session.refresh(incident)
        self.assertEqual(
            proposal.approval_status,
            ProposalApprovalStatus.PENDING_APPROVAL.value,
        )
        self.assertIsNone(proposal.final_approved_cost)
        self.assertIsNone(proposal.decided_by_id)
        self.assertEqual(
            incident.status,
            IncidentStatus.PROPOSAL_SUBMITTED.value,
        )
        self.assertEqual(
            self._equipment_record("available").operational_status,
            OperationalStatus.NEEDS_INSPECTION.value,
        )
        self.assertEqual(self._log_count(), log_count)

    def test_rejection_rolls_back_atomically(self) -> None:
        incident = self._assessed_incident()
        proposal = self._propose(incident)
        log_count = self._log_count()

        with patch.object(
            Session,
            "commit",
            side_effect=RuntimeError("forced commit failure"),
        ):
            with self.assertRaises(RuntimeError):
                self._reject(incident, proposal)

        self.session.refresh(proposal)
        self.session.refresh(incident)
        self.assertEqual(
            proposal.approval_status,
            ProposalApprovalStatus.PENDING_APPROVAL.value,
        )
        self.assertIsNone(proposal.admin_notes)
        self.assertIsNone(proposal.decided_by_id)
        self.assertEqual(
            incident.status,
            IncidentStatus.PROPOSAL_SUBMITTED.value,
        )
        self.assertEqual(self._log_count(), log_count)


    def test_completion_from_under_assessment_closes_and_restores_available(
        self,
    ) -> None:
        incident = self._assessed_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
        )
        self.assertEqual(
            self._equipment_record("available").operational_status,
            OperationalStatus.NEEDS_INSPECTION.value,
        )
        later = NOW + timedelta(hours=5)

        completed = self._complete(
            incident,
            final_condition=EquipmentCondition.GOOD.value,
            resolution_notes="Repair verified and calibration passed.",
            now=later,
        )

        self.session.refresh(completed)
        self.assertEqual(completed.status, IncidentStatus.CLOSED.value)
        equipment = self._equipment_record("available")
        self.assertEqual(equipment.condition, EquipmentCondition.GOOD.value)
        self.assertEqual(
            equipment.operational_status,
            OperationalStatus.AVAILABLE.value,
        )
        self.assertFalse(equipment.is_manually_restricted)
        logs = self._logs(incident.id)
        self.assertEqual(
            logs[-2].action_type,
            IncidentActionType.REPAIR_COMPLETED.value,
        )
        self.assertEqual(logs[-1].action_type, IncidentActionType.CLOSED.value)
        self.assertIn(
            "Repair verified and calibration passed.",
            logs[-2].summary,
        )
        self.assertIn(
            ResolutionType.INTERNAL_REPAIR.value,
            logs[-2].summary,
        )
        self.assertEqual(logs[-2].actor_id, self.user_ids["laboran"])
        self.assertEqual(logs[-2].timestamp, later)
        self.assertEqual(logs[-1].actor_id, self.user_ids["laboran"])
        self.assertEqual(logs[-1].timestamp, later)

    def test_completion_from_repair_in_progress_uses_approved_resolution_type(
        self,
    ) -> None:
        incident = self._assessed_incident()
        proposal = self._propose(
            incident,
            resolution_type=ResolutionType.VENDOR_SERVICE.value,
        )
        self._approve(incident, proposal)
        self.session.refresh(incident)
        self.assertEqual(
            incident.status,
            IncidentStatus.REPAIR_IN_PROGRESS.value,
        )
        self.assertEqual(
            self._equipment_record("available").operational_status,
            OperationalStatus.UNDER_MAINTENANCE.value,
        )

        completed = self._complete(
            incident,
            final_condition=EquipmentCondition.FAIR.value,
            resolution_notes="Vendor service completed and tested.",
        )

        self.session.refresh(completed)
        self.assertEqual(completed.status, IncidentStatus.CLOSED.value)
        equipment = self._equipment_record("available")
        self.assertEqual(equipment.condition, EquipmentCondition.FAIR.value)
        self.assertEqual(
            equipment.operational_status,
            OperationalStatus.AVAILABLE.value,
        )
        logs = self._logs(incident.id)
        self.assertEqual(
            logs[-2].action_type,
            IncidentActionType.REPAIR_COMPLETED.value,
        )
        self.assertEqual(logs[-1].action_type, IncidentActionType.CLOSED.value)
        self.assertIn("Vendor service completed", logs[-2].summary)
        self.assertIn(
            ResolutionType.VENDOR_SERVICE.value,
            logs[-2].summary,
        )

    def test_completion_rejects_invalid_final_conditions(self) -> None:
        incident = self._assessed_incident()
        log_count = self._log_count()

        for value in (
            EquipmentCondition.DAMAGED.value,
            "BROKEN",
            None,
            "",
        ):
            with self.subTest(value=value):
                with self.assertRaises(HTTPException) as context:
                    self._complete(incident, final_condition=value)
                self.assertEqual(context.exception.status_code, 422)

        self.session.refresh(incident)
        self.assertEqual(
            incident.status,
            IncidentStatus.UNDER_ASSESSMENT.value,
        )
        equipment = self._equipment_record("available")
        self.assertEqual(equipment.condition, EquipmentCondition.GOOD.value)
        self.assertEqual(
            equipment.operational_status,
            OperationalStatus.NEEDS_INSPECTION.value,
        )
        self.assertEqual(self._log_count(), log_count)

    def test_completion_rejects_blank_or_oversized_resolution_notes(self) -> None:
        incident = self._assessed_incident()
        log_count = self._log_count()

        for value in (None, "", "   ", "x" * 4001):
            with self.subTest(value=value):
                with self.assertRaises(HTTPException) as context:
                    self._complete(incident, resolution_notes=value)
                self.assertEqual(context.exception.status_code, 422)

        with self.assertRaises(HTTPException) as context:
            self._complete(incident, resolution_type="NOT_A_TYPE")
        self.assertEqual(context.exception.status_code, 422)

        self.session.refresh(incident)
        self.assertEqual(
            incident.status,
            IncidentStatus.UNDER_ASSESSMENT.value,
        )
        self.assertEqual(self._log_count(), log_count)

    def test_completion_rejects_invalid_lifecycle_and_repeated_completion(
        self,
    ) -> None:
        reported = self._open_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
        )
        with self.assertRaises(HTTPException) as context:
            self._complete(reported)
        self.assertEqual(context.exception.status_code, 409)
        self.assertEqual(self._logs(reported.id), [])

        proposed_incident = self._assessed_incident()
        self._propose(proposed_incident)
        self.session.refresh(proposed_incident)
        self.assertEqual(
            proposed_incident.status,
            IncidentStatus.PROPOSAL_SUBMITTED.value,
        )
        log_count = self._log_count()
        with self.assertRaises(HTTPException) as context:
            self._complete(proposed_incident)
        self.assertEqual(context.exception.status_code, 409)
        self.session.refresh(proposed_incident)
        self.assertEqual(
            proposed_incident.status,
            IncidentStatus.PROPOSAL_SUBMITTED.value,
        )
        self.assertEqual(self._log_count(), log_count)

        for status in (
            IncidentStatus.RESOLVED.value,
            IncidentStatus.CLOSED.value,
        ):
            with self.subTest(status=status):
                incident = self._open_incident(
                    "available",
                    severity=IncidentSeverity.MINOR.value,
                    status=status,
                )
                with self.assertRaises(HTTPException) as context:
                    self._complete(incident)
                self.assertEqual(context.exception.status_code, 409)
                self.assertEqual(self._logs(incident.id), [])

        repeatable = self._assessed_incident()
        self._complete(repeatable)
        self.session.refresh(repeatable)
        self.assertEqual(repeatable.status, IncidentStatus.CLOSED.value)
        completed_log_count = self._log_count()
        with self.assertRaises(HTTPException) as context:
            self._complete(repeatable)
        self.assertEqual(context.exception.status_code, 409)
        self.session.refresh(repeatable)
        self.assertEqual(repeatable.status, IncidentStatus.CLOSED.value)
        self.assertEqual(self._log_count(), completed_log_count)

    def test_completion_permissions_and_laboratory_scope(self) -> None:
        incident = self._assessed_incident()
        log_count = self._log_count()

        for actor_key in ("admin", "student", "researcher"):
            with self.subTest(actor_key=actor_key):
                with self.assertRaises(HTTPException) as context:
                    self._complete(incident, actor_key=actor_key)
                self.assertEqual(context.exception.status_code, 403)

        out_of_scope = self._open_incident(
            "second_lab",
            severity=IncidentSeverity.MINOR.value,
        )
        with self.assertRaises(HTTPException) as context:
            self._complete(out_of_scope, actor_key="laboran")
        self.assertEqual(context.exception.status_code, 404)

        self.session.refresh(incident)
        self.assertEqual(
            incident.status,
            IncidentStatus.UNDER_ASSESSMENT.value,
        )
        self.assertEqual(self._log_count(), log_count)
        self.assertEqual(self._logs(out_of_scope.id), [])

    def test_completion_transitions_directly_to_closed_without_resolved(
        self,
    ) -> None:
        incident = self._assessed_incident()

        self._complete(incident)

        self.session.refresh(incident)
        self.assertEqual(incident.status, IncidentStatus.CLOSED.value)
        self.assertNotEqual(incident.status, IncidentStatus.RESOLVED.value)
        action_types = [log.action_type for log in self._logs(incident.id)]
        self.assertNotIn(IncidentStatus.RESOLVED.value, action_types)

    def test_completion_summary_includes_notes_and_excludes_internal_details(
        self,
    ) -> None:
        incident = self._open_incident(
            "available",
            severity=IncidentSeverity.MODERATE.value,
        )
        self._assess(
            incident,
            severity=IncidentSeverity.MODERATE.value,
            verdict=ResponsibilityVerdict.USER_NEGLIGENCE.value,
            notes="Internal responsibility note: student mishandled the probe.",
        )
        proposal = self._propose(
            incident,
            resolution_type=ResolutionType.VENDOR_SERVICE.value,
            notes="Internal proposal note: controller board replacement.",
            cost=987654.0,
            funding_source=FundingSource.INDIVIDUAL_RESTITUTION.value,
        )
        self._approve(
            incident,
            proposal,
            cost=987654.0,
            funding_source=FundingSource.INDIVIDUAL_RESTITUTION.value,
            admin_notes="Admin-only approval note.",
        )

        self._complete(
            incident,
            final_condition=EquipmentCondition.GOOD.value,
            resolution_notes="Repair complete; calibration passed.",
        )

        logs = self._logs(incident.id)
        repair_log = next(
            log
            for log in logs
            if log.action_type == IncidentActionType.REPAIR_COMPLETED.value
        )
        closed_log = logs[-1]
        self.assertEqual(closed_log.action_type, IncidentActionType.CLOSED.value)
        self.assertIn("Repair complete; calibration passed.", repair_log.summary)
        self.assertIn(EquipmentCondition.GOOD.value, repair_log.summary)
        self.assertIn(
            ResolutionType.VENDOR_SERVICE.value,
            repair_log.summary,
        )
        forbidden = (
            ResponsibilityVerdict.USER_NEGLIGENCE.value,
            "Internal responsibility note",
            "student mishandled",
            "987654",
            FundingSource.INDIVIDUAL_RESTITUTION.value,
            "Admin-only approval note",
            "Internal proposal note",
        )
        for summary in (repair_log.summary, closed_log.summary):
            for value in forbidden:
                with self.subTest(summary=summary, value=value):
                    self.assertNotIn(value, summary)

        self.session.refresh(incident)
        self.assertEqual(
            incident.responsibility_verdict,
            ResponsibilityVerdict.USER_NEGLIGENCE.value,
        )
        self.assertEqual(
            incident.responsibility_notes,
            "Internal responsibility note: student mishandled the probe.",
        )
        self.session.refresh(proposal)
        self.assertEqual(proposal.proposed_estimated_cost, 987654.0)
        self.assertEqual(proposal.final_approved_cost, 987654.0)
        self.assertEqual(
            proposal.final_funding_source,
            FundingSource.INDIVIDUAL_RESTITUTION.value,
        )
        self.assertEqual(proposal.admin_notes, "Admin-only approval note.")

    def test_completion_preserves_manual_restriction(self) -> None:
        incident = self._assessed_incident(
            "restricted",
            severity=IncidentSeverity.MINOR.value,
        )

        self._complete(incident)

        equipment = self._equipment_record("restricted")
        self.assertIs(equipment.is_manually_restricted, True)
        self.assertEqual(
            equipment.operational_status,
            OperationalStatus.OUT_OF_SERVICE.value,
        )
        self.assertEqual(equipment.condition, EquipmentCondition.GOOD.value)
        logs = self._logs(incident.id)
        self.assertEqual(
            logs[-2].action_type,
            IncidentActionType.REPAIR_COMPLETED.value,
        )
        self.assertEqual(logs[-1].action_type, IncidentActionType.CLOSED.value)

    def test_completion_keeps_out_of_service_for_other_open_critical_incident(
        self,
    ) -> None:
        incident = self._assessed_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
        )
        self._open_incident(
            "available",
            severity=IncidentSeverity.CRITICAL.value,
        )

        self._complete(incident)

        equipment = self._equipment_record("available")
        self.assertEqual(
            equipment.operational_status,
            OperationalStatus.OUT_OF_SERVICE.value,
        )
        self.assertFalse(equipment.is_manually_restricted)

    def test_completion_keeps_under_maintenance_for_other_active_repair(
        self,
    ) -> None:
        incident = self._assessed_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
        )
        self._open_incident(
            "available",
            severity=IncidentSeverity.MODERATE.value,
            status=IncidentStatus.REPAIR_IN_PROGRESS.value,
            approved_repair=True,
        )

        self._complete(incident)

        self.assertEqual(
            self._equipment_record("available").operational_status,
            OperationalStatus.UNDER_MAINTENANCE.value,
        )

    def test_completion_keeps_needs_inspection_for_other_noncritical_incident(
        self,
    ) -> None:
        incident = self._assessed_incident(
            "available",
            severity=IncidentSeverity.MINOR.value,
        )
        self._open_incident(
            "available",
            severity=IncidentSeverity.MODERATE.value,
        )

        self._complete(incident)

        self.assertEqual(
            self._equipment_record("available").operational_status,
            OperationalStatus.NEEDS_INSPECTION.value,
        )

    def test_completion_restores_available_when_no_other_constraints(
        self,
    ) -> None:
        incident = self._assessed_incident(
            "available",
            severity=IncidentSeverity.CRITICAL.value,
        )
        self.assertEqual(
            self._equipment_record("available").operational_status,
            OperationalStatus.OUT_OF_SERVICE.value,
        )

        self._complete(
            incident,
            final_condition=EquipmentCondition.EXCELLENT.value,
        )

        self.assertEqual(
            self._equipment_record("available").operational_status,
            OperationalStatus.AVAILABLE.value,
        )

    def test_completion_rolls_back_atomically_on_commit_failure(self) -> None:
        incident = self._assessed_incident()
        log_count = self._log_count()

        with patch.object(
            Session,
            "commit",
            side_effect=RuntimeError("forced commit failure"),
        ):
            with self.assertRaises(RuntimeError):
                self._complete(incident)

        self.session.refresh(incident)
        self.assertEqual(
            incident.status,
            IncidentStatus.UNDER_ASSESSMENT.value,
        )
        equipment = self._equipment_record("available")
        self.assertEqual(equipment.condition, EquipmentCondition.GOOD.value)
        self.assertEqual(
            equipment.operational_status,
            OperationalStatus.NEEDS_INSPECTION.value,
        )
        self.assertEqual(self._log_count(), log_count)
        action_types = [log.action_type for log in self._logs(incident.id)]
        self.assertNotIn(
            IncidentActionType.REPAIR_COMPLETED.value,
            action_types,
        )
        self.assertNotIn(IncidentActionType.CLOSED.value, action_types)

    def test_completion_rolls_back_when_either_log_write_fails(self) -> None:
        for failing_action in (
            IncidentActionType.REPAIR_COMPLETED,
            IncidentActionType.CLOSED,
        ):
            with self.subTest(failing_action=failing_action):
                incident = self._assessed_incident()
                log_count = self._log_count()

                with patch(
                    "app.services.incidents._append_log",
                    side_effect=self._failing_append(failing_action),
                ):
                    with self.assertRaises(RuntimeError):
                        self._complete(incident)

                self.session.refresh(incident)
                self.assertEqual(
                    incident.status,
                    IncidentStatus.UNDER_ASSESSMENT.value,
                )
                equipment = self._equipment_record("available")
                self.assertEqual(
                    equipment.condition,
                    EquipmentCondition.GOOD.value,
                )
                self.assertEqual(
                    equipment.operational_status,
                    OperationalStatus.NEEDS_INSPECTION.value,
                )
                self.assertEqual(self._log_count(), log_count)
                action_types = [
                    log.action_type for log in self._logs(incident.id)
                ]
                self.assertNotIn(
                    IncidentActionType.REPAIR_COMPLETED.value,
                    action_types,
                )
                self.assertNotIn(IncidentActionType.CLOSED.value, action_types)

    def test_completion_does_not_change_reservations_or_inventory_audit(
        self,
    ) -> None:
        reservation = Reservation(
            equipment_id=self.equipment_ids["available"],
            user_id=self.user_ids["student"],
            start_time=NOW + timedelta(hours=1),
            end_time=NOW + timedelta(hours=2),
            purpose="Reserved calibration session.",
            status=ReservationStatus.APPROVED.value,
            created_at=NOW,
        )
        self.session.add(reservation)
        self.session.commit()
        reservation_id = reservation.id

        incident = self._assessed_incident()
        reservation_count = self._reservation_count()
        audit_count = self._audit_count()

        self._complete(incident)

        self.session.refresh(reservation)
        self.assertEqual(reservation.id, reservation_id)
        self.assertEqual(reservation.status, ReservationStatus.APPROVED.value)
        self.assertEqual(reservation.start_time, NOW + timedelta(hours=1))
        self.assertEqual(reservation.end_time, NOW + timedelta(hours=2))
        self.assertEqual(self._reservation_count(), reservation_count)
        self.assertEqual(self._audit_count(), audit_count)


if __name__ == "__main__":
    unittest.main()
