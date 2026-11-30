"""
FlowGen backend server.

Wraps the code-analysis engine in main.py (tree-sitter parsing, symbol
table, call graph, per-function CFGs) with a FastAPI HTTP API and integrates
with MongoDB for persisting projects, analyses, annotations, users, and chat history.

Run with:
    cd backend
    uvicorn server:app --reload --port 8000
    # Or:
    uvicorn API.server:app --reload --port 8000
"""

import os
import re
import shutil
import subprocess
import uuid
import sys
import zipfile
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, UploadFile, File, HTTPException, Request, Depends
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from bson import ObjectId
from bson.errors import InvalidId
from jose import jwt, JWTError

# Ensure backend root is on sys.path
BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from main import (
    UPLOAD_DIR,
    extract_project,
    analyze_project,
    build_call_graph,
    build_dependency_graph,
    build_all_cfgs,
    graph_to_json,
)

from app.database import (
    client as mongo_client,
    db as mongo_db,
    ping_database,
    projects_col,
    analyses_col,
    annotations_col,
    users_col,
)
from app import auth
from app.routes import auth as auth_router_mod, projects as projects_router_mod, chat, bookings
from app.routes.projects import build_static_explanation

app = FastAPI(title="FlowGen Analysis API")

# Allow the frontend (served from localhost:5173, file://, or any dev server) to call this API.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Register all modular app routers connected to MongoDB
app.include_router(auth_router_mod.router)
app.include_router(projects_router_mod.router)
app.include_router(chat.router)
app.include_router(bookings.router)


@app.get("/")
def root():
    return {
        "service": "FlowGen Analysis API",
        "status": "online",
        "health": "/api/health",
        "docs": "/docs",
    }


async def get_optional_user(request: Request) -> dict | None:
    """Helper to extract the current user if an Authorization Bearer token is provided."""
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        return None
    token = auth_header.split(" ", 1)[1].strip()
    if not token or token == "null" or token == "undefined":
        return None
    try:
        payload = jwt.decode(token, auth.SECRET_KEY, algorithms=[auth.ALGORITHM])
        user_id = payload.get("sub")
        if not user_id:
            return None
        return await users_col.find_one({"_id": ObjectId(user_id)})
    except Exception:
        return None


# ── Storage Quota Management (200MB per user / upload) ───────────
MAX_USER_STORAGE_BYTES = 200 * 1024 * 1024  # 200 MB = 209,715,200 bytes


def get_dir_size(path: str) -> int:
    """Calculate the total size in bytes of a directory tree or file."""
    if not os.path.exists(path):
        return 0
    if os.path.isfile(path):
        try:
            return os.path.getsize(path)
        except OSError:
            return 0
    total = 0
    try:
        for root, _, files in os.walk(path):
            for f in files:
                fp = os.path.join(root, f)
                try:
                    if not os.path.islink(fp):
                        total += os.path.getsize(fp)
                except OSError:
                    continue
    except OSError:
        pass
    return total


async def calculate_user_storage(user_id: str | None) -> int:
    """Calculate the total bytes consumed by all projects belonging to a user on disk."""
    if not user_id:
        return 0
    total = 0
    counted_paths: set[str] = set()
    try:
        cursor = projects_col.find({"user_id": user_id})
        async for project in cursor:
            # Check zip file
            zip_path = project.get("zip_path")
            if zip_path and os.path.isfile(zip_path):
                abs_zip = os.path.abspath(zip_path)
                if abs_zip not in counted_paths:
                    counted_paths.add(abs_zip)
                    try:
                        total += os.path.getsize(abs_zip)
                    except OSError:
                        pass
            # Check extracted / cloned project folder
            folder_path = project.get("project_path")
            if not folder_path and project.get("name"):
                folder_path = os.path.join(UPLOAD_DIR, project.get("name"))
            if folder_path and os.path.isdir(folder_path):
                abs_folder = os.path.abspath(folder_path)
                if abs_folder not in counted_paths:
                    counted_paths.add(abs_folder)
                    total += get_dir_size(abs_folder)
    except Exception as e:
        print(f"Error calculating user storage: {e}")
    return total


