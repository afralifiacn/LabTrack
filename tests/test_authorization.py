import asyncio
import json
import unittest
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
from urllib.parse import urlencode, urlsplit

from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy import select

from app.core.authorization import (
    AUTH_USER_SESSION_KEY,
    Permission,
    ROLE_PERMISSIONS,
    get_current_user,
    require_permission,
)
from app.core.config import Settings
from app.core.database import Base, create_database_engine
from app.factory import create_app
from app.models import (
    Equipment,
    EquipmentIncident,
    IncidentLog,
    Laboratory,
    Reagent,
    RepairProposal,
    Reservation,
    User,
    UserLaboratory,
    UserRole,
)
from app.services.authorization import (
    get_scoped_equipment,
    get_scoped_incident,
    get_scoped_incident_log,
    get_scoped_laboratory,
    get_scoped_reagent,
    get_scoped_repair_proposal,
    get_scoped_reservation,
    has_laboratory_access,
    require_laboratory_access,
    require_owner_access,
    scope_equipment_query,
    scope_incident_logs_query,
    scope_incidents_query,
    scope_reagent_query,
    scope_repair_proposals_query,
    scope_reservations_query,
)


TEST_SECRET_KEY = "LabTrack-test-authorization-key-2026-11-10"


class ASGIClient:
    def __init__(self, app):
        self.app = app
        self.cookies: dict[str, str] = {}

    async def request(self, method: str, path: str, form: dict | None = None):
        parsed = urlsplit(path)
        body = urlencode(form or {}).encode("utf-8") if method == "POST" else b""
        headers = [(b"host", b"testserver")]
        if self.cookies:
            cookie_header = "; ".join(
                f"{name}={value}" for name, value in self.cookies.items()
            )
            headers.append((b"cookie", cookie_header.encode("ascii")))
        if method == "POST":
            headers.extend(
                [
                    (b"content-type", b"application/x-www-form-urlencoded"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ]
            )

        messages = []
        request_sent = False

        async def receive():
            nonlocal request_sent
            if request_sent:
                return {"type": "http.disconnect"}
            request_sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(message):
            messages.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": parsed.path,
            "raw_path": parsed.path.encode("ascii"),
            "query_string": parsed.query.encode("ascii"),
            "root_path": "",
            "headers": headers,
            "server": ("testserver", 80),
            "client": ("testclient", 50000),
        }
        await self.app(scope, receive, send)
        start = next(item for item in messages if item["type"] == "http.response.start")
        response_headers = dict(start["headers"])
        set_cookie = response_headers.get(b"set-cookie")
        if set_cookie:
            parsed_cookies = SimpleCookie()
            parsed_cookies.load(set_cookie.decode("latin-1"))
            for name, morsel in parsed_cookies.items():
                self.cookies[name] = morsel.value
        response_body = b"".join(
            item.get("body", b"")
            for item in messages
            if item["type"] == "http.response.body"
        )
        return start["status"], response_headers, response_body


