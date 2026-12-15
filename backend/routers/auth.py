from datetime import datetime, timedelta
from typing import Optional, List
from fastapi import APIRouter, Depends, HTTPException, status, Request, Query
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel
from sqlalchemy.orm import Session
from sqlalchemy import desc

from backend.config import settings
from backend.database import get_db
from backend.models import User, PasswordChangeRequest
from backend.schemas import Token, UserResponse, UserBase
from backend.auth import (
    verify_password, create_access_token, get_current_user,
    get_password_hash, oauth2_scheme, require_webmaster
)
from backend.security import login_rate_limiter, get_client_ip, validate_no_banned_terms

router = APIRouter(prefix="/auth", tags=["Authentication & Roles"])

class LoginRequest(BaseModel):
    username: str
    password: str

class RoleSwitchRequest(BaseModel):
    target_role: Optional[str] = None
    target_username: Optional[str] = None
    target_division_id: Optional[int] = None

class PasswordChangeSubmission(BaseModel):
    current_password: str
    new_password: str
    reason: Optional[str] = None

class PasswordChangeReview(BaseModel):
    action: str  # APPROVE or REJECT
    review_note: Optional[str] = None

def _serialize_user_profile(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "full_name": user.full_name,
        "role": user.role,
        "designation": user.designation,
        "office_zone_id": user.office_zone_id,
        "office_circle_id": user.office_circle_id,
        "office_division_id": user.office_division_id,
        "office_zone_name": user.zone.name if user.zone else None,
        "office_circle_name": user.circle.name if user.circle else None,
        "office_division_name": user.division.name if user.division else None,
        "is_active": user.is_active,
        "created_at": user.created_at,
        "updated_at": user.updated_at,
    }

def _serialize_pwd_request(req: PasswordChangeRequest) -> dict:
    u = req.user
    reviewer = req.reviewed_by
    return {
        "id": req.id,
        "user_id": req.user_id,
        "username": u.username if u else None,
        "full_name": u.full_name if u else None,
        "role": u.role if u else None,
        "designation": u.designation if u else None,
        "office_division_name": u.division.name if (u and u.division) else None,
        "reason": req.reason,
        "status": req.status,
        "reviewed_by_id": req.reviewed_by_id,
        "reviewed_by_name": reviewer.full_name if reviewer else None,
        "reviewed_by_role": reviewer.role if reviewer else None,
        "review_note": req.review_note,
        "created_at": req.created_at.isoformat() if req.created_at else None,
        "reviewed_at": req.reviewed_at.isoformat() if req.reviewed_at else None,
    }

@router.post("/token", response_model=Token)
def login_for_access_token(
    request: Request,
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db)
):
    ip = get_client_ip(request)
    login_rate_limiter.check(ip)

    user = db.query(User).filter(User.username == form_data.username).first()
    if not user or not verify_password(form_data.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="User account is inactive.")

    access_token = create_access_token(
        data={"sub": user.username, "role": user.role, "id": user.id}
    )
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "user": _serialize_user_profile(user)
    }

@router.post("/login", response_model=Token)
def login_json(
    request: Request,
    req: LoginRequest,
    db: Session = Depends(get_db)
):
    ip = get_client_ip(request)
    login_rate_limiter.check(ip)

    user = db.query(User).filter(User.username == req.username).first()
    if not user or not verify_password(req.password, user.hashed_password):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Incorrect username or password")
    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="User account is inactive.")

    access_token = create_access_token(
        data={"sub": user.username, "role": user.role, "id": user.id}
    )
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "user": _serialize_user_profile(user)
    }

@router.get("/me", response_model=UserResponse)
def read_users_me(current_user: User = Depends(get_current_user)):
    return _serialize_user_profile(current_user)