class GitRequest(BaseModel):
    url: str


class ExplainRequest(BaseModel):
    node_id: str = ""
    snippet: str = ""
    type: str = "function"


def run_full_analysis(project_path: str) -> dict:
    """Run the whole main.py pipeline over an extracted/cloned project."""
    symbol_table = analyze_project(project_path)
    call_graph_json = graph_to_json(build_call_graph(symbol_table))
    dep_graph_json  = graph_to_json(build_dependency_graph(symbol_table, project_path))
    cfgs = build_all_cfgs(symbol_table, project_path)
    return {
        "symbol_table": symbol_table,
        "call_graph":   call_graph_json,
        "dep_graph":    dep_graph_json,
        "cfgs":         cfgs,
        "project_path": project_path,   # used by /api/file-content
    }


@app.get("/api/health")
async def health():
    """Health check endpoint that also verifies MongoDB connectivity."""
    db_connected, db_error = await ping_database()
    return {
        "status": "ok",
        "mongodb": {
            "connected": db_connected,
            "database": mongo_db.name if db_connected else None,
            "error": db_error if not db_connected else None,
        }
    }


@app.get("/api/projects")
async def list_recent_projects(request: Request, search: str = None):
    """
    Retrieve project history stored in MongoDB.
    Only authenticated users see their own projects. Guests receive an empty list.
    """
    user = await get_optional_user(request)
    if not user:
        return {"projects": []}

    query: dict = {"user_id": str(user["_id"])}

    if search:
        query["name"] = {"$regex": re.escape(search.strip()), "$options": "i"}

    try:
        cursor = projects_col.find(query).sort("created_at", -1).limit(50)
        items = []
        async for doc in cursor:
            # Check if this project has analysis
            analysis = await analyses_col.find_one({"project_id": str(doc["_id"])})
            symbol_count = len(analysis.get("symbol_table", {})) if analysis else 0
            call_nodes = len(analysis.get("call_graph", {}).get("nodes", [])) if analysis else 0

            items.append({
                "id": str(doc["_id"]),
                "name": doc.get("name", "Unnamed"),
                "source": doc.get("source", "zip"),
                "user_id": doc.get("user_id"),
                "username": doc.get("username"),
                "created_at": doc.get("created_at").isoformat() if doc.get("created_at") else None,
                "stats": {
                    "symbols": symbol_count,
                    "call_nodes": call_nodes,
                }
            })
        return {"projects": items}
    except Exception as e:
        return {"projects": [], "error": str(e)}


