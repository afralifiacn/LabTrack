from typing import TypeVar

from fastapi import HTTPException
from sqlalchemy import and_, exists, false, select, true
from sqlalchemy.orm import Session
from sqlalchemy.sql import ColumnElement, Select

from app.core.authorization import (
    Permission,
    get_user_role,
    require_user_permission,
)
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


Record = TypeVar("Record")


def laboratory_access_clause(
    user: User,
    laboratory_id_column: ColumnElement,
    *,
    catalog_view: bool = True,
) -> ColumnElement[bool]:
    """Return a SQL filter for a user's permitted laboratory scope.

    Callers must also require the permission for the operation being performed.
    Students and Researchers receive all-laboratory scope only for catalog views.
    """
    role = get_user_role(user)
    if role is UserRole.ADMIN:
        return true()
    if role is UserRole.LAB_ASSISTANT:
        return exists(
            select(UserLaboratory.id).where(
                UserLaboratory.user_id == user.id,
                UserLaboratory.laboratory_id == laboratory_id_column,
            )
        )
    if catalog_view and role in (UserRole.STUDENT, UserRole.RESEARCHER):
        return true()
    return false()


def scope_laboratory_query(
    statement: Select,
    user: User,
    laboratory_id_column: ColumnElement,
    *,
    catalog_view: bool = True,
) -> Select:
    """Filter a collection or individual-record query by laboratory access."""
    return statement.where(
        laboratory_access_clause(
            user,
            laboratory_id_column,
            catalog_view=catalog_view,
        )
    )


def has_laboratory_access(
    db: Session,
    user: User,
    laboratory_id: int,
    *,
    catalog_view: bool = True,
) -> bool:
    """Check a laboratory against current database assignments and role policy."""
    role = get_user_role(user)
    laboratory_exists = db.scalar(
        select(exists().where(Laboratory.id == laboratory_id))
    )
    if not laboratory_exists:
        return False
    if role is UserRole.ADMIN:
        return True
    if role is UserRole.LAB_ASSISTANT:
        return bool(
            db.scalar(
                select(
                    exists().where(
                        UserLaboratory.user_id == user.id,
                        UserLaboratory.laboratory_id == laboratory_id,
                    )
                )
            )
        )
    return catalog_view and role in (UserRole.STUDENT, UserRole.RESEARCHER)


def require_laboratory_access(
    db: Session,
    user: User,
    laboratory_id: int,
    *,
    catalog_view: bool = True,
    hide_existence: bool = False,
) -> None:
    """Raise when a caller cannot access a laboratory or its scoped resource."""
    if has_laboratory_access(
        db,
        user,
        laboratory_id,
        catalog_view=catalog_view,
    ):
        return
    if not db.scalar(select(exists().where(Laboratory.id == laboratory_id))):
        raise HTTPException(status_code=404, detail="Resource not found.")
    status_code = 404 if hide_existence else 403
    detail = "Resource not found." if hide_existence else "Laboratory access denied."
    raise HTTPException(status_code=status_code, detail=detail)


def owner_scope_clause(user: User, owner_id_column: ColumnElement) -> ColumnElement[bool]:
    """Return a filter matching records owned by this exact user."""
    get_user_role(user)
    return owner_id_column == user.id


def require_owner_access(
    user: User,
    owner_id: int,
    *,
    hide_existence: bool = True,
) -> None:
    """Require exact record ownership, suitable for owner-only actions."""
    get_user_role(user)
    if owner_id == user.id:
        return
    status_code = 404 if hide_existence else 403
    detail = "Resource not found." if hide_existence else "Record ownership required."
    raise HTTPException(status_code=status_code, detail=detail)


def resolve_inventory_actor(db: Session, actor: User | None) -> User:
    """Reload an inventory actor and require the management permission."""
    if not isinstance(actor, User):
        raise HTTPException(status_code=401, detail="Authentication required.")

    actor_id = actor.id
    if isinstance(actor_id, bool) or not isinstance(actor_id, int) or actor_id <= 0:
        raise HTTPException(status_code=401, detail="Authentication required.")

    db_actor = db.get(User, actor_id, populate_existing=True)
    if db_actor is None:
        raise HTTPException(status_code=401, detail="Authentication required.")

    require_user_permission(db_actor, Permission.MANAGE_INVENTORY)
    return db_actor


def scope_equipment_query(statement: Select, user: User) -> Select:
    if get_user_role(user) in (UserRole.STUDENT, UserRole.RESEARCHER):
        statement = statement.where(Equipment.archived_at.is_(None))
    return scope_laboratory_query(statement, user, Equipment.laboratory_id)