class AuthorizationTests(unittest.TestCase):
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
        self.app.add_api_route(
            "/_test/current-user",
            self.current_user_probe,
            methods=["GET"],
        )
        for permission in Permission:
            self.app.add_api_route(
                f"/_test/permission/{permission.value}",
                self.permission_probe(permission),
                methods=["GET"],
            )
        self.client = ASGIClient(self.app)
        self.create_test_records()

    def tearDown(self) -> None:
        self.engine.dispose()

    async def set_test_identity(self, request: Request):
        form = await request.form()
        request.session.clear()
        raw_user_id = form.get("user_id")
        if isinstance(raw_user_id, str):
            try:
                request.session[AUTH_USER_SESSION_KEY] = int(raw_user_id)
            except ValueError:
                request.session[AUTH_USER_SESSION_KEY] = raw_user_id
        forged_role = form.get("role")
        if isinstance(forged_role, str):
            request.session["role"] = forged_role
        return PlainTextResponse("session set")

    async def current_user_probe(
        self,
        current_user: User = Depends(get_current_user),
    ):
        return JSONResponse(
            {"user_id": current_user.id, "role": current_user.role}
        )

    def permission_probe(self, permission: Permission):
        async def endpoint(
            current_user: User = Depends(require_permission(permission)),
        ):
            return JSONResponse({"user_id": current_user.id})

        return endpoint

    def fetch(self, method: str, path: str, form: dict | None = None):
        return asyncio.run(self.client.request(method, path, form))

    def assert_http_error(self, status_code: int, operation) -> None:
        with self.assertRaises(HTTPException) as raised:
            operation()
        self.assertEqual(raised.exception.status_code, status_code)

    def set_identity(self, user_id: int | str | None, *, role: str | None = None):
        form = {}
        if user_id is not None:
            form["user_id"] = str(user_id)
        if role is not None:
            form["role"] = role
        self.fetch("POST", "/_test/identity", form)

    def create_test_records(self) -> None:
        with self.app.state.session_factory() as session:
            self.labs = {
                "a": Laboratory(name="Lab A", code="LAB-A", room_location="A"),
                "b": Laboratory(name="Lab B", code="LAB-B", room_location="B"),
                "c": Laboratory(name="Lab C", code="LAB-C", room_location="C"),
            }
            session.add_all(self.labs.values())
            session.flush()

            roles = {
                "admin": UserRole.ADMIN,
                "laboran": UserRole.LAB_ASSISTANT,
                "unassigned_laboran": UserRole.LAB_ASSISTANT,
                "other_laboran": UserRole.LAB_ASSISTANT,
                "student": UserRole.STUDENT,
                "researcher": UserRole.RESEARCHER,
                "other_student": UserRole.STUDENT,
            }
            self.users = {
                key: User(
                    name=key,
                    email=f"{key}@example.test",
                    password_hash="not-used-by-authorization-tests",
                    role=role,
                )
                for key, role in roles.items()
            }
            session.add_all(self.users.values())
            session.flush()
            session.add_all(
                [
                    UserLaboratory(
                        user_id=self.users["laboran"].id,
                        laboratory_id=self.labs["a"].id,
                    ),
                    UserLaboratory(
                        id=9001,
                        user_id=self.users["other_laboran"].id,
                        laboratory_id=self.labs["b"].id,
                    ),
                ]
            )

            self.equipment = {
                key: Equipment(
                    laboratory_id=lab.id,
                    asset_code=f"EQ-{key.upper()}",
                    name=f"Equipment {key}",
                    storage_location="Bench",
                )
                for key, lab in self.labs.items()
            }
            session.add_all(self.equipment.values())
            self.reagents = {
                key: Reagent(
                    laboratory_id=lab.id,
                    name=f"Reagent {key}",
                    batch_number=f"BATCH-{key.upper()}",
                    quantity=1,
                    unit="mL",
                    min_threshold=0,
                    storage_location="Cabinet",
                    expiration_date=datetime.now(timezone.utc).date()
                    + timedelta(days=30),
                )
                for key, lab in self.labs.items()
            }
            session.add_all(self.reagents.values())
            session.flush()

            start_time = datetime.now(timezone.utc) + timedelta(days=2)
            self.reservations = {
                "student_a": Reservation(
                    equipment_id=self.equipment["a"].id,
                    user_id=self.users["student"].id,
                    start_time=start_time,
                    end_time=start_time + timedelta(hours=1),
                    purpose="Student reservation",
                ),
                "student_b": Reservation(
                    equipment_id=self.equipment["b"].id,
                    user_id=self.users["student"].id,
                    start_time=start_time + timedelta(hours=2),
                    end_time=start_time + timedelta(hours=3),
                    purpose="Cross-lab student reservation",
                ),
                "researcher_b": Reservation(
                    equipment_id=self.equipment["b"].id,
                    user_id=self.users["researcher"].id,
                    start_time=start_time + timedelta(hours=4),
                    end_time=start_time + timedelta(hours=5),
                    purpose="Researcher reservation",
                ),
                "other_student_a": Reservation(
                    equipment_id=self.equipment["a"].id,
                    user_id=self.users["other_student"].id,
                    start_time=start_time + timedelta(hours=6),
                    end_time=start_time + timedelta(hours=7),
                    purpose="Other student reservation",
                ),
            }
            session.add_all(self.reservations.values())
            session.flush()

            incident_specs = {
                "student_a": ("a", "a", "student"),
                "researcher_b": ("b", "b", "researcher"),
                "other_student_a": ("a", "a", "other_student"),
                "inconsistent": ("b", "a", "student"),
            }
            self.incidents = {
                key: EquipmentIncident(
                    laboratory_id=self.labs[lab_key].id,
                    equipment_id=self.equipment[equipment_key].id,
                    reported_by_id=self.users[reporter_key].id,
                    incident_date=datetime.now(timezone.utc),
                    description=f"Incident {key}",
                )
                for key, (lab_key, equipment_key, reporter_key) in incident_specs.items()
            }
            session.add_all(self.incidents.values())
            session.flush()
            self.logs = {
                key: IncidentLog(
                    incident_id=incident.id,
                    actor_id=self.users["laboran"].id,
                    action_type="ASSESSED",
                    summary=f"Log {key}",
                )
                for key, incident in self.incidents.items()
            }
            self.proposals = {
                key: RepairProposal(
                    incident_id=incident.id,
                    created_by_id=self.users["laboran"].id,
                    proposal_notes=f"Proposal {key}",
                )
                for key, incident in self.incidents.items()
            }
            session.add_all([*self.logs.values(), *self.proposals.values()])
            session.commit()
            self.user_ids = {key: user.id for key, user in self.users.items()}
            self.lab_ids = {key: lab.id for key, lab in self.labs.items()}
            self.equipment_ids = {
                key: record.id for key, record in self.equipment.items()
            }
            self.reagent_ids = {key: record.id for key, record in self.reagents.items()}
            self.reservation_ids = {
                key: record.id for key, record in self.reservations.items()
            }
            self.incident_ids = {key: record.id for key, record in self.incidents.items()}
            self.log_ids = {key: record.id for key, record in self.logs.items()}
            self.proposal_ids = {
                key: record.id for key, record in self.proposals.items()
            }

    def test_identity_rejects_missing_malformed_deleted_and_invalid_role(self) -> None:
        missing_client = ASGIClient(self.app)
        status, _, _ = asyncio.run(
            missing_client.request("GET", "/_test/current-user")
        )
        self.assertEqual(status, 401)

        self.set_identity("not-an-integer")
        self.assertEqual(self.fetch("GET", "/_test/current-user")[0], 401)
        self.set_identity(0)
        self.assertEqual(self.fetch("GET", "/_test/current-user")[0], 401)
        self.set_identity(999999)
        self.assertEqual(self.fetch("GET", "/_test/current-user")[0], 401)

        with self.app.state.session_factory() as session:
            user = session.get(User, self.user_ids["student"])
            user.role = "ROOT"
            session.commit()
        self.set_identity(self.user_ids["student"])
        self.assertEqual(self.fetch("GET", "/_test/current-user")[0], 401)

    def test_valid_identity_resolves_the_database_user(self) -> None:
        self.set_identity(self.user_ids["student"], role="ADMIN")
        status, _, body = self.fetch("GET", "/_test/current-user")
        self.assertEqual(status, 200)
        self.assertEqual(
            json.loads(body),
            {"user_id": self.user_ids["student"], "role": UserRole.STUDENT.value},
        )

    def test_role_changes_are_effective_and_forged_session_role_is_ignored(self) -> None:
        student_id = self.user_ids["student"]
        self.set_identity(student_id, role=UserRole.ADMIN.value)
        self.assertEqual(
            self.fetch("GET", f"/_test/permission/{Permission.MANAGE_USERS.value}")[0],
            403,
        )

        with self.app.state.session_factory() as session:
            student = session.get(User, student_id)
            student.role = UserRole.ADMIN.value
            session.commit()
        self.assertEqual(
            self.fetch("GET", f"/_test/permission/{Permission.MANAGE_USERS.value}")[0],
            200,
        )

    def test_permission_dependencies_return_401_and_403(self) -> None:
        anonymous = ASGIClient(self.app)
        unauthenticated, _, _ = asyncio.run(
            anonymous.request(
                "GET", f"/_test/permission/{Permission.VIEW_CATALOG.value}"
            )
        )
        self.assertEqual(unauthenticated, 401)

        self.set_identity(self.user_ids["student"])
        forbidden = self.fetch(
            "GET", f"/_test/permission/{Permission.MANAGE_USERS.value}"
        )
        self.assertEqual(forbidden[0], 403)

    def test_every_role_has_only_its_declared_permissions(self) -> None:
        expected = {
            UserRole.ADMIN: {
                Permission.VIEW_CATALOG,
                Permission.MANAGE_INVENTORY,
                Permission.CREATE_RESERVATION,
                Permission.VIEW_RESERVATIONS,
                Permission.CANCEL_OWN_RESERVATION,
                Permission.REPORT_INCIDENT,
                Permission.VIEW_INCIDENTS,
                Permission.VIEW_REPAIR_PROPOSALS,
                Permission.APPROVE_REPAIR_PROPOSALS,
                Permission.MANAGE_USERS,
                Permission.RESET_DEMO,
            },
            UserRole.LAB_ASSISTANT: {
                Permission.VIEW_CATALOG,
                Permission.MANAGE_INVENTORY,
                Permission.CREATE_RESERVATION,
                Permission.VIEW_RESERVATIONS,
                Permission.REVIEW_RESERVATIONS,
                Permission.CANCEL_OWN_RESERVATION,
                Permission.REPORT_INCIDENT,
                Permission.VIEW_INCIDENTS,
                Permission.ASSESS_INCIDENTS,
                Permission.VIEW_REPAIR_PROPOSALS,
                Permission.CREATE_REPAIR_PROPOSAL,
            },
            UserRole.STUDENT: {
                Permission.VIEW_CATALOG,
                Permission.CREATE_RESERVATION,
                Permission.VIEW_RESERVATIONS,
                Permission.CANCEL_OWN_RESERVATION,
                Permission.REPORT_INCIDENT,
                Permission.VIEW_INCIDENTS,
            },
            UserRole.RESEARCHER: {
                Permission.VIEW_CATALOG,
                Permission.CREATE_RESERVATION,
                Permission.VIEW_RESERVATIONS,
                Permission.CANCEL_OWN_RESERVATION,
                Permission.REPORT_INCIDENT,
                Permission.VIEW_INCIDENTS,
            },
        }
        self.assertEqual(ROLE_PERMISSIONS, {role: frozenset(values) for role, values in expected.items()})

        for role, user_key in (
            (UserRole.ADMIN, "admin"),
            (UserRole.LAB_ASSISTANT, "laboran"),
            (UserRole.STUDENT, "student"),
            (UserRole.RESEARCHER, "researcher"),
        ):
            with self.subTest(role=role.value):
                self.set_identity(self.user_ids[user_key])
                for permission in Permission:
                    expected_status = 200 if permission in expected[role] else 403
                    with self.subTest(permission=permission.value):
                        status, _, _ = self.fetch(
                            "GET", f"/_test/permission/{permission.value}"
                        )
                        self.assertEqual(status, expected_status)

    def test_admin_and_laboratory_assignments_control_laboratory_access(self) -> None:
        with self.app.state.session_factory() as session:
            admin = session.get(User, self.user_ids["admin"])
            laboran = session.get(User, self.user_ids["laboran"])
            unassigned = session.get(User, self.user_ids["unassigned_laboran"])
            other_laboran = session.get(User, self.user_ids["other_laboran"])

            for laboratory_id in self.lab_ids.values():
                self.assertTrue(
                    has_laboratory_access(session, admin, laboratory_id)
                )
            self.assertFalse(has_laboratory_access(session, admin, 9999))
            self.assertFalse(
                has_laboratory_access(
                    session,
                    session.get(User, self.user_ids["student"]),
                    9999,
                )
            )
            self.assert_http_error(
                404,
                lambda: require_laboratory_access(
                    session,
                    admin,
                    9999,
                ),
            )
            self.assertTrue(
                has_laboratory_access(session, laboran, self.lab_ids["a"])
            )
            self.assertFalse(
                has_laboratory_access(session, laboran, self.lab_ids["b"])
            )
            self.assertFalse(
                has_laboratory_access(session, unassigned, self.lab_ids["a"])
            )
            self.assertTrue(
                has_laboratory_access(session, other_laboran, self.lab_ids["b"])
            )
            self.assertFalse(
                has_laboratory_access(session, laboran, 9001)
            )
            self.assert_http_error(
                403,
                lambda: require_laboratory_access(
                    session,
                    laboran,
                    self.lab_ids["b"],
                    catalog_view=False,
                ),
            )

    def test_laboran_catalog_queries_and_individual_records_are_assignment_scoped(self) -> None:
        with self.app.state.session_factory() as session:
            laboran = session.get(User, self.user_ids["laboran"])
            equipment_ids = {
                item.id
                for item in session.scalars(
                    scope_equipment_query(select(Equipment), laboran)
                )
            }
            self.assertEqual(equipment_ids, {self.equipment_ids["a"]})
            self.assertEqual(
                get_scoped_equipment(session, laboran, self.equipment_ids["a"]).id,
                self.equipment_ids["a"],
            )
            self.assert_http_error(
                404,
                lambda: get_scoped_equipment(
                    session,
                    laboran,
                    self.equipment_ids["b"],
                ),
            )

            unassigned = session.get(User, self.user_ids["unassigned_laboran"])
            self.assertEqual(
                list(session.scalars(scope_equipment_query(select(Equipment), unassigned))),
                [],
            )
            self.assertEqual(
                list(session.scalars(scope_reagent_query(select(Reagent), laboran))),
                [session.get(Reagent, self.reagent_ids["a"])],
            )
            self.assertEqual(
                get_scoped_reagent(session, laboran, self.reagent_ids["a"]).id,
                self.reagent_ids["a"],
            )
            self.assert_http_error(
                404,
                lambda: get_scoped_reagent(
                    session,
                    laboran,
                    self.reagent_ids["b"],
                ),
            )

    def test_catalog_view_is_cross_lab_but_inventory_management_is_denied(self) -> None:
        with self.app.state.session_factory() as session:
            for role, user_key in (
                (UserRole.STUDENT, "student"),
                (UserRole.RESEARCHER, "researcher"),
            ):
                user = session.get(User, self.user_ids[user_key])
                with self.subTest(role=role.value):
                    equipment = list(
                        session.scalars(scope_equipment_query(select(Equipment), user))
                    )
                    reagents = list(
                        session.scalars(scope_reagent_query(select(Reagent), user))
                    )
                    self.assertEqual(len(equipment), 3)
                    self.assertEqual(len(reagents), 3)
                    self.assertEqual(
                        get_scoped_laboratory(session, user, self.lab_ids["c"]).id,
                        self.lab_ids["c"],
                    )
                    self.assertTrue(
                        has_laboratory_access(
                            session,
                            user,
                            self.lab_ids["c"],
                            catalog_view=True,
                        )
                    )
                    self.assertFalse(
                        has_laboratory_access(
                            session,
                            user,
                            self.lab_ids["c"],
                            catalog_view=False,
                        )
                    )

    def test_student_cannot_manage_inventory_and_forged_assignment_cannot_grant_scope(self) -> None:
        self.set_identity(self.user_ids["student"], role=UserRole.ADMIN.value)
        self.assertEqual(
            self.fetch(
                "GET", f"/_test/permission/{Permission.MANAGE_INVENTORY.value}"
            )[0],
            403,
        )
        self.assertEqual(
            self.fetch(
                "GET", f"/_test/permission/{Permission.VIEW_CATALOG.value}"
            )[0],
            200,
        )
        with self.app.state.session_factory() as session:
            laboran = session.get(User, self.user_ids["laboran"])
            self.assert_http_error(
                404,
                lambda: require_laboratory_access(
                    session,
                    laboran,
                    9001,
                    catalog_view=False,
                ),
            )

    def test_students_and_researchers_are_limited_to_owned_reservations_and_incidents(self) -> None:
        with self.app.state.session_factory() as session:
            student = session.get(User, self.user_ids["student"])
            student_reservations = {
                row.id
                for row in session.scalars(
                    scope_reservations_query(select(Reservation), student)
                )
            }
            self.assertEqual(
                student_reservations,
                {
                    self.reservation_ids["student_a"],
                    self.reservation_ids["student_b"],
                },
            )
            self.assertEqual(
                get_scoped_reservation(
                    session,
                    student,
                    self.reservation_ids["student_b"],
                ).id,
                self.reservation_ids["student_b"],
            )
            self.assert_http_error(
                404,
                lambda: get_scoped_reservation(
                    session,
                    student,
                    self.reservation_ids["researcher_b"],
                ),
            )
            self.assert_http_error(
                404,
                lambda: get_scoped_reservation(
                    session,
                    student,
                    self.reservation_ids["other_student_a"],
                ),
            )

            student_incidents = {
                row.id
                for row in session.scalars(
                    scope_incidents_query(select(EquipmentIncident), student)
                )
            }
            self.assertEqual(student_incidents, {self.incident_ids["student_a"]})
            self.assertEqual(
                get_scoped_incident(
                    session,
                    student,
                    self.incident_ids["student_a"],
                ).id,
                self.incident_ids["student_a"],
            )
            self.assert_http_error(
                404,
                lambda: get_scoped_incident(
                    session,
                    student,
                    self.incident_ids["other_student_a"],
                ),
            )
            researcher = session.get(User, self.user_ids["researcher"])
            researcher_incidents = {
                row.id
                for row in session.scalars(
                    scope_incidents_query(select(EquipmentIncident), researcher)
                )
            }
            self.assertEqual(
                researcher_incidents,
                {self.incident_ids["researcher_b"]},
            )
            self.assertEqual(
                get_scoped_incident(
                    session,
                    researcher,
                    self.incident_ids["researcher_b"],
                ).id,
                self.incident_ids["researcher_b"],
            )
            require_owner_access(student, student.id)
            self.assert_http_error(
                403,
                lambda: require_owner_access(
                    student,
                    self.user_ids["researcher"],
                    hide_existence=False,
                ),
            )

    def test_admin_and_laboran_have_their_respective_reservation_and_incident_visibility(self) -> None:
        with self.app.state.session_factory() as session:
            admin = session.get(User, self.user_ids["admin"])
            admin_reservations = list(
                session.scalars(scope_reservations_query(select(Reservation), admin))
            )
            self.assertEqual(len(admin_reservations), 4)
            admin_incidents = list(
                session.scalars(scope_incidents_query(select(EquipmentIncident), admin))
            )
            self.assertEqual(
                {item.id for item in admin_incidents},
                {
                    self.incident_ids["student_a"],
                    self.incident_ids["researcher_b"],
                    self.incident_ids["other_student_a"],
                },
            )

            laboran = session.get(User, self.user_ids["laboran"])
            laboran_reservations = {
                row.id
                for row in session.scalars(
                    scope_reservations_query(select(Reservation), laboran)
                )
            }
            self.assertEqual(
                laboran_reservations,
                {
                    self.reservation_ids["student_a"],
                    self.reservation_ids["other_student_a"],
                },
            )
            laboran_incidents = {
                row.id
                for row in session.scalars(
                    scope_incidents_query(select(EquipmentIncident), laboran)
                )
            }
            self.assertEqual(
                laboran_incidents,
                {
                    self.incident_ids["student_a"],
                    self.incident_ids["other_student_a"],
                },
            )

    def test_incident_consistency_and_parent_scope_apply_to_nested_records(self) -> None:
        with self.app.state.session_factory() as session:
            student = session.get(User, self.user_ids["student"])
            self.assert_http_error(
                404,
                lambda: get_scoped_incident(
                    session,
                    student,
                    self.incident_ids["inconsistent"],
                ),
            )
            admin = session.get(User, self.user_ids["admin"])
            self.assert_http_error(
                404,
                lambda: get_scoped_incident(
                    session,
                    admin,
                    self.incident_ids["inconsistent"],
                ),
            )

            student_logs = {
                row.id
                for row in session.scalars(
                    scope_incident_logs_query(select(IncidentLog), student)
                )
            }
            self.assertEqual(student_logs, {self.log_ids["student_a"]})
            self.assertEqual(
                get_scoped_incident_log(
                    session,
                    student,
                    self.log_ids["student_a"],
                ).id,
                self.log_ids["student_a"],
            )
            self.assert_http_error(
                404,
                lambda: get_scoped_incident_log(
                    session,
                    student,
                    self.log_ids["researcher_b"],
                ),
            )

            laboran = session.get(User, self.user_ids["laboran"])
            laboran_proposals = {
                row.id
                for row in session.scalars(
                    scope_repair_proposals_query(select(RepairProposal), laboran)
                )
            }
            self.assertEqual(
                laboran_proposals,
                {
                    self.proposal_ids["student_a"],
                    self.proposal_ids["other_student_a"],
                },
            )
            self.assertEqual(
                get_scoped_repair_proposal(
                    session,
                    laboran,
                    self.proposal_ids["student_a"],
                ).id,
                self.proposal_ids["student_a"],
            )
            self.assert_http_error(
                404,
                lambda: get_scoped_repair_proposal(
                    session,
                    laboran,
                    self.proposal_ids["researcher_b"],
                ),
            )

            student_proposals = list(
                session.scalars(
                    scope_repair_proposals_query(
                        select(RepairProposal),
                        student,
                    )
                )
            )
            self.assertEqual(student_proposals, [])

    def test_public_homepage_and_health_remain_public(self) -> None:
        anonymous = ASGIClient(self.app)
        home_status, _, _ = asyncio.run(anonymous.request("GET", "/"))
        health_status, _, health_body = asyncio.run(
            anonymous.request("GET", "/health")
        )
        self.assertEqual(home_status, 200)
        self.assertEqual(health_status, 200)
        self.assertEqual(json.loads(health_body)["status"], "healthy")


if __name__ == "__main__":
    unittest.main()
