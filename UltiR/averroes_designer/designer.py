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

import ipaddress
import json
import os
import re
import socket
import time
import unicodedata
import uuid
import zipfile
from collections import Counter
from io import BytesIO
from pathlib import Path
from urllib.parse import quote, urlparse

import httpx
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

# Test chat with provider "server" (the default) uses the LLM configured in .env via
# web/llm_client.py (LLM_PROVIDER + MISTRAL_API_KEY / OLLAMA_* / VLLM_*).


def _server_model() -> str | None:
    """AVERROES_DESIGNER_MODEL if set, else the model set in .env for LLM_PROVIDER.
    None lets llm_client use its default (it reads OLLAMA_MODEL / VLLM_MODEL itself,
    but not MISTRAL_MODEL, hence the explicit lookup)."""
    if os.environ.get("AVERROES_DESIGNER_MODEL"):
        return os.environ["AVERROES_DESIGNER_MODEL"]
    if os.environ.get("LLM_PROVIDER", "mistral").lower() == "mistral":
        return os.environ.get("MISTRAL_MODEL") or None
    return None

# Test-chat providers where the teacher brings their own key instead of using the
# server's LLM. The model is editable in the page, these are only the defaults. Keep
# in sync with LLM_PROVIDERS in static/averroes_designer.html and
# static/averroes_designer_standalone.html.
# "custom" is any OpenAI-compatible endpoint (OpenRouter, Groq, DeepSeek, vLLM, ...).
_LLM_PROVIDERS = {
    "mistral":   {"base": "https://api.mistral.ai/v1",                        "model": "mistral-small-latest"},
    "openai":    {"base": "https://api.openai.com/v1",                        "model": "gpt-4.1-mini"},
    "anthropic": {"base": "https://api.anthropic.com/v1",                     "model": "claude-haiku-5-5"},
    "gemini":    {"base": "https://generativelanguage.googleapis.com/v1beta", "model": "gemini-2.5-flash"},
    "custom":    {"base": "",                                                 "model": ""},
}
_MAX_TOKENS = 800
# OpenAI and Gemini count hidden reasoning tokens against the output limit, so a
# reasoning model given 800 tokens can return an empty answer.
_REASONING_MAX_TOKENS = 4096
# A custom base URL makes the server send a request to an address the user typed.
# Private, loopback and link-local addresses are refused unless this is set (e.g.
# for a model hosted on the university's internal network).
_ALLOW_PRIVATE_URLS = os.environ.get("AVERROES_DESIGNER_ALLOW_PRIVATE_URLS", "").lower() in ("1", "true", "yes")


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


# ── Test-chat LLM providers ───────────────────────────────────────────────────

