"""Authentication and user management endpoints for BodhSetu frontend.

Provides:
  POST /api/check-user  - checks whether an account exists for a given contact
  POST /api/register    - registers a new user profile
  POST /api/login       - verifies credentials and issues a session token
  POST /api/logout      - invalidates the active session token
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import time
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import text

from backend.app.api.passwords import (
    MAX_PASSWORD_LENGTH,
    MIN_PASSWORD_LENGTH,
    hash_password,
    needs_rehash,
    verify_password,
)
from backend.app.api.ratelimit import (
    LOGIN_PER_ACCOUNT,
    LOGIN_PER_ADDRESS,
    LOGIN_PER_PAIR,
    LOOKUP_PER_ADDRESS,
    REGISTER_PER_ADDRESS,
    SlidingWindow,
    account_key,
)
from backend.app.db.engine import connection

LOGGER = logging.getLogger(__name__)

auth_router = APIRouter(tags=["auth"])

TABLE_DDL = """
CREATE TABLE IF NOT EXISTS app_users (
    id SERIAL PRIMARY KEY,
    contact VARCHAR(255) UNIQUE NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    full_name VARCHAR(255) NOT NULL,
    state VARCHAR(100),
    district VARCHAR(100),
    residence_area VARCHAR(100),
    age_group VARCHAR(50),
    preferred_language VARCHAR(50),
    highest_education VARCHAR(100),
    education_status VARCHAR(100),
    primary_occupation VARCHAR(100),
    annual_income VARCHAR(100),
    is_active BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);
