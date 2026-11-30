import sys
import os
import re
from pathlib import Path
from fastapi import APIRouter, UploadFile, File, Depends, HTTPException
from fastapi.responses import PlainTextResponse
from bson import ObjectId

# Ensure backend directory is in sys.path
BACKEND_DIR = Path(__file__).resolve().parent.parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.auth import get_current_user
from app.models import AnalysisOut, ProjectOut, AnnotationCreate, AnnotationOut
from app import crud
from app.database import projects_col

from main import (
    UPLOAD_DIR,
    save_file,
    extract_project,
    analyze_project,
    build_call_graph,
    build_dependency_graph,
    build_all_cfgs,
    graph_to_json,
)

router = APIRouter(tags=["Projects"])


def build_static_explanation(node_id: str, snippet: str, node_type: str = "function") -> str:
    """Generate a deterministic structural summary when Gemini API key is not configured."""
    lines = [ln for ln in (snippet or "").splitlines() if ln.strip()]
    header = lines[0].strip() if lines else node_id

    params = []
    m = re.search(r"\(([^)]*)\)", header)
    if m:
        raw_params = [p.strip() for p in m.group(1).split(",") if p.strip()]
        params = [p for p in raw_params if p not in ("self", "cls")]

    calls = sorted(set(re.findall(r"\b([A-Za-z_][\w.]*)\s*\(", "\n".join(lines[1:]))))
    calls = [c for c in calls if c not in ("if", "for", "while", "switch", "catch", "return", "sizeof")][:8]
    has_branch = any(re.search(r"\b(if|elif|else|switch|try|except|catch)\b", ln) for ln in lines)
    has_loop = any(re.search(r"\b(for|while|do)\b", ln) for ln in lines)
    returns = [ln.strip() for ln in lines if re.match(r"^(return|raise|throw)\b", ln.strip())][:3]

    flow_parts = []
    if has_branch:
        flow_parts.append("conditional branching")
    if has_loop:
        flow_parts.append("iterative looping")
    flow_desc = " with " + " and ".join(flow_parts) if flow_parts else ""

    summary_lines = [
        f"1. **What it does** — Defines {node_type} `{node_id}` ({len(lines)} lines{flow_desc}).",
        f"2. **Inputs** — {', '.join(f'`{p}`' for p in params) if params else 'No explicit parameters detected'}.",
        f"3. **Process** — Executes `{header}`{flow_desc or ' sequentially'}.",
        f"4. **Output/Effect** — {'; '.join(f'`{r}`' for r in returns) if returns else 'No explicit return statement in snippet'}.",
        f"5. **Calls** — {', '.join(f'`{c}`' for c in calls) if calls else 'No nested calls detected in snippet'}.",
    ]
    return "\n".join(summary_lines)


@router.post("/analyze", response_model=AnalysisOut)
async def analyze(
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
):
    user_id  = str(current_user["_id"])
    zip_path = save_file(file)
    extract_path = extract_project(zip_path)
    project  = await crud.create_project(user_id, file.filename, zip_path, project_path=extract_path)

    symbol_table = analyze_project(extract_path)

    call_graph = graph_to_json(build_call_graph(symbol_table))
    dep_graph  = graph_to_json(build_dependency_graph(symbol_table, extract_path))
    cfgs = build_all_cfgs(symbol_table, extract_path)

    return await crud.create_analysis(
        project["id"], symbol_table, call_graph, dep_graph, cfgs
    )


@router.get("/projects", response_model=list[ProjectOut])
async def list_projects(current_user: dict = Depends(get_current_user)):
    return await crud.get_user_projects(str(current_user["_id"]))


async def _verify_project_owner(project_id: str, current_user: dict) -> dict:
    project = await crud.get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if project.get("user_id") != str(current_user["_id"]):
        raise HTTPException(status_code=403, detail="Not your project")
    return project


async def _verify_analysis_owner(analysis_id: str, current_user: dict) -> tuple[dict, dict]:
    analysis = await crud.get_analysis(analysis_id)
    if not analysis:
        raise HTTPException(status_code=404, detail="Analysis not found")
    project = await _verify_project_owner(analysis["project_id"], current_user)
    return analysis, project


@router.get("/projects/{project_id}/analyses", response_model=list[AnalysisOut])
async def list_analyses(project_id: str,
                         current_user: dict = Depends(get_current_user)):
    await _verify_project_owner(project_id, current_user)
    return await crud.get_analyses_for_project(project_id)


@router.get("/analyses/{analysis_id}", response_model=AnalysisOut)
async def get_analysis(analysis_id: str,
                        current_user: dict = Depends(get_current_user)):
    analysis, _ = await _verify_analysis_owner(analysis_id, current_user)
    return analysis


