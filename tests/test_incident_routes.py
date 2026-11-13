import asyncio
import re
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi import Request
from fastapi.responses import PlainTextResponse
from sqlalchemy import func, select

import app.routers.incidents as incident_routes
from app.core.config import Settings
from app.core.database import Base, create_database_engine
from app.core.timezone import format_wib_input
from app.factory import create_app
from app.models import (
    Equipment,
    EquipmentCondition,
    EquipmentIncident,
    IncidentStatus,
    Laboratory,
    OperationalStatus,
    ProposalApprovalStatus,
    RepairProposal,
    User,
    UserLaboratory,
    UserRole,
)
from app.services.incidents import (
    IncidentView,
    approve_repair_proposal,
    assess_incident,
    complete_incident,
    create_incident,
    create_repair_proposal,
    restore_incident_equipment,
    restrict_incident_equipment,
)
from tests.test_reservation_routes import ASGIClient


TEST_SECRET_KEY = "LabTrack-test-incident-routes-key-2026-11-13"
CSRF_INPUT_PATTERN = re.compile(rb'name=["\']csrf_token["\'] value="([^"]+)"')

SECRET_RESPONSIBILITY_NOTE = "SECRET-RESPONSIBILITY-NOTE"
SECRET_RESTRICT_REASON = "SECRET-RESTRICT-REASON"
SECRET_RESTORE_NOTE = "SECRET-RESTORE-NOTE"
SECRET_PROPOSAL_NOTE = "SECRET-PROPOSAL-NOTE"
SECRET_ADMIN_NOTE = "SECRET-ADMIN-NOTE"
ASSESSOR_NAME = "Assessor Unique Name"
ADMIN_NAME = "Admin Unique Name"


def _past_wib(hours: int = 2) -> str:
    return format_wib_input(datetime.now(timezone.utc) - timedelta(hours=hours))


class IncidentRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        settings = Settings(
            _env_file=None,
            SECRET_KEY=TEST_SECRET_KEY,
            DATABASE_URL="sqlite:///:memory:",
            ENVIRONMENT="development",
            HOST="127.0.0.1",
            LOCAL_HTTP_DEVELOPMENT=True,
        )
        self.engine = create_database_engine(settings.DATABASE_URL)
        Base.metadata.create_all(self.engine)
        self.app = create_app(settings, self.engine)
        self.app.add_api_route(
            "/_test/identity",
            self.set_test_identity,
            methods=["POST"],
        )
        self.contexts: list[tuple[str, dict]] = []
        templates = self.app.state.templates
        original = templates.TemplateResponse

        def capture(*args, **kwargs):
            self.contexts.append((kwargs.get("name"), dict(kwargs.get("context") or {})))
            return original(*args, **kwargs)

        templates.TemplateResponse = capture
        self.seed_records()
        self.client = ASGIClient(self.app)

    def tearDown(self) -> None:
        self.engine.dispose()

    async def set_test_identity(self, request: Request):
        form = await request.form()
        request.session.clear()
        request.session["user_id"] = int(form["user_id"])
        return PlainTextResponse("session set")

    # ------------------------------------------------------------------ setup

    def seed_records(self) -> None:
        with self.app.state.session_factory() as session:
            lab_a = Laboratory(name="Laboratory A", code="LAB-A", room_location="A")
            lab_b = Laboratory(name="Laboratory B", code="LAB-B", room_location="B")
            session.add_all([lab_a, lab_b])
            session.flush()
            names = {
                "admin": (ADMIN_NAME, UserRole.ADMIN),
                "laboran": (ASSESSOR_NAME, UserRole.LAB_ASSISTANT),
                "laboran_b": ("Laboran B", UserRole.LAB_ASSISTANT),
                "student": ("Student One", UserRole.STUDENT),
                "researcher": ("Researcher One", UserRole.RESEARCHER),
            }
            users = {
                key: User(
                    name=name,
                    email=f"{key}@incident-route.test",
                    password_hash="unused",
                    role=role,
                )
                for key, (name, role) in names.items()
            }
            session.add_all(users.values())
            session.flush()
            session.add_all(
                [
                    UserLaboratory(user_id=users["laboran"].id, laboratory_id=lab_a.id),
                    UserLaboratory(user_id=users["laboran_b"].id, laboratory_id=lab_b.id),
                ]
            )

            def make(lab, code, **extra):
                return Equipment(
                    laboratory_id=lab.id,
                    asset_code=code,
                    name=f"Analyzer {code}",
                    storage_location="Bench",
                    condition=EquipmentCondition.GOOD.value,
                    operational_status=OperationalStatus.AVAILABLE.value,
                    **extra,
                )

            equipment = {
                "a1": make(lab_a, "EQ-A-1"),
                "a2": make(lab_a, "EQ-A-2"),
                "b1": make(lab_b, "EQ-B-1"),
                "archived": make(
                    lab_a,
                    "EQ-A-ARCH",
                    archived_at=datetime.now(timezone.utc) - timedelta(days=1),
                    archived_by_id=users["admin"].id,
                ),
            }
            session.add_all(equipment.values())
            session.commit()
            self.user_ids = {key: user.id for key, user in users.items()}
            self.equipment_ids = {key: item.id for key, item in equipment.items()}

    def _user(self, session, key: str) -> User:
        return session.get(User, self.user_ids[key])

    def service(self, func, actor_key: str, **kwargs):
        with self.app.state.session_factory() as session:
            result = func(session, self._user(session, actor_key), **kwargs)
            return result.id

    def report(self, actor_key="student", equipment_key="a1", severity="MINOR",
               description="Display flickers.", hours_ago=2) -> int:
        return self.service(
            create_incident,
            actor_key,
            equipment_id=self.equipment_ids[equipment_key],
            incident_date=_past_wib(hours_ago),
            initial_severity=severity,
            description=description,
        )

    def assess(self, incident_id: int, actor_key="laboran") -> None:
        self.service(
            assess_incident,
            actor_key,
            incident_id=incident_id,
            technical_findings="Loose ribbon cable on display.",
            verified_severity="MODERATE",
            responsibility_verdict="USER_NEGLIGENCE",
            responsibility_notes=SECRET_RESPONSIBILITY_NOTE,
        )

    def propose(self, incident_id: int, cost=1234567.0, kind="VENDOR_SERVICE") -> int:
        return self.service(
            create_repair_proposal,
            "laboran",
            incident_id=incident_id,
            proposed_resolution_type=kind,
            proposal_notes=SECRET_PROPOSAL_NOTE,
            proposed_estimated_cost=cost,
            proposed_funding_source="LAB_BUDGET",
        )

    def full_lifecycle(self) -> int:
        incident_id = self.report()
        self.assess(incident_id)
        self.service(
            restrict_incident_equipment,
            "laboran",
            incident_id=incident_id,
            reason=SECRET_RESTRICT_REASON,
        )
        self.service(
            restore_incident_equipment,
            "laboran",
            incident_id=incident_id,
            note=SECRET_RESTORE_NOTE,
        )
        proposal_id = self.propose(incident_id)
        self.service(
            approve_repair_proposal,
            "admin",
            incident_id=incident_id,
            proposal_id=proposal_id,
            final_approved_cost=7654321.0,
            final_funding_source="FACULTY_BUDGET",
            admin_notes=SECRET_ADMIN_NOTE,
        )
        self.service(
            complete_incident,
            "laboran",
            incident_id=incident_id,
            final_condition="GOOD",
            resolution_notes="Vendor replaced the display ribbon.",
        )
        return incident_id

    # ------------------------------------------------------------- utilities

    def request(self, method, path, form=None):
        return asyncio.run(self.client.request(method, path, form))

    def login(self, key: str) -> None:
        status, _, _ = self.request(
            "POST", "/_test/identity", {"user_id": str(self.user_ids[key])}
        )
        self.assertEqual(status, 200)

    def csrf(self) -> str:
        status, _, body = self.request("GET", "/incidents")
        self.assertEqual(status, 200)
        return CSRF_INPUT_PATTERN.search(body).group(1).decode()

    def post(self, path, form=None, *, with_csrf=True):
        data = dict(form or {})
        if with_csrf:
            data["csrf_token"] = self.csrf()
        return self.request("POST", path, data)

    def _detached(self, model, record_id):
        with self.app.state.session_factory() as session:
            record = session.get(model, record_id)
            session.expunge(record)
            return record

    def incident(self, incident_id) -> EquipmentIncident:
        return self._detached(EquipmentIncident, incident_id)

    def equipment(self, key) -> Equipment:
        return self._detached(Equipment, self.equipment_ids[key])

    def incident_count(self) -> int:
        with self.app.state.session_factory() as session:
            return session.scalar(select(func.count(EquipmentIncident.id)))

    def last_context(self, name: str) -> dict:
        for template_name, context in reversed(self.contexts):
            if template_name == name:
                return context
        self.fail(f"{name} was not rendered")

    # ---------------------------------------------------------- navigation

    def test_navigation_shows_incidents_link_for_every_role(self) -> None:
        for key in ("admin", "laboran", "student", "researcher"):
            self.login(key)
            status, _, body = self.request("GET", "/incidents")
            self.assertEqual(status, 200, key)
            self.assertIn(b'data-testid="nav-incidents-link"', body)

    def test_unauthenticated_requests_are_rejected(self) -> None:
        self.assertEqual(self.request("GET", "/incidents")[0], 401)
        self.assertEqual(self.request("GET", "/incidents/new")[0], 401)

    # --------------------------------------------------------------- index

    def test_index_is_scoped_and_newest_first_without_pagination(self) -> None:
        first = self.report("student", "a1", description="first")
        second = self.report("researcher", "a2", description="second")
        third = self.report("student", "b1", description="third")

        self.login("student")
        self.request("GET", "/incidents")
        ids = [item.id for item in self.last_context("incidents/index.html")["incidents"]]
        self.assertEqual(ids, [third, first])

        self.login("laboran")
        self.request("GET", "/incidents")
        ids = [item.id for item in self.last_context("incidents/index.html")["incidents"]]
        self.assertEqual(ids, [second, first])

        self.login("admin")
        status, _, body = self.request("GET", "/incidents")
        self.assertEqual(status, 200)
        ids = [item.id for item in self.last_context("incidents/index.html")["incidents"]]
        self.assertEqual(ids, [third, second, first])
        self.assertEqual(body.count(b'data-testid="incident-row"'), 3)

    def test_index_hides_reporter_identity_from_students(self) -> None:
        self.report("student")
        self.login("student")
        status, _, body = self.request("GET", "/incidents")
        self.assertEqual(status, 200)
        context = self.last_context("incidents/index.html")
        self.assertTrue(all(item.reporter_name is None for item in context["incidents"]))
        self.assertNotIn(b">Reporter<", body)

    # ------------------------------------------------------------- create

    def test_report_form_prefills_equipment_and_excludes_archived(self) -> None:
        self.login("student")
        status, _, body = self.request(
            "GET", f"/incidents/new?equipment={self.equipment_ids['a2']}"
        )
        self.assertEqual(status, 200)
        context = self.last_context("incidents/form.html")
        self.assertEqual(context["form"]["equipment_id"], str(self.equipment_ids["a2"]))
        self.assertNotIn(self.equipment_ids["archived"], [e.id for e in context["equipment"]])
        self.assertIn(b'action="/incidents"', body)

    def test_create_incident_success_redirects_and_restricts_critical(self) -> None:
        self.login("student")
        status, headers, _ = self.post(
            "/incidents",
            {
                "equipment_id": str(self.equipment_ids["a1"]),
                "incident_date": _past_wib(),
                "initial_severity": "CRITICAL",
                "description": "Burning smell from motor.",
            },
        )
        self.assertEqual(status, 303)
        incident_id = int(headers[b"location"].decode().rsplit("/", 1)[1])
        incident = self.incident(incident_id)
        self.assertEqual(incident.reported_by_id, self.user_ids["student"])
        self.assertIsNone(incident.responsible_party_id)
        self.assertEqual(
            self.equipment("a1").operational_status,
            OperationalStatus.OUT_OF_SERVICE.value,
        )

    def test_create_incident_validation_errors_rerender_form(self) -> None:
        self.login("student")
        future = format_wib_input(datetime.now(timezone.utc) + timedelta(days=1))
        cases = [
            {"initial_severity": "EXTREME"},
            {"description": "   "},
            {"incident_date": future},
            {"incident_date": "not-a-date"},
            {"equipment_id": "abc"},
        ]
        for override in cases:
            form = {
                "equipment_id": str(self.equipment_ids["a1"]),
                "incident_date": _past_wib(),
                "initial_severity": "MINOR",
                "description": "Valid description.",
                **override,
            }
            status, _, body = self.post("/incidents", form)
            self.assertEqual(status, 422, override)
            self.assertIn(b'role="alert"', body)
        self.assertEqual(self.incident_count(), 0)

    def test_create_incident_on_archived_equipment_is_hidden_for_student(self) -> None:
        self.login("student")
        status, _, _ = self.post(
            "/incidents",
            {
                "equipment_id": str(self.equipment_ids["archived"]),
                "incident_date": _past_wib(),
                "initial_severity": "MINOR",
                "description": "Archived equipment.",
            },
        )
        self.assertEqual(status, 404)
        self.assertEqual(self.incident_count(), 0)

    def test_create_incident_out_of_scope_equipment_returns_404_for_laboran(self) -> None:
        self.login("laboran")
        status, _, _ = self.post(
            "/incidents",
            {
                "equipment_id": str(self.equipment_ids["b1"]),
                "incident_date": _past_wib(),
                "initial_severity": "MINOR",
                "description": "Other lab.",
            },
        )
        self.assertEqual(status, 404)
        self.assertEqual(self.incident_count(), 0)

    # ------------------------------------------------------------- detail

    def test_detail_scope_returns_404_outside_scope(self) -> None:
        own = self.report("student", "a1")
        other = self.report("researcher", "a1")
        lab_b = self.report("student", "b1")

        self.login("student")
        self.assertEqual(self.request("GET", f"/incidents/{own}")[0], 200)
        self.assertEqual(self.request("GET", f"/incidents/{other}")[0], 404)
        self.assertEqual(self.request("GET", "/incidents/99999")[0], 404)

        self.login("laboran")
        self.assertEqual(self.request("GET", f"/incidents/{other}")[0], 200)
        self.assertEqual(self.request("GET", f"/incidents/{lab_b}")[0], 404)

        self.login("laboran_b")
        self.assertEqual(self.request("GET", f"/incidents/{own}")[0], 404)

        self.login("admin")
        self.assertEqual(self.request("GET", f"/incidents/{lab_b}")[0], 200)

    def test_reporter_detail_never_receives_or_renders_sensitive_data(self) -> None:
        incident_id = self.full_lifecycle()
        for key in ("student",):
            self.login(key)
            status, _, body = self.request("GET", f"/incidents/{incident_id}")
            self.assertEqual(status, 200)
            context = self.last_context("incidents/detail.html")

            # Context contains only the safe projection.
            for forbidden_key in (
                "incident",
                "proposals",
                "equipment",
                "assess_form",
                "decision_form",
                "complete_form",
            ):
                self.assertNotIn(forbidden_key, context)
            summary = context["summary"]
            self.assertIsInstance(summary, IncidentView)
            self.assertFalse(context["is_internal"])
            self.assertIsNone(summary.reporter_name)
            self.assertFalse(hasattr(summary, "responsibility_verdict"))
            self.assertFalse(hasattr(summary, "assessed_by"))
            self.assertFalse(hasattr(summary, "assessed_at"))
            actions = [entry.action_type for entry in summary.timeline]
            for hidden in (
                "EQUIPMENT_RESTRICTED",
                "EQUIPMENT_UNRESTRICTED",
                "PROPOSAL_CREATED",
                "PROPOSAL_APPROVED",
                "PROPOSAL_REJECTED",
            ):
                self.assertNotIn(hidden, actions)
            self.assertIn("REPAIR_COMPLETED", actions)
            self.assertIn("CLOSED", actions)
            self.assertTrue(all(entry.actor_name is None for entry in summary.timeline))
            for entry in summary.timeline:
                self.assertNotIn("manual restriction", entry.summary)
                self.assertNotIn("proposal", entry.summary.lower())

            # Rendered HTML, including attributes and hidden elements.
            text = body.decode()
            for secret in (
                SECRET_RESPONSIBILITY_NOTE,
                SECRET_RESTRICT_REASON,
                SECRET_RESTORE_NOTE,
                SECRET_PROPOSAL_NOTE,
                SECRET_ADMIN_NOTE,
                ASSESSOR_NAME,
                ADMIN_NAME,
                "USER_NEGLIGENCE",
                "User Negligence",
                "1234567",
                "1,234,567",
                "7654321",
                "7,654,321",
                "FACULTY_BUDGET",
                "Faculty Budget",
                "LAB_BUDGET",
                "Assessed by",
                "Responsibility",
                "EQUIPMENT_RESTRICTED",
                "PROPOSAL_",
                "/proposals",
                "/assess",
                "/restrict",
                "/restore",
                "/complete",
            ):
                self.assertNotIn(secret, text, secret)

            # Approved: resolution notes and final condition from logs.
            self.assertIn('data-testid="resolution-notes"', text)
            self.assertIn("Vendor replaced the display ribbon.", text)
            self.assertRegex(text, r'data-testid="final-condition">Good<')
            self.assertIn("Loose ribbon cable on display.", text)

    def test_internal_detail_shows_proposal_history_and_admin_decision(self) -> None:
        incident_id = self.full_lifecycle()
        for key in ("laboran", "admin"):
            self.login(key)
            status, _, body = self.request("GET", f"/incidents/{incident_id}")
            self.assertEqual(status, 200)
            text = body.decode()
            self.assertIn(SECRET_PROPOSAL_NOTE, text)
            self.assertIn(SECRET_ADMIN_NOTE, text)
            self.assertIn("Rp 7,654,321.00", text)
            self.assertIn(SECRET_RESPONSIBILITY_NOTE, text)
            self.assertIn(SECRET_RESTRICT_REASON, text)
            self.assertIn(ASSESSOR_NAME, text)
            self.assertIn('data-testid="proposal-decision"', text)
            self.assertIn(f"Approved by {ADMIN_NAME}", text)
            self.assertIn("Vendor Service", text)

    # -------------------------------------------------- permission checks

    def test_permission_failures_return_403(self) -> None:
        incident_id = self.report("student")
        self.assess(incident_id)
        proposal_id = self.propose(incident_id)
        cases = {
            "student": [
                f"/incidents/{incident_id}/assess",
                f"/incidents/{incident_id}/restrict",
                f"/incidents/{incident_id}/restore",
                f"/incidents/{incident_id}/proposals",
                f"/incidents/{incident_id}/proposals/{proposal_id}/approve",
                f"/incidents/{incident_id}/proposals/{proposal_id}/reject",
                f"/incidents/{incident_id}/complete",
            ],
            "admin": [
                f"/incidents/{incident_id}/assess",
                f"/incidents/{incident_id}/restrict",
                f"/incidents/{incident_id}/proposals",
                f"/incidents/{incident_id}/complete",
            ],
            "laboran": [
                f"/incidents/{incident_id}/proposals/{proposal_id}/approve",
                f"/incidents/{incident_id}/proposals/{proposal_id}/reject",
            ],
        }
        for key, paths in cases.items():
            self.login(key)
            for path in paths:
                self.assertEqual(self.post(path)[0], 403, (key, path))
        self.login("student")
        self.assertEqual(
            self.request("GET", f"/incidents/{incident_id}/proposals/new")[0], 403
        )
        self.login("admin")
        self.assertEqual(
            self.request("GET", f"/incidents/{incident_id}/proposals/new")[0], 403
        )

    def test_out_of_scope_mutations_return_404(self) -> None:
        incident_id = self.report("student", "a1")
        self.assess(incident_id)
        proposal_id = self.propose(incident_id)
        self.login("laboran_b")
        for path, form in (
            (f"/incidents/{incident_id}/assess", {
                "technical_findings": "x", "verified_severity": "MINOR",
                "responsibility_verdict": "UNRESOLVED"}),
            (f"/incidents/{incident_id}/restrict", {"reason": "x"}),
            (f"/incidents/{incident_id}/proposals", {
                "proposed_resolution_type": "INTERNAL_REPAIR",
                "proposed_estimated_cost": "10",
                "proposed_funding_source": "LAB_BUDGET",
                "proposal_notes": "x"}),
            (f"/incidents/{incident_id}/proposals", {
                "proposed_estimated_cost": "bad"}),
            (f"/incidents/{incident_id}/complete", {
                "final_condition": "GOOD", "resolution_notes": "x"}),
        ):
            self.assertEqual(self.post(path, form)[0], 404, path)
        self.assertEqual(
            self.request("GET", f"/incidents/{incident_id}/proposals/new")[0], 404
        )
        # A proposal that belongs to a different incident is hidden as 404.
        other = self.report("researcher", "b1")
        self.login("admin")
        status, _, _ = self.post(
            f"/incidents/{other}/proposals/{proposal_id}/approve",
            {"final_approved_cost": "10", "final_funding_source": "LAB_BUDGET"},
        )
        self.assertEqual(status, 404)

    # --------------------------------------------------------------- CSRF

    def test_every_post_route_validates_csrf_before_service(self) -> None:
        incident_id = self.report("student")
        self.assess(incident_id)
        proposal_id = self.propose(incident_id)
        routes = [
            ("student", "/incidents", "create_incident"),
            ("laboran", f"/incidents/{incident_id}/assess", "assess_incident"),
            ("laboran", f"/incidents/{incident_id}/restrict", "restrict_incident_equipment"),
            ("laboran", f"/incidents/{incident_id}/restore", "restore_incident_equipment"),
            ("laboran", f"/incidents/{incident_id}/proposals", "create_repair_proposal"),
            ("admin", f"/incidents/{incident_id}/proposals/{proposal_id}/approve", "approve_repair_proposal"),
            ("admin", f"/incidents/{incident_id}/proposals/{proposal_id}/reject", "reject_repair_proposal"),
            ("laboran", f"/incidents/{incident_id}/complete", "complete_incident"),
        ]
        for key, path, service_name in routes:
            self.login(key)
            self.csrf()  # ensure a session token exists
            for bad_token in (None, "", "x" * 43):
                form = {"proposed_estimated_cost": "10", "final_approved_cost": "10"}
                if bad_token is not None:
                    form["csrf_token"] = bad_token
                with patch.object(incident_routes, service_name) as service:
                    status, _, _ = self.request("POST", path, form)
                self.assertEqual(status, 403, (path, bad_token))
                service.assert_not_called()

    # ----------------------------------------------------------- assessment

    def test_assess_restrict_restore_flow(self) -> None:
        incident_id = self.report("student")
        self.login("laboran")
        status, _, body = self.request("GET", f"/incidents/{incident_id}")
        self.assertIn(b'data-testid="assess-form"', body)
        self.assertNotIn(b'data-testid="new-proposal-link"', body)

        status, _, body = self.post(
            f"/incidents/{incident_id}/assess",
            {"technical_findings": "Cracked lid.", "verified_severity": "MINOR",
             "responsibility_verdict": "PENDING_ASSESSMENT"},
        )
        self.assertEqual(status, 422)
        self.assertIn(b"Cracked lid.", body)

        status, _, _ = self.post(
            f"/incidents/{incident_id}/assess",
            {"technical_findings": "Cracked lid.", "verified_severity": "MINOR",
             "responsibility_verdict": "NORMAL_WEAR_AND_TEAR",
             "responsibility_notes": ""},
        )
        self.assertEqual(status, 303)
        incident = self.incident(incident_id)
        self.assertEqual(incident.status, IncidentStatus.UNDER_ASSESSMENT.value)
        self.assertIsNone(incident.responsibility_notes)

        self.assertEqual(self.post(f"/incidents/{incident_id}/restrict", {"reason": " "})[0], 422)
        self.assertEqual(self.post(f"/incidents/{incident_id}/restrict", {"reason": "Unsafe lid."})[0], 303)
        self.assertEqual(self.equipment("a1").operational_status, OperationalStatus.OUT_OF_SERVICE.value)
        status, _, body = self.request("GET", f"/incidents/{incident_id}")
        self.assertIn(b'data-testid="restore-form"', body)
        self.assertEqual(self.post(f"/incidents/{incident_id}/restore", {"note": ""})[0], 303)
        self.assertFalse(self.equipment("a1").is_manually_restricted)
        self.assertEqual(self.equipment("a1").operational_status, OperationalStatus.NEEDS_INSPECTION.value)

    def test_restore_blocked_by_critical_incident_rerenders_409(self) -> None:
        incident_id = self.report("student", severity="CRITICAL")
        self.service(restrict_incident_equipment, "laboran", incident_id=incident_id, reason="x")
        self.login("laboran")
        status, _, body = self.post(f"/incidents/{incident_id}/restore")
        self.assertEqual(status, 409)
        self.assertIn(b"open critical incident", body)

    # ------------------------------------------------------------ proposals

    def test_proposal_form_and_monetary_validation(self) -> None:
        incident_id = self.report("student")
        self.assess(incident_id)
        self.login("laboran")
        status, _, body = self.request("GET", f"/incidents/{incident_id}")
        self.assertIn(b'data-testid="new-proposal-link"', body)
        status, _, body = self.request("GET", f"/incidents/{incident_id}/proposals/new")
        self.assertEqual(status, 200)
        self.assertIn(b'action="/incidents/%d/proposals"' % incident_id, body)

        base = {
            "proposed_resolution_type": "INTERNAL_REPAIR",
            "proposed_funding_source": "LAB_BUDGET",
            "proposal_notes": "Replace lid hinge.",
        }
        for bad_cost in ("", "  ", "abc", "-5", "1.500", "1.500.000", "1,500",
                         "nan", "inf", "1e5", "Rp 100", "12345678901234", "0x10"):
            with patch.object(incident_routes, "create_repair_proposal") as service:
                status, _, body = self.post(
                    f"/incidents/{incident_id}/proposals",
                    {**base, "proposed_estimated_cost": bad_cost},
                )
            self.assertEqual(status, 422, bad_cost)
            service.assert_not_called()
            self.assertIn(b"Estimated cost must be", body)
            self.assertIn(b"Replace lid hinge.", body)

        with patch.object(
            incident_routes,
            "create_repair_proposal",
            wraps=incident_routes.create_repair_proposal,
        ) as service:
            status, _, _ = self.post(
                f"/incidents/{incident_id}/proposals",
                {**base, "proposed_estimated_cost": " 1500000.50 "},
            )
        self.assertEqual(status, 303)
        self.assertEqual(service.call_args.kwargs["proposed_estimated_cost"], 1500000.5)
        self.assertIsInstance(service.call_args.kwargs["proposed_estimated_cost"], float)
        self.assertEqual(self.incident(incident_id).status, IncidentStatus.PROPOSAL_SUBMITTED.value)

        status, _, body = self.post(
            f"/incidents/{incident_id}/proposals",
            {**base, "proposed_estimated_cost": "10"},
        )
        # A second submission is refused while the first awaits a decision.
        self.assertEqual(status, 409)
        self.assertIn(b"Repair proposals require an incident under assessment.", body)

    def test_proposal_requires_assessment_and_valid_enums(self) -> None:
        incident_id = self.report("student")
        self.login("laboran")
        status, _, _ = self.post(
            f"/incidents/{incident_id}/proposals",
            {"proposed_resolution_type": "INTERNAL_REPAIR", "proposed_funding_source": "LAB_BUDGET",
             "proposal_notes": "x", "proposed_estimated_cost": "10"},
        )
        self.assertEqual(status, 409)
        self.assess(incident_id)
        status, _, _ = self.post(
            f"/incidents/{incident_id}/proposals",
            {"proposed_resolution_type": "MAGIC", "proposed_funding_source": "LAB_BUDGET",
             "proposal_notes": "x", "proposed_estimated_cost": "10"},
        )
        self.assertEqual(status, 422)

    def test_admin_approve_and_reject(self) -> None:
        incident_id = self.report("student")
        self.assess(incident_id)
        proposal_id = self.propose(incident_id, cost=500.0)
        self.login("admin")
        status, _, body = self.request("GET", f"/incidents/{incident_id}")
        self.assertIn(b'value="500.00"', body)
        self.assertIn(b"/proposals/%d/approve" % proposal_id, body)

        with patch.object(incident_routes, "approve_repair_proposal") as service:
            status, _, body = self.post(
                f"/incidents/{incident_id}/proposals/{proposal_id}/approve",
                {"final_approved_cost": "-1", "final_funding_source": "LAB_BUDGET",
                 "admin_notes": "keep me"},
            )
        self.assertEqual(status, 422)
        service.assert_not_called()
        self.assertIn(b"Final approved cost must be", body)
        self.assertIn(b"keep me", body)

        status, _, _ = self.post(
            f"/incidents/{incident_id}/proposals/{proposal_id}/reject",
            {"rejection_reason": "  "},
        )
        self.assertEqual(status, 422)

        status, _, _ = self.post(
            f"/incidents/{incident_id}/proposals/{proposal_id}/reject",
            {"rejection_reason": "Too expensive."},
        )
        self.assertEqual(status, 303)
        self.assertEqual(self.incident(incident_id).status, IncidentStatus.UNDER_ASSESSMENT.value)

        second = self.propose(incident_id, cost=300.0)
        status, _, _ = self.post(
            f"/incidents/{incident_id}/proposals/{second}/approve",
            {"final_approved_cost": "250", "final_funding_source": "FACULTY_BUDGET"},
        )
        self.assertEqual(status, 303)
        with self.app.state.session_factory() as session:
            proposal = session.get(RepairProposal, second)
            self.assertEqual(proposal.approval_status, ProposalApprovalStatus.APPROVED.value)
            self.assertEqual(proposal.final_approved_cost, 250.0)
            self.assertIsNone(proposal.admin_notes)
        self.assertEqual(self.incident(incident_id).status, IncidentStatus.REPAIR_IN_PROGRESS.value)
        self.assertEqual(self.equipment("a1").operational_status, OperationalStatus.UNDER_MAINTENANCE.value)

        status, _, _ = self.post(
            f"/incidents/{incident_id}/proposals/{second}/approve",
            {"final_approved_cost": "250", "final_funding_source": "FACULTY_BUDGET"},
        )
        self.assertEqual(status, 409)

        status, _, body = self.request("GET", f"/incidents/{incident_id}")
        self.assertEqual(body.count(b'data-testid="proposal-card"'), 2)
        self.assertIn(b"Too expensive.", body)

    # ----------------------------------------------------------- completion

    def test_complete_blank_resolution_type_uses_service_default(self) -> None:
        incident_id = self.report("student")
        self.assess(incident_id)
        proposal_id = self.propose(incident_id, kind="EQUIPMENT_REPLACEMENT")
        self.service(
            approve_repair_proposal, "admin", incident_id=incident_id,
            proposal_id=proposal_id, final_approved_cost=1.0,
            final_funding_source="LAB_BUDGET",
        )
        self.login("laboran")
        status, _, body = self.post(
            f"/incidents/{incident_id}/complete",
            {"final_condition": "POOR", "resolution_type": "", "resolution_notes": "x"},
        )
        self.assertEqual(status, 422)
        with patch.object(
            incident_routes, "complete_incident", wraps=incident_routes.complete_incident
        ) as service:
            status, _, _ = self.post(
                f"/incidents/{incident_id}/complete",
                {"final_condition": "EXCELLENT", "resolution_type": "  ",
                 "resolution_notes": "New unit installed."},
            )
        self.assertEqual(status, 303)
        self.assertIsNone(service.call_args.kwargs["resolution_type"])
        self.assertEqual(self.incident(incident_id).status, IncidentStatus.CLOSED.value)
        self.assertEqual(self.equipment("a1").condition, "EXCELLENT")
        self.assertEqual(self.equipment("a1").operational_status, OperationalStatus.AVAILABLE.value)

        self.login("student")
        status, _, body = self.request("GET", f"/incidents/{incident_id}")
        text = body.decode()
        self.assertIn("New unit installed.", text)
        self.assertRegex(text, r'data-testid="final-condition">Excellent<')
        self.assertIn("Equipment Replacement", text)

        self.login("laboran")
        status, _, body = self.post(
            f"/incidents/{incident_id}/complete",
            {"final_condition": "GOOD", "resolution_notes": "again"},
        )
        self.assertEqual(status, 409)

    def test_complete_explicit_resolution_type_and_invalid_value(self) -> None:
        incident_id = self.report("student")
        self.assess(incident_id)
        self.login("laboran")
        status, _, _ = self.post(
            f"/incidents/{incident_id}/complete",
            {"final_condition": "GOOD", "resolution_type": "BOGUS", "resolution_notes": "x"},
        )
        self.assertEqual(status, 422)
        status, _, _ = self.post(
            f"/incidents/{incident_id}/complete",
            {"final_condition": "GOOD", "resolution_type": "VENDOR_SERVICE",
             "resolution_notes": "Serviced."},
        )
        self.assertEqual(status, 303)
        self.login("laboran")
        status, _, body = self.request("GET", f"/incidents/{incident_id}")
        self.assertIn(b"Resolution type: VENDOR_SERVICE.", body)

    def test_minor_report_preserves_restrictive_status_through_route(self) -> None:
        with self.app.state.session_factory() as session:
            item = session.get(Equipment, self.equipment_ids["a1"])
            item.operational_status = OperationalStatus.OUT_OF_SERVICE.value
            session.commit()
        self.login("student")
        status, _, _ = self.post(
            "/incidents",
            {"equipment_id": str(self.equipment_ids["a1"]), "incident_date": _past_wib(),
             "initial_severity": "MINOR", "description": "Minor scratch."},
        )
        self.assertEqual(status, 303)
        self.assertEqual(self.equipment("a1").operational_status, OperationalStatus.OUT_OF_SERVICE.value)

    # ------------------------------------------------- equipment integration

    def test_equipment_detail_cta_and_scoped_history(self) -> None:
        own = self.report("student", "a1")
        other = self.report("researcher", "a1")
        self.full_lifecycle()

        self.login("student")
        status, _, body = self.request("GET", f"/equipment/{self.equipment_ids['a1']}")
        self.assertEqual(status, 200)
        text = body.decode()
        self.assertIn(f'href="/incidents/new?equipment={self.equipment_ids["a1"]}"', text)
        self.assertIn(f'href="/incidents/{own}"', text)
        self.assertNotIn(f'href="/incidents/{other}"', text)
        self.assertNotIn("reported by", text)
        self.assertNotIn(SECRET_RESPONSIBILITY_NOTE, text)
        context = self.last_context("equipment/detail.html")
        self.assertTrue(all(isinstance(i, IncidentView) for i in context["incident_history"]))
        self.assertTrue(all(i.reporter_name is None for i in context["incident_history"]))
        ids = [i.id for i in context["incident_history"]]
        self.assertEqual(ids, sorted(ids, reverse=True))

        self.login("laboran")
        status, _, body = self.request("GET", f"/equipment/{self.equipment_ids['a1']}")
        self.assertIn(f'href="/incidents/{other}"'.encode(), body)
        self.assertIn(b"reported by Researcher One", body)

        self.login("admin")
        status, _, body = self.request("GET", f"/equipment/{self.equipment_ids['archived']}")
        self.assertEqual(status, 200)
        self.assertNotIn(b'data-testid="report-incident-cta"', body)
        self.assertIn(b'data-testid="equipment-incident-history"', body)


if __name__ == "__main__":
    unittest.main()