"""

SESSION_TABLE_DDL = """
CREATE TABLE IF NOT EXISTS app_sessions (
    id SERIAL PRIMARY KEY,
    token VARCHAR(255) UNIQUE NOT NULL,
    contact VARCHAR(255) NOT NULL,
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT (NOW() + INTERVAL '30 days'),
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
);
"""

USER_DOCUMENT_TABLE_DDL = """
CREATE TABLE IF NOT EXISTS user_documents (
    user_contact VARCHAR(255) NOT NULL,
    document_public_id VARCHAR(255) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
    PRIMARY KEY (user_contact, document_public_id)
);
"""

# In-memory fallback if database is unavailable
_MEMORY_USERS: Dict[str, Dict[str, Any]] = {}
#: Only for sessions the database could not store: digest -> (contact, expiry).
_MEMORY_SESSIONS: Dict[str, Tuple[str, float]] = {}
_SESSION_SECONDS = 30 * 24 * 3600


def _ensure_user_table() -> None:
    try:
        with connection() as conn:
            conn.execute(text(TABLE_DDL))
            conn.execute(text(SESSION_TABLE_DDL))
            conn.execute(text(USER_DOCUMENT_TABLE_DDL))
            conn.commit()
    except Exception as exc:
        LOGGER.warning("Could not verify auth tables in PostgreSQL: %s", exc)


def normalize_contact(contact: Optional[str]) -> Optional[str]:
    if contact is None:
        return None
    cleaned = contact.strip().lower()
    if not cleaned:
        return None
    return cleaned


def session_digest(token: str) -> str:
    """What is stored for a session token: its fingerprint, never the token.

    A copy of the sessions table then signs nobody in. A fast hash is right
    here, unlike for passwords: the token is 256 random bits, so there is
    nothing to guess.
    """
    return "s256:" + hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_session_token(contact: str) -> str:
    token = secrets.token_urlsafe(32)
    owner = normalize_contact(contact) or contact
    try:
        with connection() as conn:
            conn.execute(
                text("INSERT INTO app_sessions (token, contact) VALUES (:token, :contact)"),
                {"token": session_digest(token), "contact": owner},
            )
            conn.commit()
    except Exception as exc:  # noqa: BLE001 - keep working without a database
        LOGGER.warning("session kept in memory only: %s", type(exc).__name__)
        _MEMORY_SESSIONS[session_digest(token)] = (owner, time.time() + _SESSION_SECONDS)
    return token


def resolve_session_contact(token: Optional[str]) -> Optional[str]:
    """The account behind a token. The database decides, so that expiry and
    revocation take effect at once rather than at the next restart."""
    token = (token or "").strip()
    if not token:
        return None
    digest = session_digest(token)
    held = _MEMORY_SESSIONS.get(digest)
    if held:
        if held[1] > time.time():
            return held[0]
        _MEMORY_SESSIONS.pop(digest, None)
        return None
    try:
        with connection() as conn:
            row = conn.execute(
                text(
                    "SELECT contact FROM app_sessions WHERE token = :token AND expires_at > NOW() LIMIT 1"
                ),
                {"token": digest},
            ).first()
    except Exception:
        return None
    return normalize_contact(row[0]) if row else None


def invalidate_session_token(token: Optional[str]) -> bool:
    token = (token or "").strip()
    if not token:
        return False
    digest = session_digest(token)
    held = _MEMORY_SESSIONS.pop(digest, None)
    try:
        with connection() as conn:
            conn.execute(text("DELETE FROM app_sessions WHERE token = :token"), {"token": digest})
            conn.commit()
        return True
    except Exception:
        return held is not None


def link_document_owner(contact: str, document_public_id: str, url: Optional[str] = None) -> bool:
    """Record that ``contact`` added this document. Idempotent.

    A second account uploading the very same file (same checksum) becomes a
    second owner of the one stored copy, which is correct: both of them have
    that document, and neither can see anything else of the other's.
    """
    owner = normalize_contact(contact)
    if not owner or not document_public_id:
        return False
    _ensure_user_table()
    try:
        with connection(url) as conn:
            conn.execute(
                text(
                    "INSERT INTO user_documents (user_contact, document_public_id) "
                    "VALUES (:c, :p) ON CONFLICT DO NOTHING"
                ),
                {"c": owner, "p": document_public_id},
            )
            conn.commit()
        return True
    except Exception as exc:  # noqa: BLE001
        LOGGER.warning("could not record document owner: %s", exc)
        return False


def get_user_document_ids(user_contact: str, url: Optional[str] = None) -> List[str]:
    contact = normalize_contact(user_contact)
    if not contact:
        return []
    try:
        with connection(url) as conn:
            rows = conn.execute(
                text(
                    "SELECT document_public_id FROM user_documents WHERE LOWER(user_contact) = :contact"
                ),
                {"contact": contact},
            ).fetchall()
            return [str(row[0]) for row in rows]
    except Exception:
        return []


def document_belongs_to_user(document_id: str, user_contact: str, url: Optional[str] = None) -> bool:
    contact = normalize_contact(user_contact)
    if not contact or not document_id:
        return False
    document_public_id = document_id.strip()
    try:
        with connection(url) as conn:
            row = conn.execute(
                text(
                    "SELECT 1 FROM user_documents WHERE LOWER(user_contact) = :contact "
                    "AND document_public_id = :doc_id LIMIT 1"
                ),
                {"contact": contact, "doc_id": document_public_id},
            ).first()
            return row is not None
    except Exception:
        return False


def auth_token_from_request(request: Request) -> Optional[str]:
    auth_header = request.headers.get("authorization") or request.headers.get("Authorization")
    if auth_header:
        scheme, _, value = auth_header.partition(" ")
        if scheme.lower() == "bearer" and value.strip():
            return value.strip()
    for key in ("x-auth-token", "x-token"):
        value = request.headers.get(key)
        if value and value.strip():
            return value.strip()
    cookie_value = request.cookies.get("bodhsetu_token") or request.cookies.get("auth_token")
    if cookie_value and cookie_value.strip():
        return cookie_value.strip()
    return None


def get_current_user(request: Request) -> Optional["UserProfile"]:
    token = auth_token_from_request(request)
    contact = resolve_session_contact(token)
    if not contact:
        return None
    try:
        with connection() as conn:
            row = conn.execute(
                text(
                    "SELECT full_name, contact, state, district, residence_area, "
                    "preferred_language, primary_occupation, annual_income "
                    "FROM app_users WHERE LOWER(contact) = LOWER(:contact) LIMIT 1"
                ),
                {"contact": contact},
            ).first()
            if row is None:
                return None
            return UserProfile(
                full_name=row[0],
                contact=row[1],
                state=row[2],
                district=row[3],
                residence_area=row[4],
                preferred_language=row[5],
            )
    except Exception:
        return None


def get_ask_profile(request: Request) -> Dict[str, str]:
    """The signed-in user's coarse profile, for personalising Ask.

    Read from the database by session token on every call, so there is no
    second copy to go stale and the browser never has to send (or be trusted
    to send) its own profile. Only the fields in ``rag_module.personalization``
    are selected -- never the name, contact or password hash. Anonymous
    callers, an unknown token or an unreachable database all give ``{}``, and
    Ask then behaves exactly as it did before personalisation existed.
    """
    contact = resolve_session_contact(auth_token_from_request(request))
    if not contact:
        return {}
    try:
        with connection() as conn:
            row = conn.execute(
                text(
                    "SELECT state, district, residence_area, age_group, "
                    "primary_occupation, highest_education, education_status, "
                    "annual_income FROM app_users "
                    "WHERE LOWER(contact) = LOWER(:contact) LIMIT 1"
                ),
                {"contact": contact},
            ).first()
    except Exception:
        return {}
    if row is None:
        return {}
    keys = (
        "state", "district", "residence_area", "age_group",
        "primary_occupation", "highest_education", "education_status",
        "annual_income",
    )
    return {k: v for k, v in zip(keys, row) if v}


def profile_for_contact(contact: str, url: Optional[str] = None) -> Dict[str, str]:
    """The coarse profile of one account, for relevance matching. Never the name."""
    try:
        with connection(url) as conn:
            row = conn.execute(
                text(
                    "SELECT state, age_group, primary_occupation, district, residence_area FROM app_users "
                    "WHERE LOWER(contact) = LOWER(:contact) LIMIT 1"
                ),
                {"contact": contact},
            ).first()
    except Exception:
        return {}
    if row is None:
        return {}
    return {k: v for k, v in zip(("state", "age_group", "primary_occupation", "district", "residence_area"), row) if v}


def get_first_name(request: Request) -> Optional[str]:
    """The signed-in user's first name, for a greeting. Never sent to a model."""
    user = get_current_user(request)
    if user is None or not (user.full_name or "").strip():
        return None
    return user.full_name.strip().split()[0][:40]


