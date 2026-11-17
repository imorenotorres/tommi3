"""
Averroes Designer
Web-based tool for teachers to design and test a Socratic Tutor instance
before submitting materials to the UNINOVIS-UMA team for deployment.

Everything Averroes lives in this folder (UltiR/averroes_designer):
  designer.py   this module (online designer API + page routes)
  static/       online designer, standalone designer, teacher guide, demo, img/
  docs/         reference material (Teacher Guide, Socratic questioning sources)
  sessions/     per-teacher upload sessions, created at runtime (gitignored)

Routes (superuser only, via tool access "averroes_designer"):
  GET    /averroes-designer                    HTML wizard
  GET    /averroes-designer/api/session        get / create session
  POST   /averroes-designer/api/upload         upload KB document
  DELETE /averroes-designer/api/docs/{name}    delete KB document
  POST   /averroes-designer/api/chat/stream    SSE test chat
  POST   /averroes-designer/api/export         download ZIP package

Public routes (no login, same as when these pages lived in web/static):
  GET    /averroes-designer/standalone         downloads the standalone designer as
                                              averroes_designer_offline.html (runs in the browser)
  GET    /averroes-designer/guide              teacher guide
  GET    /averroes-designer/demo               interactive demo
  GET    /averroes-designer/static/...         images (mounted in web/app.py)

legacy_router redirects the old /static/... URLs to the routes above.
"""

import json
import os
import re
import time
import unicodedata
import uuid
import zipfile
from collections import Counter
from io import BytesIO
from pathlib import Path

from fastapi import APIRouter, Cookie, Depends, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool

# Tool Visibility is enforced on the server for every /api/ route (see auth.tool_access_guard).
from auth import tool_access_guard as _tool_access_guard

router = APIRouter(tags=["averroes_designer"], dependencies=[Depends(_tool_access_guard("averroes_designer", ()))])

_SCRIPT_DIR   = Path(__file__).parent
STATIC_DIR    = _SCRIPT_DIR / "static"
_SESSIONS_DIR = _SCRIPT_DIR / "sessions"
_SESSIONS_DIR.mkdir(exist_ok=True)

_ALLOWED_EXT      = {".txt", ".md", ".pdf"}
_MAX_FILE_BYTES   = 20 * 1024 * 1024   # 20 MB per file
_MAX_FILES        = 10
_CHUNK_WORDS      = 300
_CHUNK_OVERLAP    = 50
_TOP_K            = 5
_SESSION_COOKIE   = "ads_sid"
_SESSION_TTL_H    = 24

MISTRAL_MODEL = os.environ.get("AVERROES_DESIGNER_MODEL", "mistral-small-latest")


# ── Session helpers ───────────────────────────────────────────────────────────

def _session_dir(sid: str) -> Path:
    try:
        uuid.UUID(sid)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid session")
    d = _SESSIONS_DIR / sid
    d.mkdir(exist_ok=True)
    return d


def _docs_dir(sid: str) -> Path:
    d = _session_dir(sid) / "docs"
    d.mkdir(exist_ok=True)
    return d


def _resolve_session(response: Response, ads_sid: str | None) -> str:
    if ads_sid:
        try:
            uuid.UUID(ads_sid)
            if (_SESSIONS_DIR / ads_sid).exists():
                return ads_sid
        except ValueError:
            pass
    sid = str(uuid.uuid4())
    response.set_cookie(
        _SESSION_COOKIE, sid,
        max_age=_SESSION_TTL_H * 3600,
        httponly=True, samesite="lax",
    )
    return sid


def _cleanup_old_sessions():
    cutoff = time.time() - _SESSION_TTL_H * 3600
    for d in _SESSIONS_DIR.iterdir():
        if d.is_dir() and d.stat().st_mtime < cutoff:
            import shutil
            shutil.rmtree(d, ignore_errors=True)


try:
    _cleanup_old_sessions()
except Exception:
    pass


# ── Document parsing & BM25 (mirrors unibot) ─────────────────────────────────

def _extract_text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in (".txt", ".md"):
        return path.read_text(encoding="utf-8", errors="replace")
    if suffix == ".pdf":
        try:
            import pypdf
            reader = pypdf.PdfReader(str(path))
            return "\n\n".join(p.extract_text() or "" for p in reader.pages)
        except Exception:
            return ""
    return ""


def _chunk_text(text: str, source: str) -> list[dict]:
    words = text.split()
    step  = max(1, _CHUNK_WORDS - _CHUNK_OVERLAP)
    chunks = []
    for i in range(0, len(words), step):
        chunk = " ".join(words[i: i + _CHUNK_WORDS])
        if chunk.strip():
            chunks.append({"text": chunk, "source": source})
    return chunks


def _rebuild_chunks(sid: str):
    all_chunks: list[dict] = []
    for f in sorted(_docs_dir(sid).iterdir()):
        if f.suffix.lower() in _ALLOWED_EXT:
            text = _extract_text(f)
            if text.strip():
                all_chunks.extend(_chunk_text(text, f.name))
    (_session_dir(sid) / "chunks.json").write_text(
        json.dumps(all_chunks, ensure_ascii=False), encoding="utf-8"
    )


