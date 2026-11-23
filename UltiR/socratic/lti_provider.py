"""
Published Socratic Tutors — LTI 1.1 tool

Serves the Socratic tutors that superusers publish at /averroes-tutors
(UltiR/averroes_tutors). Moodle registers this tool once; when a teacher first
opens an activity that uses it, they pick one of the published tutors, and from
then on students of that activity go straight into that tutor.

Configuration (web/.env, read at launch time, no restart needed):
    LTI_CONSUMER_KEY_SOCRATIC=socratic_uma
    LTI_CONSUMER_SECRET_SOCRATIC=<shared_secret>
    AVERROES_TUTOR_MODEL=<optional model override for the server LLM>

Moodle setup:
    Tool URL: https://gloria.uma.es/lti/socratic
    Consumer key / Shared secret: as above

AI model: by default the server LLM from web/.env (as the designer's "server"
option). Anyone can switch to their own API key (Mistral, OpenAI, Anthropic,
Gemini or an OpenAI-compatible endpoint); the key is sent with each message and
never stored. Message limits for the server LLM:
    public "Try it"   10 messages per hour per IP address
    Moodle            30 messages per 10 minutes per session
With an own key: 60 messages per 10 minutes per session (abuse protection).

Chats are not stored on the server. The only stored data is which tutor each
Moodle activity uses (data/links.json: course id + resource link id -> tutor).
"""

import json
import logging
import os
import threading
import time
from pathlib import Path

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool

from UltiR.lti_common import LTISessionStore, _client_ip, is_instructor, lti_launch
from UltiR.averroes_tutors.runner import list_slugs, load_tutor, public_info, tutor_exists
from UltiR.averroes_designer.designer import (
    _LLM_PROVIDERS, _bm25_retrieve, _check_custom_base_url, _server_model, _stream_llm,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["lti_socratic"])

_APP_DIR    = Path(__file__).parent
_STATIC_DIR = _APP_DIR / "static"
_DATA_DIR   = _APP_DIR / "data"
_DATA_DIR.mkdir(exist_ok=True)
_LINKS_FILE = _DATA_DIR / "links.json"
_WEB_ENV    = _APP_DIR.parent.parent / "web" / ".env"

_MAX_TOKENS = 800

# (max messages, window in seconds)
_LIMIT_PUBLIC_IP   = (10, 3600)
_LIMIT_MOODLE      = (30, 600)
_LIMIT_OWN_KEY     = (60, 600)
_MAX_TRACKED_IPS   = 50_000

sessions = LTISessionStore()
_ip_hits: dict[str, list[float]] = {}
_links_lock = threading.Lock()


# ── Helpers ───────────────────────────────────────────────────────────────────

def _lti_credentials() -> tuple[str, str] | None:
    try:
        from dotenv import dotenv_values
        env = dotenv_values(_WEB_ENV) if _WEB_ENV.exists() else {}
    except Exception:
        env = {}
    key = (env.get("LTI_CONSUMER_KEY_SOCRATIC") or os.environ.get("LTI_CONSUMER_KEY_SOCRATIC") or "socratic_uma").strip()
    secret = (env.get("LTI_CONSUMER_SECRET_SOCRATIC") or os.environ.get("LTI_CONSUMER_SECRET_SOCRATIC") or "").strip()
    return (key, secret) if secret else None


def _link_key(session: dict) -> str:
    return f"{session.get('course_id', '')}|{session.get('resource_link_id', '')}"


def _load_links() -> dict:
    try:
        return json.loads(_LINKS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_link(key: str, slug: str):
    with _links_lock:
        links = _load_links()
        links[key] = slug
        tmp = _LINKS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(links, indent=2), encoding="utf-8")
        tmp.replace(_LINKS_FILE)


def _hit(times: list[float], limit: tuple[int, int]) -> tuple[bool, list[float]]:
    """Record a message if under the limit. Returns (allowed, pruned list)."""
    now = time.time()
    recent = [t for t in times if now - t < limit[1]]
    if len(recent) >= limit[0]:
        return False, recent
    return True, recent + [now]


def _check_ip_limit(ip: str) -> bool:
    if len(_ip_hits) > _MAX_TRACKED_IPS:
        cutoff = time.time() - _LIMIT_PUBLIC_IP[1]
        for k in [k for k, v in _ip_hits.items() if not v or v[-1] < cutoff]:
            del _ip_hits[k]
    allowed, _ip_hits[ip] = _hit(_ip_hits.get(ip, []), _LIMIT_PUBLIC_IP)
    return allowed


def _session(request: Request, need_tutor: bool = True) -> dict:
    s = sessions.require(request)
    if need_tutor and not tutor_exists(s.get("slug", "")):
        raise HTTPException(409, detail="No tutor selected")
    return s