def scope_reagent_query(statement: Select, user: User) -> Select:
    if get_user_role(user) in (UserRole.STUDENT, UserRole.RESEARCHER):
        statement = statement.where(Reagent.archived_at.is_(None))
    return scope_laboratory_query(statement, user, Reagent.laboratory_id)


def scope_reservations_query(statement: Select, user: User) -> Select:
    """Scope reservations by owner for users and assigned lab for Laboran."""
    role = get_user_role(user)
    if role is UserRole.ADMIN:
        return statement
    if role is UserRole.LAB_ASSISTANT:
        assigned_equipment = exists(
            select(UserLaboratory.id)
            .join(
                Equipment,
                Equipment.laboratory_id == UserLaboratory.laboratory_id,
            )
            .where(
                UserLaboratory.user_id == user.id,
                Equipment.id == Reservation.equipment_id,
            )
        )
        return statement.where(assigned_equipment)
    return statement.where(owner_scope_clause(user, Reservation.user_id))


def _incident_consistency_clause() -> ColumnElement[bool]:
    return exists(
        select(Equipment.id).where(
            Equipment.id == EquipmentIncident.equipment_id,
            Equipment.laboratory_id == EquipmentIncident.laboratory_id,
        )
    )


def incident_scope_clause(user: User) -> ColumnElement[bool]:
    """Filter incidents by visibility and require equipment/lab consistency."""
    role = get_user_role(user)
    consistent = _incident_consistency_clause()
    if role is UserRole.ADMIN:
        return consistent
    if role is UserRole.LAB_ASSISTANT:
        assigned_laboratory = exists(
            select(UserLaboratory.id).where(
                UserLaboratory.user_id == user.id,
                UserLaboratory.laboratory_id == EquipmentIncident.laboratory_id,
            )
        )
        return and_(consistent, assigned_laboratory)
    return and_(consistent, EquipmentIncident.reported_by_id == user.id)


def scope_incidents_query(statement: Select, user: User) -> Select:
    return statement.where(incident_scope_clause(user))


def scope_incident_logs_query(statement: Select, user: User) -> Select:
    visible_parent = exists(
        select(EquipmentIncident.id).where(
            EquipmentIncident.id == IncidentLog.incident_id,
            incident_scope_clause(user),
        )
    )
    return statement.where(visible_parent)


def scope_repair_proposals_query(statement: Select, user: User) -> Select:
    role = get_user_role(user)
    if role not in (UserRole.ADMIN, UserRole.LAB_ASSISTANT):
        return statement.where(false())
    visible_parent = exists(
        select(EquipmentIncident.id).where(
            EquipmentIncident.id == RepairProposal.incident_id,
            incident_scope_clause(user),
        )
    )
    return statement.where(visible_parent)


def _scoped_record_or_404(db: Session, statement: Select) -> Record:
    record = db.scalar(statement)
    if record is None:
        raise HTTPException(status_code=404, detail="Resource not found.")
    return record


def get_scoped_equipment(db: Session, user: User, equipment_id: int) -> Equipment:
    statement = scope_equipment_query(
        select(Equipment).where(Equipment.id == equipment_id),
        user,
    )
    return _scoped_record_or_404(db, statement)


def get_scoped_reagent(db: Session, user: User, reagent_id: int) -> Reagent:
    statement = scope_reagent_query(
        select(Reagent).where(Reagent.id == reagent_id),
        user,
    )
    return _scoped_record_or_404(db, statement)


def get_scoped_reservation(db: Session, user: User, reservation_id: int) -> Reservation:
    statement = scope_reservations_query(
        select(Reservation).where(Reservation.id == reservation_id),
        user,
    )
    return _scoped_record_or_404(db, statement)


def get_scoped_incident(
    db: Session,
    user: User,
    incident_id: int,
) -> EquipmentIncident:
    statement = scope_incidents_query(
        select(EquipmentIncident).where(EquipmentIncident.id == incident_id),
        user,
    )
    return _scoped_record_or_404(db, statement)


def get_scoped_incident_log(db: Session, user: User, log_id: int) -> IncidentLog:
    statement = scope_incident_logs_query(
        select(IncidentLog).where(IncidentLog.id == log_id),
        user,
    )
    return _scoped_record_or_404(db, statement)


def get_scoped_repair_proposal(
    db: Session,
    user: User,
    proposal_id: int,
) -> RepairProposal:
    statement = scope_repair_proposals_query(
        select(RepairProposal).where(RepairProposal.id == proposal_id),
        user,
    )
    return _scoped_record_or_404(db, statement)


def get_scoped_laboratory(db: Session, user: User, laboratory_id: int) -> Laboratory:
    statement = scope_laboratory_query(
        select(Laboratory).where(Laboratory.id == laboratory_id),
        user,
        Laboratory.id,
    )
    return _scoped_record_or_404(db, statement)