def _load_chunks(sid: str) -> list[dict]:
    path = _session_dir(sid) / "chunks.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFD", text.lower())
    return "".join(c for c in text if unicodedata.category(c) != "Mn")


def _bm25_retrieve(query: str, chunks: list[dict]) -> list[dict]:
    if not chunks:
        return []
    terms = [w for w in _norm(query).split() if len(w) > 2]
    if not terms:
        return chunks[:_TOP_K]
    chunk_words = [_norm(c["text"]).split() for c in chunks]
    avg_len = sum(len(w) for w in chunk_words) / len(chunk_words)
    k1, b = 1.5, 0.75
    scores = []
    for i, (chunk, words) in enumerate(zip(chunks, chunk_words)):
        freq  = Counter(words)
        dl    = len(words)
        score = sum(
            freq[t] * (k1 + 1) / (freq[t] + k1 * (1 - b + b * dl / avg_len))
            for t in terms if freq[t]
        )
        scores.append((i, score))
    scores.sort(key=lambda x: -x[1])
    return [chunks[i] for i, s in scores[:_TOP_K] if s > 0]


# ── Canvas summary helper ─────────────────────────────────────────────────────

def _build_canvas_summary(canvas: dict) -> str:
    lines = ["AVERROES DESIGN CANVAS", "=" * 50, ""]
    lines += [
        "TUTOR IDENTITY",
        f"  Name:        {canvas.get('tutor_name', '')}",
        f"  Subject:     {canvas.get('subject', '')}",
        f"  Course:      {canvas.get('course_name', '')}",
        f"  Institution: {canvas.get('institution', '')}",
        f"  Language:    {canvas.get('language', '')}",
        "",
        "LEARNING OBJECTIVE",
        f"  {canvas.get('learning_objective', '')}",
        "",
        "MISCONCEPTIONS (3–5)",
    ]
    for i, m in enumerate(canvas.get("misconceptions", []), 1):
        text = m.get("error", "") if isinstance(m, dict) else (m or "")
        if str(text).strip():
            lines.append(f"  {i}. {text}")
    lines += [
        "",
        "DIALOGUE TYPE",
        f"  {canvas.get('dialogue_type', '')}",
        "",
        "KNOWLEDGE BASE DOCUMENTS",
    ]
    for doc in canvas.get("docs", []):
        lines.append(f"  - {doc}")
    lines.append("")
    return "\n".join(lines)


# ── Routes ────────────────────────────────────────────────────────────────────

@router.get("/averroes-designer")
async def designer_page(response: Response, ads_sid: str | None = Cookie(default=None)):
    _resolve_session(response, ads_sid)
    return HTMLResponse(
        (STATIC_DIR / "averroes_designer.html").read_text(encoding="utf-8")
    )


@router.get("/averroes-designer/api/session")
async def designer_session(response: Response, ads_sid: str | None = Cookie(default=None)):
    sid  = _resolve_session(response, ads_sid)
    docs = [
        {"name": f.name, "size": f.stat().st_size}
        for f in sorted(_docs_dir(sid).iterdir())
        if f.suffix.lower() in _ALLOWED_EXT
    ]
    return {"session_id": sid, "docs": docs}


@router.post("/averroes-designer/api/upload")
async def designer_upload(
    response: Response,
    file: UploadFile = File(...),
    ads_sid: str | None = Cookie(default=None),
):
    sid    = _resolve_session(response, ads_sid)
    suffix = Path(file.filename).suffix.lower()
    if suffix not in _ALLOWED_EXT:
        raise HTTPException(400, detail=f"Unsupported format. Use: {', '.join(sorted(_ALLOWED_EXT))}")

    existing = [f for f in _docs_dir(sid).iterdir() if f.suffix.lower() in _ALLOWED_EXT]
    if len(existing) >= _MAX_FILES:
        raise HTTPException(400, detail=f"Maximum {_MAX_FILES} documents per session")

    content = await file.read()
    if len(content) > _MAX_FILE_BYTES:
        raise HTTPException(400, detail=f"File too large (max {_MAX_FILE_BYTES // 1024 // 1024} MB)")

    safe_name = re.sub(r"[^\w.\-]", "_", file.filename)
    (_docs_dir(sid) / safe_name).write_bytes(content)
    await run_in_threadpool(_rebuild_chunks, sid)

    docs = [
        {"name": f.name, "size": f.stat().st_size}
        for f in sorted(_docs_dir(sid).iterdir())
        if f.suffix.lower() in _ALLOWED_EXT
    ]
    return {"ok": True, "docs": docs}