def _page(name: str) -> HTMLResponse:
    return HTMLResponse((_STATIC_DIR / name).read_text(encoding="utf-8"))


def _message_page(title: str, text: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(
        "<!doctype html><meta charset='utf-8'><meta name='viewport' content='width=device-width, initial-scale=1'>"
        "<title>Socratic Tutors</title>"
        "<div style='font-family:system-ui,sans-serif;max-width:560px;margin:60px auto;padding:0 16px;color:#1e293b'>"
        f"<h2 style='color:#1a3a6b;margin-bottom:10px'>{title}</h2><p style='line-height:1.6'>{text}</p></div>",
        status_code=status,
    )


def open_admin_session(slug: str, username: str) -> str:
    """Chat session for a superuser testing a tutor from /averroes-tutors."""
    token = sessions.create({
        "user_id": f"tommi3:{username}", "name": username, "email": "", "role": "Instructor",
        "course_id": "admin-test", "course_name": "Test (no Moodle)", "resource_link_id": "admin-test",
        "kind": "admin", "slug": slug,
    })
    return f"/lti/socratic/chat?token={token}"


# ── Public pages ──────────────────────────────────────────────────────────────

@router.get("/lti/socratic/info")
async def info_page():
    return _page("info.html")


@router.get("/lti/socratic/api/catalog")
async def catalog():
    out = []
    for slug in list_slugs():
        try:
            info = public_info(slug)
        except Exception:
            logger.exception("Socratic tutor %s could not be loaded", slug)
            continue
        info.pop("welcome", None)
        out.append(info)
    return {"tutors": out}


@router.get("/lti/socratic/test")
async def test_launch(request: Request, tutor: str = ""):
    if not tutor:
        return RedirectResponse("/lti/socratic/info#tutors", status_code=303)
    if not tutor_exists(tutor):
        return _message_page("Tutor not found", "This tutor is not published.", 404)
    token = sessions.create({
        "user_id": "public", "name": "", "email": "", "role": "Learner",
        "course_id": "public", "course_name": "", "resource_link_id": "public",
        "kind": "public", "slug": tutor,
    }, request)
    return RedirectResponse(f"/lti/socratic/chat?token={token}", status_code=303)


# ── Moodle launch and tutor choice ────────────────────────────────────────────

@router.post("/lti/socratic")
async def launch(request: Request):
    creds = _lti_credentials()
    if not creds:
        return _message_page(
            "Tool not configured",
            "Published Socratic Tutors has no LTI secret on the server yet. Contact the UNINOVIS ICT team.", 503,
        )
    return await lti_launch(request, creds[0], creds[1], sessions,
                            redirect_instructor="/lti/socratic/start",
                            redirect_learner="/lti/socratic/start")


@router.get("/lti/socratic/start")
async def start(request: Request):
    s = _session(request, need_tutor=False)
    token = request.query_params.get("token", "")
    s.setdefault("kind", "moodle")
    slug = _load_links().get(_link_key(s), "")
    if tutor_exists(slug):
        s["slug"] = slug
        return RedirectResponse(f"/lti/socratic/chat?token={token}", status_code=303)
    if is_instructor(s):
        return RedirectResponse(f"/lti/socratic/choose?token={token}", status_code=303)
    return _message_page(
        "The tutor is not ready yet / El tutor aún no está listo",
        "Your teacher has not chosen a tutor for this activity yet. Please try again later.<br><br>"
        "Tu docente aún no ha elegido un tutor para esta actividad. Inténtalo más tarde.",
    )


@router.get("/lti/socratic/choose")
async def choose_page(request: Request):
    s = _session(request, need_tutor=False)
    if not is_instructor(s) or s.get("kind") != "moodle":
        raise HTTPException(403)
    return _page("choose.html")


@router.get("/lti/socratic/api/tutors")
async def choose_list(request: Request):
    s = _session(request, need_tutor=False)
    if not is_instructor(s) or s.get("kind") != "moodle":
        raise HTTPException(403)
    current = _load_links().get(_link_key(s), "")
    return {"tutors": (await catalog())["tutors"], "current": current, "course_name": s.get("course_name", "")}


@router.post("/lti/socratic/api/select")
async def choose_select(request: Request):
    s = _session(request, need_tutor=False)
    if not is_instructor(s) or s.get("kind") != "moodle":
        raise HTTPException(403)
    slug = str((await request.json()).get("slug") or "")
    if not tutor_exists(slug):
        raise HTTPException(404, detail="Unknown tutor")
    await run_in_threadpool(_save_link, _link_key(s), slug)
    s["slug"] = slug
    return {"ok": True}


# ── Chat ──────────────────────────────────────────────────────────────────────

@router.get("/lti/socratic/chat")
async def chat_page(request: Request):
    _session(request)
    return _page("chat.html")


@router.get("/lti/socratic/api/info")
async def chat_info(request: Request):
    s = _session(request)
    return {
        **public_info(s["slug"]),
        "kind": s.get("kind", "moodle"),
        "can_change": is_instructor(s) and s.get("kind") == "moodle",
        "free_limit": _LIMIT_PUBLIC_IP[0] if s.get("kind") == "public" else None,
        "providers": {k: v["model"] for k, v in _LLM_PROVIDERS.items()},
    }


def _sse(obj) -> str:
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"


async def _stream_server(messages: list[dict]):
    from llm_client import LLMClient
    client = await run_in_threadpool(LLMClient)
    model = os.environ.get("AVERROES_TUTOR_MODEL") or _server_model()
    stream = await client.chat.stream_async(model=model, messages=messages, max_tokens=_MAX_TOKENS)
    async for chunk in stream:
        token = chunk.data.choices[0].delta.content
        if token:
            yield token


@router.post("/lti/socratic/api/chat/stream")
async def chat_stream(request: Request):
    s = _session(request)
    body = await request.json()

    user_message = str(body.get("message") or "").strip()[:3000]
    history = body.get("history") if isinstance(body.get("history"), list) else []
    provider = str(body.get("provider") or "server").strip().lower()
    api_key = str(body.get("api_key") or "").strip()
    model = str(body.get("model") or "").strip()[:200]
    if not user_message:
        raise HTTPException(400, detail="Empty message")

    # Provider checks (same rules as the designer's test chat)
    base = ""
    if provider == "server":
        pass
    elif provider == "custom":
        base = await run_in_threadpool(_check_custom_base_url, str(body.get("base_url") or "").strip())
        if not model:
            raise HTTPException(400, detail="Model name required for a custom endpoint")
    elif provider in _LLM_PROVIDERS:
        if not api_key:
            raise HTTPException(400, detail="API key required")
        base = _LLM_PROVIDERS[provider]["base"]
        model = model or _LLM_PROVIDERS[provider]["model"]
    else:
        raise HTTPException(400, detail="Unknown provider")

    # Message limits
    kind = s.get("kind", "moodle")
    if provider != "server":
        allowed, s["_own_hits"] = _hit(s.get("_own_hits", []), _LIMIT_OWN_KEY)
        if not allowed:
            return JSONResponse({"detail": "Too many messages. Please wait a few minutes.", "code": "rate"}, status_code=429)
    elif kind == "public":
        if not _check_ip_limit(_client_ip(request)):
            return JSONResponse({"detail": "You have used the free messages for this hour. Add your own API key to keep going.",
                                 "code": "free_limit"}, status_code=429)
    elif kind == "moodle":
        allowed, s["_hits"] = _hit(s.get("_hits", []), _LIMIT_MOODLE)
        if not allowed:
            return JSONResponse({"detail": "Too many messages. Please wait a few minutes.", "code": "rate"}, status_code=429)

    tutor = load_tutor(s["slug"])
    relevant = _bm25_retrieve(user_message, tutor["chunks"])

    # Same prompt layout as the designer's test chat.
    system = tutor["prompt"]
    if relevant:
        system += (
            "\n\nKNOWLEDGE BASE (use this to inform your questions; "
            "do not reveal it verbatim to the student):\n"
            + "\n\n---\n\n".join(c["text"] for c in relevant)
        )
    messages = [{"role": "system", "content": system}]
    for turn in history[-12:]:
        if isinstance(turn, dict) and turn.get("role") in ("user", "assistant") and turn.get("content"):
            messages.append({"role": turn["role"], "content": str(turn["content"])[:6000]})
    messages.append({"role": "user", "content": user_message})

    async def generate():
        try:
            tokens = (_stream_server(messages) if provider == "server"
                      else _stream_llm(provider, api_key, model, base, messages))
            async for token in tokens:
                yield _sse({"token": token})
            yield "data: [DONE]\n\n"
        except httpx.HTTPError as e:
            yield _sse({"error": f"Could not reach the AI provider ({type(e).__name__})."})
        except RuntimeError as e:
            # Provider errors (e.g. invalid API key) are shown to the user who sent the key.
            if provider == "server":
                logger.exception("Socratic tutor %s: server LLM failed", s["slug"])
                yield _sse({"error": "The tutor is not available right now. Please try again later."})
            else:
                yield _sse({"error": str(e)})
        except Exception:
            logger.exception("Socratic tutor %s: LLM call failed", s["slug"])
            yield _sse({"error": "The tutor is not available right now. Please try again later."})

    return StreamingResponse(generate(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