@router.post("/analyses/{analysis_id}/annotations", response_model=AnnotationOut)
async def add_annotation(analysis_id: str, body: AnnotationCreate,
                          current_user: dict = Depends(get_current_user)):
    await _verify_analysis_owner(analysis_id, current_user)
    return await crud.create_annotation(
        analysis_id, body.node_id, body.note, body.color
    )


@router.get("/analyses/{analysis_id}/annotations", response_model=list[AnnotationOut])
async def get_annotations(analysis_id: str,
                           current_user: dict = Depends(get_current_user)):
    await _verify_analysis_owner(analysis_id, current_user)
    return await crud.get_annotations(analysis_id)


@router.delete("/annotations/{annotation_id}")
async def delete_annotation(annotation_id: str,
                              current_user: dict = Depends(get_current_user)):
    from app.database import annotations_col
    oid = crud._to_object_id(annotation_id)
    if not oid:
        raise HTTPException(status_code=404, detail="Not found")
    ann_doc = await annotations_col.find_one({"_id": oid})
    if not ann_doc:
        raise HTTPException(status_code=404, detail="Not found")
    await _verify_analysis_owner(ann_doc["analysis_id"], current_user)
    await crud.delete_annotation(annotation_id)
    return {"deleted": annotation_id}


# ── Serve source file contents ──────────────────────────────────────────
@router.get("/analyses/{analysis_id}/file", response_class=PlainTextResponse)
async def get_file_content(
    analysis_id: str,
    filepath: str,                              # e.g. ?filepath=src/main.py
    current_user: dict = Depends(get_current_user),
):
    """
    Returns raw source code of a file inside the analyzed project.
    filepath is relative to the extracted project root.
    """
    analysis, _ = await _verify_analysis_owner(analysis_id, current_user)

    # Get the project to find where the zip/repo was extracted
    try:
        proj_oid = ObjectId(analysis["project_id"])
    except Exception:
        raise HTTPException(status_code=404, detail="Project not found")

    project = await projects_col.find_one({"_id": proj_oid})
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    # Build the full path to the file
    extract_root = project.get("project_path")
    if not extract_root:
        zip_path = project.get("zip_path", "")
        if zip_path:
            project_name = os.path.splitext(os.path.basename(zip_path))[0]
            extract_root = os.path.join(UPLOAD_DIR, project_name)
        else:
            extract_root = os.path.join(UPLOAD_DIR, project.get("name", ""))

    extract_root = os.path.abspath(extract_root)
    safe_rel = filepath.replace("\\", "/").lstrip("/")
    full_path = os.path.abspath(os.path.join(extract_root, safe_rel))

    # Security check — make sure path doesn't escape the project folder
    if os.path.commonpath([full_path, extract_root]) != extract_root:
        raise HTTPException(status_code=403, detail="Access denied")

    if not os.path.isfile(full_path):
        raise HTTPException(status_code=404, detail=f"File not found: {filepath}")

    with open(full_path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


@router.delete("/projects/{project_id}")
async def delete_project(
    project_id: str,
    current_user: dict = Depends(get_current_user),
):
    # Make sure the project belongs to this user
    project = await crud.get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if project["user_id"] != str(current_user["_id"]):
        raise HTTPException(status_code=403, detail="Not your project")

    await crud.delete_project(project_id)
    return {"deleted": project_id}


@router.post("/analyses/{analysis_id}/explain")
async def explain_node(
    analysis_id: str,
    body: dict,
    current_user: dict = Depends(get_current_user),
):
    """
    Takes a node_id + its source code snippet,
    sends it to Gemini, returns a plain-English summary.
    """
    await _verify_analysis_owner(analysis_id, current_user)
    node_id   = body.get("node_id", "")
    code      = body.get("code", "")
    node_type = body.get("node_type", "function")

    if not code:
        raise HTTPException(status_code=400, detail="No code provided")

    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if not api_key or api_key == "your_gemini_api_key_here":
        return {"summary": build_static_explanation(node_id, code, node_type), "node_id": node_id}

    try:
        import google.genai as genai
        client = genai.Client(api_key=api_key)

        prompt = f"""You are a code analysis assistant. Analyze this {node_type} and explain it clearly.

Function/Method name: {node_id}

Source code:
{code}

Provide a concise summary with these sections:
1. **What it does** — one sentence overview
2. **Inputs** — what parameters/data it takes (if any)
3. **Process** — what steps happen inside it
4. **Output/Effect** — what it returns or what side effect it has
5. **Calls** — what other functions it calls (if any)

Keep it short, clear, and developer-friendly. No fluff."""

        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
        )

        summary = response.text if hasattr(response, "text") else str(response)
        return {"summary": summary, "node_id": node_id}

    except Exception as e:
        print(f"Gemini explain error: {e}")
        return {"summary": build_static_explanation(node_id, code, node_type), "node_id": node_id}