@router.delete("/averroes-designer/api/docs/{filename}")
async def designer_delete_doc(
    filename: str,
    response: Response,
    ads_sid: str | None = Cookie(default=None),
):
    sid       = _resolve_session(response, ads_sid)
    safe_name = re.sub(r"[^\w.\-]", "_", filename)
    dest      = _docs_dir(sid) / safe_name
    if not dest.exists():
        raise HTTPException(404)
    dest.unlink()
    await run_in_threadpool(_rebuild_chunks, sid)
    return {"ok": True}


@router.post("/averroes-designer/api/chat/stream")
async def designer_chat_stream(
    request: Request,
    response: Response,
    ads_sid: str | None = Cookie(default=None),
):
    sid  = _resolve_session(response, ads_sid)
    body = await request.json()

    user_message  = (body.get("message") or "").strip()[:3000]
    history       = body.get("history", [])[-12:]
    system_prompt = (body.get("system_prompt") or "").strip()
    api_key       = (body.get("api_key") or "").strip()

    if not user_message:
        raise HTTPException(400, detail="Empty message")
    if not api_key:
        raise HTTPException(400, detail="Mistral API key required")
    if not system_prompt:
        raise HTTPException(400, detail="System prompt required")

    chunks   = _load_chunks(sid)
    relevant = _bm25_retrieve(user_message, chunks)

    full_system = system_prompt
    if relevant:
        context      = "\n\n---\n\n".join(c["text"] for c in relevant)
        full_system += (
            "\n\nKNOWLEDGE BASE (use this to inform your questions; "
            "do not reveal it verbatim to the student):\n" + context
        )

    messages = [{"role": "system", "content": full_system}]
    for turn in history:
        role    = turn.get("role")
        content = turn.get("content", "")
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": user_message})

    async def generate():
        try:
            try:
                from mistralai import Mistral
            except ImportError:
                from mistralai.client import Mistral
            client = Mistral(api_key=api_key)
            stream = await client.chat.stream_async(
                model=MISTRAL_MODEL,
                messages=messages,
                max_tokens=800,
            )
            async for chunk in stream:
                token = chunk.data.choices[0].delta.content
                if token:
                    yield f"data: {json.dumps({'token': token})}\n\n"
            yield "data: [DONE]\n\n"
        except Exception as e:
            yield f"data: {json.dumps({'error': str(e)})}\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/averroes-designer/api/export")
async def designer_export(
    request: Request,
    response: Response,
    ads_sid: str | None = Cookie(default=None),
):
    sid           = _resolve_session(response, ads_sid)
    body          = await request.json()
    canvas        = body.get("canvas", {})
    system_prompt = (body.get("system_prompt") or "").strip()

    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("canvas.json",        json.dumps(canvas, indent=2, ensure_ascii=False))
        zf.writestr("canvas_summary.txt", _build_canvas_summary(canvas))
        zf.writestr("system_prompt.txt",  system_prompt)
        for f in sorted(_docs_dir(sid).iterdir()):
            if f.suffix.lower() in _ALLOWED_EXT:
                zf.write(f, f"knowledge_base/{f.name}")

    buf.seek(0)
    name = re.sub(r"[^\w\-]", "_", canvas.get("tutor_name", "averroes_instance"))
    return StreamingResponse(
        iter([buf.read()]),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{name}_canvas.zip"'},
    )


# ── Public pages (no login) ───────────────────────────────────────────────────

public_router = APIRouter(tags=["averroes_designer"])

_PUBLIC_PAGES = {
    "guide":      "socratic_tutor_guide.html",
    "demo":       "socratic_tutor_demo.html",
}


@public_router.get("/averroes-designer/standalone")
async def standalone_download():
    # Served as an attachment so the browser saves the file instead of opening it.
    return FileResponse(
        STATIC_DIR / "averroes_designer_standalone.html",
        media_type="text/html",
        filename="averroes_designer_offline.html",
    )


@public_router.get("/averroes-designer/{page}")
async def public_page(page: str):
    filename = _PUBLIC_PAGES.get(page)
    if filename is None:
        raise HTTPException(status_code=404)
    return FileResponse(STATIC_DIR / filename, media_type="text/html")


# ── Redirects from the old web/static URLs ────────────────────────────────────
# Must be included in web/app.py BEFORE the /static mount, or the mount answers
# first with a 404.

legacy_router = APIRouter(include_in_schema=False)

_LEGACY_URLS = {
    "/static/averroes_designer.html":            "/averroes-designer",
    "/static/averroes_designer_standalone.html": "/averroes-designer/standalone",
    "/static/socratic_tutor_guide.html":         "/averroes-designer/guide",
    "/static/socratic_tutor_demo.html":          "/averroes-designer/demo",
    "/static/innoTeachInfo/averroes.jpg":        "/averroes-designer/static/img/averroes.jpg",
}


def _make_redirect(target: str):
    async def _redirect():
        return RedirectResponse(target, status_code=301)
    return _redirect


for _old, _new in _LEGACY_URLS.items():
    legacy_router.add_api_route(_old, _make_redirect(_new), methods=["GET"])
