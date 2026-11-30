"""
Chat endpoint using Google Gemini API.
Provides intelligent responses about the AI-assisted code understanding platform.
"""

from fastapi import APIRouter
from pydantic import BaseModel
from typing import Optional
import os
from app.knowledge_base import (
    get_knowledge_base,
    get_flowgen_summary,
    get_project_features,
    is_relevant_to_project,
)

router = APIRouter(tags=["Chat"])

# Pydantic models for chat
class ChatMessage(BaseModel):
    content: str
    project_context: Optional[dict] = None

class ChatResponse(BaseModel):
    response: str
    is_relevant: bool

# Get Gemini client (lazy initialization)
_client = None
_client_key = None


def _valid_gemini_key() -> str | None:
    key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if not key or key == "your_gemini_api_key_here":
        return None
    return key


def get_gemini_client():
    """Get or initialize Gemini client with API key from environment."""
    global _client, _client_key
    api_key = _valid_gemini_key()
    if not api_key:
        return None
    if _client is None or _client_key != api_key:
        import google.genai as genai
        _client = genai.Client(api_key=api_key)
        _client_key = api_key
    return _client


def _build_local_chat_response(query: str, project_context: dict | None = None) -> str:
    """Provide helpful built-in guidance when Gemini API key is not configured."""
    q = (query or "").strip().lower()

    if project_context:
        pname = project_context.get("project_name", "the current project")
        fn_count = project_context.get("functions", 0)
        cls_count = project_context.get("classes", 0)
        mth_count = project_context.get("methods", 0)
        cfg_count = project_context.get("cfgs", 0)
        sample_fns = project_context.get("sample_functions") or []
        if any(w in q for w in ("project", "code", "file", "function", "class", "summary", "overview", "analyze", "graph")):
            fn_list = ", ".join(f"`{f}`" for f in sample_fns[:8]) if sample_fns else "none detected"
            return (
                f"## Active Project: **{pname}**\n\n"
                f"• **Functions**: {fn_count}\n"
                f"• **Classes**: {cls_count}\n"
                f"• **Methods**: {mth_count}\n"
                f"• **Control Flow Graphs (CFGs)**: {cfg_count}\n\n"
                f"**Top symbols**: {fn_list}\n\n"
                "Click any node in the **Call Graph**, **Dependencies**, or **Control Flow (CFG)** tab to inspect its source code and structural breakdown."
            )

    if any(w in q for w in ("feature", "what can", "capabilities", "help", "support")):
        features = "\n".join(f"• {f}" for f in get_project_features())
        return (
            "## FlowGen Capabilities\n\n"
            f"{features}\n\n"
            "**Supported languages**: Python (`.py`), JavaScript (`.js`), C (`.c`, `.h`), and C++ (`.cpp`, `.hpp`).\n"
            "Upload a `.zip` archive or paste a Git repository URL in this bar to start analyzing!"
        )

    if any(w in q for w in ("upload", "zip", "git", "how to", "start")):
        return (
            "## Getting Started with FlowGen\n\n"
            "1. Drag and drop a `.zip` codebase onto the upload box, or paste a Git repository URL here.\n"
            "2. Explore the **Call Graph**, **Dependencies**, and **Control Flow (CFG)** tabs.\n"
            "3. Click any node to view its source code, line highlight, AI summary, and save personal notes."
        )

    return (
        "## FlowGen Assistant\n\n"
        f"{get_flowgen_summary().strip()}\n\n"
        "You can paste a **Git repository URL** right here to analyze it, or ask about supported languages, graphs (Call, Dependency, CFG), or features."
    )

# System prompt that contextualizes Gemini with project knowledge
SYSTEM_PROMPT = f"""You are a helpful AI assistant for the "AI-assisted Code Understanding Platform" - a web application that helps developers understand complex codebases through automatic visualization and analysis.

KEY INFORMATION ABOUT THE PLATFORM:

{get_knowledge_base()}

IMPORTANT GUIDELINES:
1. Always provide accurate, helpful information about the platform
2. If asked about FlowGen, explain it as an automatic code flow visualization engine
3. When users ask how to use the platform, provide clear, step-by-step guidance
4. If a question is not related to the platform, politely redirect the conversation back to the platform
5. Be friendly, professional, and concise in your responses
6. Use the knowledge provided above as the source of truth about the platform
7. If you don't have specific information about something, suggest the user check the Help section or contact support

FORMATTING INSTRUCTIONS:
- Use markdown formatting for better readability
- Use **bold** for important terms and key concepts
- Use ## Headers for main topics
- Use bullet points (•) or numbered lists for steps and features
- Add line breaks between sections for spacing
- Use code blocks with triple backticks for any code examples
- Keep paragraphs short and concise
- Use line breaks liberally to improve readability

CONVERSATION STYLE:
- Be conversational and helpful
- Use simple language when possible
- Provide examples when explaining features
- Ask follow-up questions if clarification is needed
- Always stay in character as the platform's AI assistant"""

@router.post("/chat", response_model=ChatResponse)
@router.post("/api/chat", response_model=ChatResponse)
async def chat(
    message: ChatMessage,
):
    """
    Chat endpoint using Google Gemini API (with built-in knowledge base fallback).
    Provides intelligent responses about the platform and optional active project context.
    """
    is_relevant = is_relevant_to_project(message.content) or bool(message.project_context)

    client = get_gemini_client()
    if client is None:
        return ChatResponse(
            response=_build_local_chat_response(message.content, message.project_context),
            is_relevant=is_relevant,
        )

    try:
        context_block = ""
        if message.project_context:
            context_block = f"\nACTIVE PROJECT CONTEXT:\n{message.project_context}\n"

        full_message = f"{SYSTEM_PROMPT}{context_block}\n\nUser Question: {message.content}"

        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=full_message,
        )

        bot_response = response.text if hasattr(response, "text") else str(response)
        if not bot_response:
            bot_response = _build_local_chat_response(message.content, message.project_context)

        return ChatResponse(
            response=bot_response,
            is_relevant=is_relevant,
        )
    except Exception as e:
        print(f"Gemini API Error (using local fallback): {e}")
        return ChatResponse(
            response=_build_local_chat_response(message.content, message.project_context),
            is_relevant=is_relevant,
        )


@router.get("/chat/features")
@router.get("/api/chat/features")
async def get_features():
    """
    Returns a list of platform features.
    Useful for the chatbot to suggest capabilities.
    No authentication required.
    """
    return {
        "features": get_project_features()
    }
