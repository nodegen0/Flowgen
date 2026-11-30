from fastapi import APIRouter, HTTPException, Depends
from app.models import (
    UserRegister,
    UserLogin,
    TokenOut,
    UserOut,
    UserProfileUpdate,
    PasswordChangeRequest,
)
from app.auth import hash_password, verify_password, create_access_token, get_current_user
from app import crud

router = APIRouter(prefix="/auth", tags=["Auth"])


@router.post("/register", response_model=UserOut)
async def register(body: UserRegister):
    if await crud.get_user_by_username(body.username):
        raise HTTPException(status_code=400, detail="Username already taken")

    if await crud.get_user_by_email(body.email):
        raise HTTPException(status_code=400, detail="Email already registered")

    user = await crud.create_user(
        username=body.username,
        email=body.email,
        hashed_password=hash_password(body.password),
    )
    return user


@router.post("/login", response_model=TokenOut)
async def login(body: UserLogin):
    user = await crud.get_user_by_username_or_email(body.username)

    # Wrong username/email OR wrong password → same error (don't leak which one)
    if not user or not verify_password(body.password, user["password"]):
        raise HTTPException(status_code=401, detail="Incorrect username/email or password")

    # sub = "subject" — standard JWT field, we store user ID here
    token = create_access_token({"sub": str(user["_id"])})
    return {"access_token": token}


@router.get("/me", response_model=UserOut)
async def get_me(current_user: dict = Depends(get_current_user)):
    """Return the profile of the currently authenticated user."""
    return {
        "id": str(current_user["_id"]),
        "username": current_user["username"],
        "email": current_user["email"],
    }


@router.put("/profile", response_model=UserOut)
async def update_profile(
    body: UserProfileUpdate,
    current_user: dict = Depends(get_current_user),
):
    """Update the authenticated user's username or email."""
    user_id = str(current_user["_id"])
    updates = {}

    if body.username is not None and body.username != current_user["username"]:
        existing = await crud.get_user_by_username(body.username)
        if existing and str(existing["_id"]) != user_id:
            raise HTTPException(status_code=400, detail="Username already taken")
        updates["username"] = body.username

    if body.email is not None and body.email != current_user["email"]:
        existing = await crud.get_user_by_email(body.email)
        if existing and str(existing["_id"]) != user_id:
            raise HTTPException(status_code=400, detail="Email already registered")
        updates["email"] = body.email

    if not updates:
        return {
            "id": user_id,
            "username": current_user["username"],
            "email": current_user["email"],
        }

    updated = await crud.update_user_profile(user_id, updates)
    if not updated:
        raise HTTPException(status_code=404, detail="User not found")
    return updated


@router.put("/password")
async def change_password(
    body: PasswordChangeRequest,
    current_user: dict = Depends(get_current_user),
):
    """Change the authenticated user's password after verifying current password."""
    if not verify_password(body.current_password, current_user["password"]):
        raise HTTPException(status_code=400, detail="Current password is incorrect")

    updated = await crud.update_user_password(
        str(current_user["_id"]),
        hash_password(body.new_password),
    )
    if not updated:
        raise HTTPException(status_code=404, detail="User not found")
    return {"success": True, "message": "Password updated successfully"}


@router.delete("/account")
async def delete_account(current_user: dict = Depends(get_current_user)):
    """Permanently delete the authenticated user's account and all their projects/data."""
    deleted = await crud.delete_user_account(str(current_user["_id"]))
    if not deleted:
        raise HTTPException(status_code=404, detail="User not found")
    return {"deleted": True, "success": True}