@app.get("/api/projects/{project_id}/analysis")
async def get_project_analysis(project_id: str, request: Request):
    """Retrieve full analysis results for a project to view it without re-analyzing."""
    user = await get_optional_user(request)
    try:
        try:
            proj_oid = ObjectId(project_id)
        except (InvalidId, TypeError):
            raise HTTPException(status_code=404, detail="Invalid project ID")

        project = await projects_col.find_one({"_id": proj_oid})
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")

        if not user or project.get("user_id") != str(user["_id"]):
            raise HTTPException(status_code=403, detail="Not authorized to access this project")

        analysis = await analyses_col.find_one({"project_id": project_id})
        if not analysis:
            analysis = await analyses_col.find_one({"project_id": proj_oid})

        if not analysis:
            raise HTTPException(status_code=404, detail="Analysis not found for this project")

        return {
            "project_name": project.get("name", "Project"),
            "project_id": str(project["_id"]),
            "analysis_id": str(analysis["_id"]),
            "source": project.get("source", "zip"),
            "symbol_table": analysis.get("symbol_table", {}),
            "call_graph": analysis.get("call_graph", {}),
            "dep_graph": analysis.get("dep_graph", {}),
            "cfgs": analysis.get("cfgs", {}),
            "project_path": project.get("project_path") or project.get("zip_path", ""),
            "created_at": project.get("created_at").isoformat() if project.get("created_at") else None,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.delete("/api/projects/{project_id}")
async def delete_project_endpoint(project_id: str, request: Request):
    """Delete a project, its associated analyses, and clean up disk storage to free quota."""
    user = await get_optional_user(request)
    try:
        try:
            proj_oid = ObjectId(project_id)
        except (InvalidId, TypeError):
            raise HTTPException(status_code=404, detail="Invalid project ID")

        project = await projects_col.find_one({"_id": proj_oid})
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")

        if project.get("user_id") and (not user or project.get("user_id") != str(user["_id"])):
            raise HTTPException(status_code=403, detail="Not authorized to delete this project")

        # Clean up files on disk to free up user's 200MB quota
        zip_path = project.get("zip_path")
        if zip_path and os.path.isfile(zip_path):
            try:
                os.remove(zip_path)
            except OSError:
                pass

        proj_path = project.get("project_path")
        if proj_path and os.path.isdir(proj_path):
            shutil.rmtree(proj_path, ignore_errors=True)
        else:
            pname = project.get("name")
            if pname:
                folder_path = os.path.join(UPLOAD_DIR, pname)
                if os.path.isdir(folder_path):
                    shutil.rmtree(folder_path, ignore_errors=True)

        analysis_ids = [
            str(a["_id"])
            async for a in analyses_col.find({"project_id": project_id}, {"_id": 1})
        ]
        if analysis_ids:
            await annotations_col.delete_many({"analysis_id": {"$in": analysis_ids}})

        await projects_col.delete_one({"_id": proj_oid})
        await analyses_col.delete_many({"project_id": project_id})
        return {"deleted": project_id, "success": True}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/user/storage")
async def get_user_storage(request: Request):
    """Return storage statistics for the user (maximum 200MB quota)."""
    user = await get_optional_user(request)
    user_id = str(user["_id"]) if user else None
    used_bytes = await calculate_user_storage(user_id) if user_id else 0
    return {
        "max_bytes": MAX_USER_STORAGE_BYTES,
        "max_mb": 200,
        "used_bytes": used_bytes,
        "used_mb": round(used_bytes / (1024 * 1024), 2),
        "remaining_bytes": max(0, MAX_USER_STORAGE_BYTES - used_bytes),
        "remaining_mb": round(max(0, MAX_USER_STORAGE_BYTES - used_bytes) / (1024 * 1024), 2),
    }


@app.post("/api/upload-zip")
async def upload_zip(request: Request, file: UploadFile = File(...)):
    if not file.filename or not file.filename.lower().endswith(".zip"):
        raise HTTPException(status_code=400, detail="Please upload a .zip file")

    user = await get_optional_user(request)
    user_id = str(user["_id"]) if user else None

    # Check user current storage usage against 200MB limit
    current_storage = await calculate_user_storage(user_id) if user_id else 0
    if current_storage >= MAX_USER_STORAGE_BYTES:
        used_mb = current_storage / (1024 * 1024)
        raise HTTPException(
            status_code=413,
            detail=f"Storage quota reached: You have used {used_mb:.1f} MB of your 200 MB limit. Please delete existing projects to free up space."
        )

    scope_dir = os.path.join(
        UPLOAD_DIR,
        f"user_{user_id}" if user_id else f"guest_{uuid.uuid4().hex[:8]}",
    )
    os.makedirs(scope_dir, exist_ok=True)
    safe_filename = os.path.basename(file.filename)
    filepath = os.path.join(scope_dir, safe_filename)

    # Stream file to disk while enforcing max 200MB upload limit and user quota
    bytes_written = 0
    try:
        with open(filepath, "wb") as buffer:
            while chunk := await file.read(1024 * 1024):  # 1MB chunk
                bytes_written += len(chunk)
                if bytes_written > MAX_USER_STORAGE_BYTES:
                    buffer.close()
                    if os.path.exists(filepath):
                        os.remove(filepath)
                    raise HTTPException(
                        status_code=413,
                        detail="File exceeds the maximum upload limit of 200 MB."
                    )
                if user_id and (current_storage + bytes_written > MAX_USER_STORAGE_BYTES):
                    buffer.close()
                    if os.path.exists(filepath):
                        os.remove(filepath)
                    used_mb = current_storage / (1024 * 1024)
                    raise HTTPException(
                        status_code=413,
                        detail=f"Storage quota exceeded: Uploading this file exceeds your 200 MB limit (currently using {used_mb:.1f} MB). Please delete older projects to free up space."
                    )
                buffer.write(chunk)
    except HTTPException:
        raise
    except Exception as e:
        if os.path.exists(filepath):
            os.remove(filepath)
        raise HTTPException(status_code=500, detail=f"Failed to save upload: {e}")

    # Inspect zip to guard against zip bombs
    try:
        with zipfile.ZipFile(filepath, "r") as zf:
            total_uncompressed = sum(info.file_size for info in zf.infolist())
            if total_uncompressed > MAX_USER_STORAGE_BYTES * 3:
                if os.path.exists(filepath):
                    os.remove(filepath)
                raise HTTPException(
                    status_code=413,
                    detail=f"Extracted codebase ({round(total_uncompressed / (1024*1024), 1)} MB) exceeds allowed limit."
                )
    except zipfile.BadZipFile:
        if os.path.exists(filepath):
            os.remove(filepath)
        raise HTTPException(status_code=400, detail="Corrupted or invalid zip file.")

    try:
        project_path = extract_project(filepath, extract_dir=scope_dir)
    except Exception as e:
        if os.path.exists(filepath):
            os.remove(filepath)
        raise HTTPException(status_code=400, detail=f"Could not extract zip: {e}")

    try:
        result = run_full_analysis(project_path)
    except Exception as e:
        if os.path.exists(filepath):
            os.remove(filepath)
        shutil.rmtree(project_path, ignore_errors=True)
        raise HTTPException(status_code=500, detail=f"Analysis failed: {e}")

    pname = os.path.basename(project_path)
    result["project_name"] = pname

    # Persist project and analysis to MongoDB
    try:
        project_doc = {
            "name": pname,
            "user_id": str(user["_id"]) if user else None,
            "username": user["username"] if user else None,
            "zip_path": filepath,
            "project_path": project_path,
            "source": "zip",
            "created_at": datetime.utcnow(),
        }
        p_res = await projects_col.insert_one(project_doc)
        analysis_doc = {
            "project_id": str(p_res.inserted_id),
            "symbol_table": result.get("symbol_table", {}),
            "call_graph": result.get("call_graph", {}),
            "dep_graph": result.get("dep_graph", {}),
            "cfgs": result.get("cfgs", {}),
            "created_at": datetime.utcnow(),
        }
        a_res = await analyses_col.insert_one(analysis_doc)
        result["project_id"] = str(p_res.inserted_id)
        result["analysis_id"] = str(a_res.inserted_id)
    except Exception as e:
        print(f"MongoDB persistence warning: {e}")

    return result


@app.post("/api/analyze-git")
async def analyze_git(request: Request, req: GitRequest):
    git_url = (req.url or "").strip()
    if not git_url or git_url.startswith("-") or not re.match(r"^(https?://|git@|ssh://)", git_url, re.IGNORECASE):
        raise HTTPException(status_code=400, detail="Invalid Git repository URL")

    user = await get_optional_user(request)
    user_id = str(user["_id"]) if user else None

    # Check user storage quota
    current_storage = await calculate_user_storage(user_id) if user_id else 0
    if current_storage >= MAX_USER_STORAGE_BYTES:
        used_mb = current_storage / (1024 * 1024)
        raise HTTPException(
            status_code=413,
            detail=f"Storage quota reached: You have used {used_mb:.1f} MB of your 200 MB limit. Please delete existing projects to free up space."
        )

    scope_dir = os.path.join(
        UPLOAD_DIR,
        f"user_{user_id}" if user_id else f"guest_{uuid.uuid4().hex[:8]}",
    )
    os.makedirs(scope_dir, exist_ok=True)
    repo_name = git_url.rstrip("/").split("/")[-1].replace(".git", "") or "repo"
    repo_name = re.sub(r"[^A-Za-z0-9._-]", "_", repo_name)
    dest = os.path.join(scope_dir, f"{repo_name}-{uuid.uuid4().hex[:8]}")

    try:
        subprocess.run(
            ["git", "clone", "--depth", "1", "--", git_url, dest],
            check=True,
            capture_output=True,
            timeout=120,
        )
    except FileNotFoundError:
        shutil.rmtree(dest, ignore_errors=True)
        raise HTTPException(status_code=500, detail="git is not installed on the server")
    except subprocess.CalledProcessError as e:
        shutil.rmtree(dest, ignore_errors=True)
        raise HTTPException(status_code=400, detail=f"git clone failed: {e.stderr.decode(errors='ignore')}")
    except subprocess.TimeoutExpired:
        shutil.rmtree(dest, ignore_errors=True)
        raise HTTPException(status_code=408, detail="git clone timed out")

    # Enforce 200MB limit on cloned repo
    cloned_size = get_dir_size(dest)
    if cloned_size > MAX_USER_STORAGE_BYTES or (user_id and (current_storage + cloned_size > MAX_USER_STORAGE_BYTES)):
        shutil.rmtree(dest, ignore_errors=True)
        used_mb = current_storage / (1024 * 1024)
        repo_mb = cloned_size / (1024 * 1024)
        raise HTTPException(
            status_code=413,
            detail=f"Repository size ({repo_mb:.1f} MB) exceeds your 200 MB storage quota (currently using {used_mb:.1f} MB)."
        )

    try:
        result = run_full_analysis(dest)
    except Exception as e:
        shutil.rmtree(dest, ignore_errors=True)
        raise HTTPException(status_code=500, detail=f"Analysis failed: {e}")

    result["project_name"] = repo_name

    # Persist project and analysis to MongoDB
    try:
        project_doc = {
            "name": repo_name,
            "git_url": git_url,
            "project_path": dest,
            "user_id": str(user["_id"]) if user else None,
            "username": user["username"] if user else None,
            "source": "git",
            "created_at": datetime.utcnow(),
        }
        p_res = await projects_col.insert_one(project_doc)
        analysis_doc = {
            "project_id": str(p_res.inserted_id),
            "symbol_table": result.get("symbol_table", {}),
            "call_graph": result.get("call_graph", {}),
            "dep_graph": result.get("dep_graph", {}),
            "cfgs": result.get("cfgs", {}),
            "created_at": datetime.utcnow(),
        }
        a_res = await analyses_col.insert_one(analysis_doc)
        result["project_id"] = str(p_res.inserted_id)
        result["analysis_id"] = str(a_res.inserted_id)
    except Exception as e:
        print(f"MongoDB persistence warning: {e}")

    return result


class FileContentRequest(BaseModel):
    project_name: str
    file_path: str
    project_id: str | None = None


async def _resolve_project_dir(req: FileContentRequest, user: dict | None = None) -> tuple[str | None, dict | None]:
    """Resolve the on-disk directory and MongoDB record for a zip or git-cloned project."""
    candidates: list[str] = []
    matched_proj: dict | None = None

    if req.project_id:
        try:
            proj = await projects_col.find_one({"_id": ObjectId(req.project_id)})
            if proj:
                matched_proj = proj
                if proj.get("user_id") and (not user or proj["user_id"] != str(user["_id"])):
                    raise HTTPException(status_code=403, detail="Not authorized to access this project's files")
                if proj.get("project_path"):
                    candidates.append(proj["project_path"])
                if proj.get("zip_path"):
                    stem = os.path.splitext(os.path.basename(proj["zip_path"]))[0]
                    candidates.append(os.path.join(os.path.dirname(proj["zip_path"]), stem))
                    candidates.append(os.path.join(UPLOAD_DIR, stem))
        except HTTPException:
            raise
        except Exception:
            pass

    if req.project_name and matched_proj is None:
        try:
            name_query: dict = {"name": req.project_name}
            if user:
                name_query["user_id"] = str(user["_id"])
            else:
                name_query["$or"] = [{"user_id": None}, {"user_id": {"$exists": False}}]
            proj = await projects_col.find_one(name_query, sort=[("created_at", -1)])
            if proj:
                matched_proj = proj
                if proj.get("project_path"):
                    candidates.append(proj["project_path"])
                if proj.get("zip_path"):
                    stem = os.path.splitext(os.path.basename(proj["zip_path"]))[0]
                    candidates.append(os.path.join(os.path.dirname(proj["zip_path"]), stem))
            else:
                other_proj = await projects_col.find_one({"name": req.project_name})
                if other_proj and other_proj.get("user_id"):
                    raise HTTPException(status_code=403, detail="Not authorized to access this project's files")
        except HTTPException:
            raise
        except Exception:
            pass
        if matched_proj:
            candidates.append(os.path.join(UPLOAD_DIR, req.project_name))

    for cand in candidates:
        if cand and os.path.isdir(cand):
            return os.path.abspath(cand), matched_proj

    return None, matched_proj


@app.post("/api/file-content")
async def get_file_content(req: FileContentRequest, request: Request):
    """
    Return the raw source of a single file inside an uploaded or cloned project.
    """
    user = await get_optional_user(request)
    project_dir, project_doc = await _resolve_project_dir(req, user=user)
    if project_doc and project_doc.get("user_id") and (
        not user or project_doc.get("user_id") != str(user["_id"])
    ):
        raise HTTPException(status_code=403, detail="Not authorized to access this project's files")

    if not project_dir:
        raise HTTPException(status_code=404, detail=f"Project files not found for: {req.project_name}")

    req_rel = req.file_path.replace("\\", "/").lstrip("/")
    if ".." in req_rel.split("/") or os.path.isabs(req.file_path):
        raise HTTPException(status_code=403, detail="Path traversal not allowed")

    full_path = os.path.abspath(os.path.join(project_dir, req_rel))

    if os.path.commonpath([full_path, project_dir]) != project_dir:
        raise HTTPException(status_code=403, detail="Path traversal not allowed")

    if not os.path.isfile(full_path):
        if os.path.isdir(project_dir):
            target_suffix = req_rel
            for root, _, files in os.walk(project_dir):
                for f in files:
                    cand = os.path.abspath(os.path.join(root, f))
                    if cand.replace("\\", "/").endswith(target_suffix) and os.path.commonpath([cand, project_dir]) == project_dir:
                        full_path = cand
                        break
                else:
                    continue
                break
            else:
                raise HTTPException(status_code=404, detail=f"File not found: {req.file_path}")
        else:
            raise HTTPException(status_code=404, detail=f"File not found: {req.file_path}")

    try:
        with open(full_path, "r", encoding="utf-8", errors="replace") as fh:
            content = fh.read()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

    return {"content": content, "path": req.file_path}


@app.post("/api/explain")
async def api_explain(req: ExplainRequest):
    """Explain a code node using Gemini AI, with a static structural summary fallback."""
    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if not api_key or api_key == "your_gemini_api_key_here":
        return {
            "summary": build_static_explanation(req.node_id, req.snippet, req.type),
            "node_id": req.node_id,
            "mode": "static",
        }

    try:
        import google.genai as genai
        client = genai.Client(api_key=api_key)
        prompt = f"""You are a code analysis assistant. Analyze this {req.type} and explain it clearly.

Function/Method name: {req.node_id}

Source code:
{req.snippet}

Provide a concise summary:
1. **What it does** — one sentence overview
2. **Inputs** — parameters and types
3. **Process** — core logic steps
4. **Output/Effect** — return values or mutations
5. **Calls** — other functions called
Keep it short and clear."""
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
        )
        summary = response.text if hasattr(response, "text") else str(response)
        if not summary:
            summary = build_static_explanation(req.node_id, req.snippet, req.type)
        return {"summary": summary, "node_id": req.node_id, "mode": "ai"}
    except Exception as e:
        print(f"Gemini explain fallback: {e}")
        return {
            "summary": build_static_explanation(req.node_id, req.snippet, req.type),
            "node_id": req.node_id,
            "mode": "static",
        }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