def require_current_user(request: Request) -> "UserProfile":
    user = get_current_user(request)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )
    return user


def _normalize_contact(contact: str) -> List[str]:
    cleaned = contact.strip().lower()
    variants = [cleaned]
    digits = "".join(ch for ch in cleaned if ch.isdigit())
    if len(digits) >= 10:
        core = digits[-10:]
        variants.extend([core, f"+91{core}", f"91{core}", f"0{core}"])
    return list(dict.fromkeys(variants))


def _upgrade_stored_hash(conn: Any, contact: str, password: str, stored: str) -> None:
    """After a successful sign-in, store the password in the current format.

    A failure here must never fail the sign-in: the old hash keeps working.
    """
    if not needs_rehash(stored):
        return
    try:
        conn.execute(
            text(
                "UPDATE app_users SET password_hash = :new "
                "WHERE contact = :contact AND password_hash = :old"
            ),
            {"new": hash_password(password), "contact": contact, "old": stored},
        )
        conn.commit()
    except Exception as exc:  # noqa: BLE001
        LOGGER.warning("could not upgrade a stored password hash: %s", type(exc).__name__)


# --------------------------------------------------------------------------- #
# Schemas
# --------------------------------------------------------------------------- #

class CheckUserRequest(BaseModel):
    contact: str


class CheckUserResponse(BaseModel):
    exists: bool
    contact: str


class RegisterRequest(BaseModel):
    contact: str
    password: str = Field(..., min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)
    full_name: str
    state: Optional[str] = None
    district: Optional[str] = None
    residence_area: Optional[str] = None
    age_group: Optional[str] = None
    preferred_language: Optional[str] = None
    highest_education: Optional[str] = None
    education_status: Optional[str] = None
    primary_occupation: Optional[str] = None
    annual_income: Optional[str] = None
    is_active: bool = True


class RegisterResponse(BaseModel):
    success: bool
    token: str
    message: str = "User registered successfully"


class LoginRequest(BaseModel):
    contact: str
    password: str = Field(..., max_length=MAX_PASSWORD_LENGTH)


