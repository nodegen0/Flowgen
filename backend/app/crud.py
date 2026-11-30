import os
import re
import shutil
from datetime import datetime
from bson import ObjectId
from bson.errors import InvalidId
from app.database import users_col, projects_col, analyses_col, annotations_col, bookings_col


def _to_object_id(val: str) -> ObjectId | None:
    try:
        return ObjectId(val)
    except (InvalidId, TypeError):
        return None


def to_doc(d):
    """
    MongoDB stores IDs as ObjectId(_id).
    The frontend needs plain strings.
    This converts _id → id for every document.
    """
    if d and "_id" in d:
        d["id"] = str(d.pop("_id"))
    return d


# ── USERS ──────────────────────────────────────────────────

async def create_user(username: str, email: str, hashed_password: str):
    user = {
        "username": username,
        "email": email,
        "password": hashed_password,
        "created_at": datetime.utcnow(),
    }
    result = await users_col.insert_one(user)
    user["id"] = str(result.inserted_id)
    return user


async def get_user_by_username(username: str):
    """Find a user by username (case-insensitive)."""
    cleaned = (username or "").strip()
    if not cleaned:
        return None
    user = await users_col.find_one({"username": cleaned})
    if user:
        return user
    return await users_col.find_one({"username": {"$regex": f"^{re.escape(cleaned)}$", "$options": "i"}})


async def get_user_by_email(email: str):
    """Find a user by email (case-insensitive)."""
    cleaned = (email or "").strip().lower()
    if not cleaned:
        return None
    user = await users_col.find_one({"email": cleaned})
    if user:
        return user
    return await users_col.find_one({"email": {"$regex": f"^{re.escape(cleaned)}$", "$options": "i"}})


async def get_user_by_username_or_email(identifier: str):
    """Find a user by username or email for login."""
    cleaned = (identifier or "").strip()
    if not cleaned:
        return None
    if "@" in cleaned:
        user = await get_user_by_email(cleaned)
        if user:
            return user
    return await get_user_by_username(cleaned)


async def update_user_profile(user_id: str, updates: dict):
    """Update user profile fields and sync username on owned projects."""
    oid = _to_object_id(user_id)
    if not oid:
        return None
    clean_updates = {k: v for k, v in updates.items() if v is not None}
    if not clean_updates:
        return to_doc(await users_col.find_one({"_id": oid}))
    result = await users_col.find_one_and_update(
        {"_id": oid},
        {"$set": clean_updates},
        return_document=True,
    )
    if result and "username" in clean_updates:
        await projects_col.update_many(
            {"user_id": user_id},
            {"$set": {"username": clean_updates["username"]}},
        )
    return to_doc(result)


async def update_user_password(user_id: str, hashed_password: str) -> bool:
    """Update user's password hash."""
    oid = _to_object_id(user_id)
    if not oid:
        return False
    res = await users_col.update_one(
        {"_id": oid},
        {"$set": {"password": hashed_password}},
    )
    return res.matched_count > 0


async def delete_user_account(user_id: str) -> bool:
    """Delete a user account along with all their projects, analyses, annotations, and disk files."""
    oid = _to_object_id(user_id)
    if not oid:
        return False
    project_ids = [str(p["_id"]) async for p in projects_col.find({"user_id": user_id}, {"_id": 1})]
    for pid in project_ids:
        await delete_project(pid)
    res = await users_col.delete_one({"_id": oid})
    return res.deleted_count > 0


# ── PROJECTS ───────────────────────────────────────────────

async def create_project(user_id: str, name: str, zip_path: str, project_path: str | None = None):
    project = {
        "user_id":      user_id,
        "name":         name,
        "zip_path":     zip_path,
        "project_path": project_path,
        "created_at":   datetime.utcnow(),
    }
    result = await projects_col.insert_one(project)
    return to_doc({**project, "_id": result.inserted_id})


async def get_user_projects(user_id: str):
    """Get all projects belonging to a specific user."""
    cursor = projects_col.find({"user_id": user_id}).sort("created_at", -1)
    return [to_doc(p) async for p in cursor]


async def get_project(project_id: str):
    oid = _to_object_id(project_id)
    if not oid:
        return None
    result = await projects_col.find_one({"_id": oid})
    return to_doc(result)


