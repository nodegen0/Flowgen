import re
from pydantic import BaseModel, field_validator
from typing import Any, Optional
from datetime import datetime

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")


def _validate_username(v: str) -> str:
    cleaned = v.strip()
    if not _USERNAME_RE.match(cleaned):
        raise ValueError("Username must be 3-32 characters (letters, numbers, _, ., -)")
    return cleaned


def _validate_email(v: str) -> str:
    cleaned = v.strip().lower()
    if not _EMAIL_RE.match(cleaned):
        raise ValueError("Please provide a valid email address")
    return cleaned


def _validate_password(v: str) -> str:
    if len(v.encode("utf-8")) > 72:
        raise ValueError("Password must be 72 characters or fewer")
    if len(v) < 6:
        raise ValueError("Password must be at least 6 characters")
    return v


# ── What the frontend sends to REGISTER ──
class UserRegister(BaseModel):
    username: str
    email: str
    password: str

    @field_validator("username")
    @classmethod
    def check_username(cls, v):
        return _validate_username(v)

    @field_validator("email")
    @classmethod
    def check_email(cls, v):
        return _validate_email(v)

    @field_validator("password")
    @classmethod
    def password_length(cls, v):
        return _validate_password(v)


class UserProfileUpdate(BaseModel):
    username: Optional[str] = None
    email: Optional[str] = None

    @field_validator("username")
    @classmethod
    def check_username(cls, v):
        return _validate_username(v) if v is not None else v

    @field_validator("email")
    @classmethod
    def check_email(cls, v):
        return _validate_email(v) if v is not None else v


class PasswordChangeRequest(BaseModel):
    current_password: str
    new_password: str

    @field_validator("new_password")
    @classmethod
    def check_new_password(cls, v):
        return _validate_password(v)

# ── What the frontend sends to LOGIN ──
class UserLogin(BaseModel):
    username: str
    password: str

# ── What we send BACK after login (the token) ──
class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"

# ── What we send back when returning a user ──
class UserOut(BaseModel):
    id: str
    username: str
    email: str

# ── What we send back for a project ──
class ProjectOut(BaseModel):
    id: str
    name: str
    user_id: str
    created_at: datetime

# ── What we send back for an analysis ──
class AnalysisOut(BaseModel):
    id: str
    project_id: str
    call_graph: Any     # the graph JSON
    dep_graph: Any
    created_at: datetime

# ── What the frontend sends to CREATE an annotation ──
class AnnotationCreate(BaseModel):
    node_id: str        # e.g. "MyClass.my_method"
    note: str = ""
    color: str = "#FFD700"

# ── What we send back for an annotation ──
class AnnotationOut(AnnotationCreate):
    id: str
    analysis_id: str
    created_at: datetime

# ── What the frontend sends to BOOK A DEMO ──
class DemoBookingCreate(BaseModel):
    full_name: str
    email: str
    company: Optional[str] = None
    slot_id: int
    slot_date: str
    slot_time: str
    message: Optional[str] = None

# ── What we send back for a demo booking ──
class DemoBookingOut(BaseModel):
    id: str
    full_name: str
    email: str
    company: Optional[str]
    slot_id: int
    slot_date: str
    slot_time: str
    message: Optional[str]
    created_at: datetime
    status: str = "confirmed"  # confirmed, cancelled, completed

# ── What we send back for available demo slots ──
class DemoSlotOut(BaseModel):
    id: int
    date: str
    time: str
    available: bool