class UserProfile(BaseModel):
    full_name: str
    contact: str
    state: Optional[str] = None
    district: Optional[str] = None
    residence_area: Optional[str] = None
    preferred_language: Optional[str] = None


class LoginResponse(BaseModel):
    success: bool
    token: Optional[str] = None
    user: Optional[UserProfile] = None
    error: Optional[str] = None


# --------------------------------------------------------------------------- #
# Attempt limits
# --------------------------------------------------------------------------- #

def _limiter(request: Request) -> SlidingWindow:
    """One per application, so separate apps (as in tests) do not share counts."""
    limiter = getattr(request.app.state, "auth_limiter", None)
    if limiter is None:
        limiter = request.app.state.auth_limiter = SlidingWindow()
    return limiter


def _address(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _too_many(wait_seconds: int) -> JSONResponse:
    minutes = max(1, round(wait_seconds / 60))
    return JSONResponse(
        {"success": False,
         "error": f"Too many attempts. Try again in about {minutes} "
                  f"minute{'s' if minutes != 1 else ''}."},
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        headers={"Retry-After": str(wait_seconds)},
    )


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #

@auth_router.post(
    "/check-user",
    response_model=CheckUserResponse,
    summary="Check if a user exists by email or mobile number",
    include_in_schema=False,
)
def check_user(req: CheckUserRequest, request: Request) -> CheckUserResponse:
    # This answers "is there an account?", so it must not be cheap to ask in bulk.
    wait = _limiter(request).attempt([(LOOKUP_PER_ADDRESS, _address(request))])
    if wait:
        return _too_many(wait)
    variants = _normalize_contact(req.contact)
    _ensure_user_table()

    # Try PostgreSQL first
    try:
        with connection() as conn:
            stmt = text(
                "SELECT contact FROM app_users WHERE LOWER(contact) = ANY(:variants) LIMIT 1"
            )
            row = conn.execute(stmt, {"variants": variants}).first()
            if row:
                return CheckUserResponse(exists=True, contact=row[0])
    except Exception as exc:
        LOGGER.warning("Database check failed, using fallback: %s", exc)

    # Check memory fallback
    for v in variants:
        if v in _MEMORY_USERS:
            return CheckUserResponse(exists=True, contact=_MEMORY_USERS[v]["contact"])

    return CheckUserResponse(exists=False, contact=req.contact.strip())


@auth_router.post(
    "/register",
    response_model=RegisterResponse,
    summary="Register a new user account",
    include_in_schema=False,
)
def register(req: RegisterRequest, request: Request) -> RegisterResponse:
    wait = _limiter(request).attempt([(REGISTER_PER_ADDRESS, _address(request))])
    if wait:
        return _too_many(wait)
    contact_norm = req.contact.strip().lower()
    variants = _normalize_contact(contact_norm)
    pwd_hash = hash_password(req.password)
    _ensure_user_table()

    # Check existing in PostgreSQL
    try:
        with connection() as conn:
            stmt = text(
                "SELECT id FROM app_users WHERE LOWER(contact) = ANY(:variants) LIMIT 1"
            )
            existing = conn.execute(stmt, {"variants": variants}).first()
            if existing:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="An account with this email or mobile number already exists.",
                )

            insert_stmt = text(
                """
                INSERT INTO app_users (
                    contact, password_hash, full_name, state, district,
                    residence_area, age_group, preferred_language,
                    highest_education, education_status, primary_occupation,
                    annual_income, is_active
                ) VALUES (
                    :contact, :pwd_hash, :name, :state, :district,
                    :residence, :age_group, :lang,
                    :education, :edu_status, :occupation,
                    :income, :is_active
                )
                """
            )
            conn.execute(
                insert_stmt,
                {
                    "contact": contact_norm,
                    "pwd_hash": pwd_hash,
                    "name": req.full_name.strip(),
                    "state": req.state,
                    "district": req.district,
                    "residence": req.residence_area,
                    "age_group": req.age_group,
                    "lang": req.preferred_language,
                    "education": req.highest_education,
                    "edu_status": req.education_status,
                    "occupation": req.primary_occupation,
                    "income": req.annual_income,
                    "is_active": req.is_active,
                },
            )
            conn.commit()

            token = create_session_token(contact_norm)
            return RegisterResponse(success=True, token=token)
    except HTTPException:
        raise
    except Exception as exc:
        LOGGER.warning("Database registration failed, saving to fallback: %s", exc)

    # In-memory fallback
    for v in variants:
        if v in _MEMORY_USERS:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An account with this email or mobile number already exists.",
            )

    token = create_session_token(contact_norm)
    user_record = {
        "contact": contact_norm,
        "password_hash": pwd_hash,
        "full_name": req.full_name.strip(),
        "state": req.state,
        "district": req.district,
        "residence_area": req.residence_area,
        "preferred_language": req.preferred_language,
    }
    _MEMORY_USERS[contact_norm] = user_record
    return RegisterResponse(success=True, token=token)