@router.post("/password-change-request")
def submit_password_change_request(
    req: PasswordChangeSubmission,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Allows any authenticated user to submit a password change request.
    - Regular users: stored as a bcrypt-hashed PENDING request awaiting Supreme/Webmaster approval.
    - Supreme / Webmaster: applied immediately.
    """
    if not verify_password(req.current_password, current_user.hashed_password):
        raise HTTPException(status_code=400, detail="Current password is incorrect.")

    if not req.new_password or len(req.new_password) < 8:
        raise HTTPException(status_code=400, detail="New password must be at least 8 characters in length.")

    if req.current_password == req.new_password:
        raise HTTPException(status_code=400, detail="New password must be different from your current password.")

    new_hash = get_password_hash(req.new_password)

    # Supreme & Webmaster apply their own password change immediately
    if current_user.role in (settings.ROLE_SUPREME, settings.ROLE_WEBMASTER):
        current_user.hashed_password = new_hash
        db.commit()
        return {
            "status": "APPROVED",
            "applied_immediately": True,
            "message": "Your password has been updated immediately."
        }

    # Supersede any prior pending request by this user
    existing_pending = db.query(PasswordChangeRequest).filter(
        PasswordChangeRequest.user_id == current_user.id,
        PasswordChangeRequest.status == "PENDING"
    ).all()
    for old_req in existing_pending:
        old_req.status = "REJECTED"
        old_req.review_note = "Superseded by a newer password change request."
        old_req.reviewed_at = datetime.utcnow()

    pwd_req = PasswordChangeRequest(
        user_id=current_user.id,
        requested_password_hash=new_hash,
        reason=(req.reason or "").strip() or None,
        status="PENDING",
    )
    db.add(pwd_req)
    db.commit()
    db.refresh(pwd_req)

    return {
        "status": "PENDING",
        "applied_immediately": False,
        "request_id": pwd_req.id,
        "message": "Password change request submitted. It will take effect once approved by Supreme or Webmaster authority."
    }

@router.get("/password-change-request/mine")
def get_my_password_change_requests(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    rows = (
        db.query(PasswordChangeRequest)
        .filter(PasswordChangeRequest.user_id == current_user.id)
        .order_by(desc(PasswordChangeRequest.created_at))
        .limit(10)
        .all()
    )
    return [_serialize_pwd_request(r) for r in rows]

@router.get("/password-change-requests")
def list_password_change_requests(
    status_filter: Optional[str] = Query(None, alias="status"),
    current_user: User = Depends(require_webmaster),
    db: Session = Depends(get_db)
):
    query = db.query(PasswordChangeRequest)
    if status_filter:
        query = query.filter(PasswordChangeRequest.status == status_filter.upper())
    rows = query.order_by(desc(PasswordChangeRequest.created_at)).limit(100).all()
    return [_serialize_pwd_request(r) for r in rows]

@router.post("/password-change-requests/{request_id}/review")
def review_password_change_request(
    request_id: int,
    review: PasswordChangeReview,
    current_user: User = Depends(require_webmaster),
    db: Session = Depends(get_db)
):
    pwd_req = db.query(PasswordChangeRequest).filter(PasswordChangeRequest.id == request_id).first()
    if not pwd_req:
        raise HTTPException(status_code=404, detail="Password change request not found.")
    if pwd_req.status != "PENDING":
        raise HTTPException(status_code=400, detail=f"Request is already {pwd_req.status}.")

    target_user = db.query(User).filter(User.id == pwd_req.user_id).first()
    if not target_user:
        raise HTTPException(status_code=404, detail="Requesting user not found.")

    if target_user.role == settings.ROLE_SUPREME and current_user.role != settings.ROLE_SUPREME:
        raise HTTPException(status_code=403, detail="Only Supreme authority can approve or reject Supreme account requests.")

    action = (review.action or "").strip().upper()
    if action not in ("APPROVE", "REJECT"):
        raise HTTPException(status_code=400, detail="Action must be APPROVE or REJECT.")

    if action == "APPROVE":
        target_user.hashed_password = pwd_req.requested_password_hash
        pwd_req.status = "APPROVED"
    else:
        pwd_req.status = "REJECTED"

    pwd_req.reviewed_by_id = current_user.id
    pwd_req.review_note = (review.review_note or "").strip() or None
    pwd_req.reviewed_at = datetime.utcnow()
    db.commit()
    db.refresh(pwd_req)

    return {
        "success": True,
        "status": pwd_req.status,
        "message": (
            f"Password change approved and applied for '{target_user.username}'."
            if action == "APPROVE"
            else f"Password change request rejected for '{target_user.username}'."
        ),
        "request": _serialize_pwd_request(pwd_req)
    }

@router.post("/switch-role", response_model=Token)
def switch_active_role(
    req: RoleSwitchRequest,
    db: Session = Depends(get_db)
):
    """
    Role Switching Utility for multi-tier institutional testing.
    Security Guards:
    1. Disabled when ENABLE_ROLE_SWITCHER is False.
    2. Enforces validation against predefined RHD roles.
    """
    if not settings.ENABLE_ROLE_SWITCHER:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Role switching utility is disabled in this environment."
        )

    valid_roles = [
        settings.ROLE_SUPREME,
        settings.ROLE_WEBMASTER,
        settings.ROLE_FIELD_SAE,
        settings.ROLE_FIELD_SDE,
        settings.ROLE_FIELD_EE,
        settings.ROLE_FIELD_SE,
        settings.ROLE_FIELD_ACE,
        settings.ROLE_BMW_ACE,
        settings.ROLE_BDC_SE,
        settings.ROLE_BDD_EE,
        settings.ROLE_BDD_SDE
    ]
    # Find corresponding user for this request
    target_user = None
    if req.target_username:
        target_user = db.query(User).filter(User.username == req.target_username, User.is_active == True).first()
    elif req.target_division_id:
        query = db.query(User).filter(
            User.office_division_id == req.target_division_id,
            User.is_active == True
        )
        if req.target_role:
            target_user = query.filter(User.role == req.target_role).first()
        if not target_user:
            # Default to EE first, then SDE, then any active division user
            target_user = (
                query.filter(User.role.in_([settings.ROLE_FIELD_EE, settings.ROLE_BDD_EE])).first()
                or query.filter(User.role.in_([settings.ROLE_FIELD_SDE, settings.ROLE_BDD_SDE])).first()
                or query.first()
            )
    elif req.target_role:
        if req.target_role not in valid_roles:
            raise HTTPException(status_code=400, detail=f"Invalid target role: {req.target_role}")
        target_user = db.query(User).filter(User.role == req.target_role, User.is_active == True).first()

    if not target_user:
        raise HTTPException(
            status_code=404,
            detail=f"No active user found matching criteria (role={req.target_role}, username={req.target_username}, division_id={req.target_division_id})"
        )

    access_token = create_access_token(
        data={"sub": target_user.username, "role": target_user.role, "id": target_user.id}
    )
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "user": {
            "id": target_user.id,
            "username": target_user.username,
            "full_name": target_user.full_name,
            "role": target_user.role,
            "designation": target_user.designation,
            "office_zone_id": target_user.office_zone_id,
            "office_circle_id": target_user.office_circle_id,
            "office_division_id": target_user.office_division_id,
            "office_zone_name": target_user.zone.name if target_user.zone else None,
            "office_circle_name": target_user.circle.name if target_user.circle else None,
            "office_division_name": target_user.division.name if target_user.division else None
        }
    }