async def delete_project(project_id: str):
    oid = _to_object_id(project_id)
    if not oid:
        return None
    result = await projects_col.find_one_and_delete({"_id": oid})
    if result:
        zip_path = result.get("zip_path")
        if zip_path and os.path.isfile(zip_path):
            try:
                os.remove(zip_path)
            except OSError:
                pass
        proj_path = result.get("project_path")
        if proj_path and os.path.isdir(proj_path):
            shutil.rmtree(proj_path, ignore_errors=True)
        # Clean up analyses and their annotations
        analysis_ids = [
            str(a["_id"])
            async for a in analyses_col.find({"project_id": project_id}, {"_id": 1})
        ]
        if analysis_ids:
            await annotations_col.delete_many({"analysis_id": {"$in": analysis_ids}})
    await analyses_col.delete_many({"project_id": project_id})
    return to_doc(result)


# ── ANALYSES ───────────────────────────────────────────────

async def create_analysis(project_id: str, symbol_table: dict,
                           call_graph: dict, dep_graph: dict, cfgs: dict = None):
    analysis = {
        "project_id":   project_id,
        "symbol_table": symbol_table,
        "call_graph":   call_graph,
        "dep_graph":    dep_graph,
        "cfgs":         cfgs or {},
        "created_at":   datetime.utcnow(),
    }
    result = await analyses_col.insert_one(analysis)
    return to_doc({**analysis, "_id": result.inserted_id})


async def get_analysis(analysis_id: str):
    oid = _to_object_id(analysis_id)
    if not oid:
        return None
    return to_doc(await analyses_col.find_one({"_id": oid}))


async def get_analyses_for_project(project_id: str):
    cursor = analyses_col.find({"project_id": project_id}).sort("created_at", -1)
    return [to_doc(a) async for a in cursor]


# ── ANNOTATIONS ────────────────────────────────────────────

async def create_annotation(analysis_id: str, node_id: str,
                              note: str, color: str):
    ann = {
        "analysis_id": analysis_id,
        "node_id":     node_id,
        "note":        note,
        "color":       color,
        "created_at":  datetime.utcnow(),
    }
    result = await annotations_col.insert_one(ann)
    return to_doc({**ann, "_id": result.inserted_id})


async def get_annotations(analysis_id: str):
    cursor = annotations_col.find({"analysis_id": analysis_id})
    return [to_doc(a) async for a in cursor]


async def delete_annotation(annotation_id: str):
    oid = _to_object_id(annotation_id)
    if not oid:
        return None
    result = await annotations_col.find_one_and_delete({"_id": oid})
    return to_doc(result)


# ── BOOKINGS ───────────────────────────────────────────────

async def create_booking(full_name: str, email: str, company: str, slot_id: int, slot_date: str, slot_time: str, message: str):
    booking = {
        "full_name": full_name,
        "email": email,
        "company": company,
        "slot_id": slot_id,
        "slot_date": slot_date,
        "slot_time": slot_time,
        "message": message,
        "status": "confirmed",
        "created_at": datetime.utcnow(),
    }
    result = await bookings_col.insert_one(booking)
    return to_doc({**booking, "_id": result.inserted_id})


async def get_all_bookings():
    """Get all bookings for admin purposes."""
    bookings = []
    async for booking in bookings_col.find():
        bookings.append(to_doc(booking))
    return bookings


async def get_booked_slots():
    """Get all booked slot IDs to determine availability."""
    booked_slots = []
    async for booking in bookings_col.find({"status": "confirmed"}):
        booked_slots.append(booking["slot_id"])
    return booked_slots


async def get_user_bookings(email: str):
    """Get all bookings for a specific user email."""
    bookings = []
    async for booking in bookings_col.find({"email": email}):
        bookings.append(to_doc(booking))
    return bookings


async def cancel_booking(booking_id: str):
    """Cancel a booking by setting status to cancelled."""
    oid = _to_object_id(booking_id)
    if not oid:
        return None
    result = await bookings_col.find_one_and_update(
        {"_id": oid},
        {"$set": {"status": "cancelled"}},
        return_document=True
    )
    return to_doc(result)