def _check_custom_base_url(url: str) -> str:
    """Validate a user-supplied base URL. Blocking (DNS); call in a thread."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise HTTPException(400, detail="Base URL must start with http:// or https://")
    if not _ALLOW_PRIVATE_URLS:
        try:
            infos = socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
        except (socket.gaierror, UnicodeError):
            raise HTTPException(400, detail="Cannot resolve the base URL host")
        for info in infos:
            if not ipaddress.ip_address(info[4][0].split("%")[0]).is_global:
                raise HTTPException(400, detail="Base URL points to a private or local address")
    return url.rstrip("/")


def _api_error_message(status: int, text: str) -> str:
    """Pull a readable message out of the error bodies the providers return."""
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, list) and data:
        data = data[0]
    msg = None
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            msg = err.get("message")
        elif isinstance(err, str):
            msg = err
        detail = data.get("detail")
        msg = msg or data.get("message") or (detail if isinstance(detail, str) else None)
    return f"API error {status}: {msg}" if msg else f"API error {status}"


async def _stream_server_llm(messages: list[dict]):
    """Yield text tokens from the LLM configured in .env (web/llm_client.py)."""
    from llm_client import LLMClient
    try:
        client = await run_in_threadpool(LLMClient)
    except Exception as e:  # e.g. MISTRAL_API_KEY not configured
        raise RuntimeError(f"The server's AI model is not configured ({e}). Choose a provider and enter your own API key.")
    stream = await client.chat.stream_async(model=_server_model(), messages=messages, max_tokens=_MAX_TOKENS)
    async for chunk in stream:
        token = chunk.data.choices[0].delta.content
        if token:
            yield token


async def _stream_llm(provider: str, api_key: str, model: str, base: str, messages: list[dict]):
    """Yield text tokens from the provider. messages[0] is the system prompt."""
    system, turns = messages[0]["content"], messages[1:]
    headers = {"Content-Type": "application/json"}
    if provider == "anthropic":
        url = f"{base}/messages"
        headers.update({"x-api-key": api_key, "anthropic-version": "2023-06-01"})
        payload = {"model": model, "system": system, "messages": turns,
                   "max_tokens": _MAX_TOKENS, "stream": True}
    elif provider == "gemini":
        url = f"{base}/models/{quote(model, safe='')}:streamGenerateContent?alt=sse"
        headers["x-goog-api-key"] = api_key
        payload = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [
                {"role": "model" if t["role"] == "assistant" else "user", "parts": [{"text": t["content"]}]}
                for t in turns
            ],
            "generationConfig": {"maxOutputTokens": _REASONING_MAX_TOKENS},
        }
    else:  # mistral, openai, custom: OpenAI chat-completions format
        url = f"{base}/chat/completions"
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        payload = {"model": model, "messages": messages, "stream": True}
        if provider == "openai":
            payload["max_completion_tokens"] = _REASONING_MAX_TOKENS
        else:
            payload["max_tokens"] = _MAX_TOKENS

    async with httpx.AsyncClient(timeout=httpx.Timeout(90, connect=10)) as client:
        async with client.stream("POST", url, headers=headers, json=payload) as resp:
            if resp.status_code >= 400:
                body = (await resp.aread()).decode("utf-8", "replace")
                raise RuntimeError(_api_error_message(resp.status_code, body))
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if not data or data == "[DONE]":
                    continue
                try:
                    d = json.loads(data)
                except ValueError:
                    continue
                if provider == "anthropic":
                    if d.get("type") == "error":
                        raise RuntimeError((d.get("error") or {}).get("message") or "API error")
                    token = (d.get("delta") or {}).get("text") if d.get("type") == "content_block_delta" else None
                elif provider == "gemini":
                    parts = (((d.get("candidates") or [{}])[0].get("content")) or {}).get("parts") or []
                    token = "".join(p.get("text", "") for p in parts if not p.get("thought"))
                else:
                    token = ((d.get("choices") or [{}])[0].get("delta") or {}).get("content")
                if token:
                    yield token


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
    provider      = (body.get("provider") or "server").strip().lower()
    model         = (body.get("model") or "").strip()[:200]

    if not user_message:
        raise HTTPException(400, detail="Empty message")
    if provider != "server" and provider not in _LLM_PROVIDERS:
        raise HTTPException(400, detail="Unknown provider")
    if not system_prompt:
        raise HTTPException(400, detail="System prompt required")
    if provider == "server":
        base = ""  # key, model and endpoint all come from .env
    elif provider == "custom":
        # A local / self-hosted OpenAI-compatible server may not need a key.
        base = await run_in_threadpool(_check_custom_base_url, (body.get("base_url") or "").strip())
        if not model:
            raise HTTPException(400, detail="Model name required for a custom endpoint")
    else:
        if not api_key:
            raise HTTPException(400, detail="API key required")
        base  = _LLM_PROVIDERS[provider]["base"]
        model = model or _LLM_PROVIDERS[provider]["model"]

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
            tokens = (_stream_server_llm(messages) if provider == "server"
                      else _stream_llm(provider, api_key, model, base, messages))
            async for token in tokens:
                yield f"data: {json.dumps({'token': token})}\n\n"
            yield "data: [DONE]\n\n"
        except httpx.HTTPError as e:
            yield f"data: {json.dumps({'error': f'Could not reach the provider: {type(e).__name__}'})}\n\n"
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