@auth_router.post(
    "/login",
    response_model=LoginResponse,
    summary="Sign in with email/mobile and password",
    include_in_schema=False,
)
def login(req: LoginRequest, request: Request) -> LoginResponse:
    # Counted before the password is looked at, whether or not the account
    # exists, so the limit tells a guesser nothing.
    limiter, address = _limiter(request), _address(request)
    account = account_key(req.contact)
    pair = f"{account}|{address}"
    wait = limiter.attempt(
        [(LOGIN_PER_PAIR, pair), (LOGIN_PER_ACCOUNT, account), (LOGIN_PER_ADDRESS, address)]
    )
    if wait:
        return _too_many(wait)

    def signed_in() -> None:
        limiter.clear(LOGIN_PER_PAIR, pair)
        limiter.clear(LOGIN_PER_ACCOUNT, account)
        limiter.forgive(LOGIN_PER_ADDRESS, address)

    contact_norm = req.contact.strip().lower()
    variants = _normalize_contact(contact_norm)
    _ensure_user_table()

    # Try PostgreSQL
    try:
        with connection() as conn:
            stmt = text(
                """
                SELECT contact, password_hash, full_name, state, district,
                       residence_area, preferred_language
                FROM app_users
                WHERE LOWER(contact) = ANY(:variants) AND is_active = TRUE
                LIMIT 1
                """
            )
            row = conn.execute(stmt, {"variants": variants}).first()
            if row:
                stored_hash = row[1]
                if verify_password(req.password, stored_hash):
                    _upgrade_stored_hash(conn, row[0], req.password, stored_hash)
                    signed_in()
                    token = create_session_token(row[0])
                    return LoginResponse(
                        success=True,
                        token=token,
                        user=UserProfile(
                            contact=row[0],
                            full_name=row[2],
                            state=row[3],
                            district=row[4],
                            residence_area=row[5],
                            preferred_language=row[6],
                        ),
                    )
                return LoginResponse(
                    success=False,
                    error="Incorrect password. Please try again.",
                )
    except Exception as exc:
        LOGGER.warning("Database login lookup failed: %s", exc)

    # Check memory fallback
    for v in variants:
        if v in _MEMORY_USERS:
            u = _MEMORY_USERS[v]
            if verify_password(req.password, u["password_hash"]):
                signed_in()
                token = create_session_token(u["contact"])
                return LoginResponse(
                    success=True,
                    token=token,
                    user=UserProfile(
                        contact=u["contact"],
                        full_name=u["full_name"],
                        state=u.get("state"),
                        district=u.get("district"),
                        residence_area=u.get("residence_area"),
                        preferred_language=u.get("preferred_language"),
                    ),
                )
            return LoginResponse(
                success=False,
                error="Incorrect password. Please try again.",
            )

    return LoginResponse(
        success=False,
        error="No account found for this contact. Please sign up first.",
    )


@auth_router.post(
    "/logout",
    response_model=dict,
    summary="Invalidate the active auth token and log the user out",
    include_in_schema=False,
)
def logout(request: Request) -> dict:
    token = auth_token_from_request(request)
    if token:
        invalidate_session_token(token)
    response = JSONResponse({"success": True, "message": "Logged out successfully."})
    response.delete_cookie("bodhsetu_token", path="/")
    response.delete_cookie("auth_token", path="/")
    return response


@auth_router.get(
    "/me",
    response_model=UserProfile,
    summary="Return the authenticated user's profile",
    include_in_schema=False,
)
def me(request: Request) -> UserProfile:
    user = get_current_user(request)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )
    return user
