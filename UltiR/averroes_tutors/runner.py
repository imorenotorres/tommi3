"""
Averroes Tutors: the superuser page where Socratic tutors designed with the
Averroes Designer are published. Students use them through the "Published
Socratic Tutors" LTI tool (UltiR/socratic/lti_provider.py).

Teachers design a tutor (online or with the downloadable designer) and send the
exported ZIP to a superuser, who inspects it and uploads it here, unchanged:

    <name>_canvas.zip
      canvas.json           tutor name, subject, language, ... (from the canvas)
      canvas_summary.txt
      system_prompt.txt     the tutor's behaviour, as tested in the designer
      knowledge_base/       course documents (.txt / .md / .pdf)

A package is data only: nothing in it is executed. It is unpacked to
UltiR/averroes_tutors/tutors/<slug>/ (gitignored, so course documents are not
committed to the repository).

Routes (tool access "averroes_designer", superuser by default):
  GET    /averroes-tutors                                 admin page
  GET    /averroes-tutors/api/tutors                      list tutors
  POST   /averroes-tutors/api/upload                      upload a designer ZIP
  DELETE /averroes-tutors/api/tutors/{slug}               remove a tutor
  POST   /averroes-tutors/api/tutors/{slug}/test-session  open the tutor (no message limit)

This module also provides the tutor data used by the LTI tool:
list_slugs(), load_tutor(), public_info().
"""

import json
import logging
import re
import shutil
import unicodedata
import uuid
import zipfile
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path, PurePosixPath

from fastapi import APIRouter, Depends, File, Form, HTTPException
from fastapi import UploadFile
from fastapi.responses import HTMLResponse
from starlette.concurrency import run_in_threadpool

from auth import require_session, tool_access_guard
# Same text extraction and chunking as the designer's test chat, so a tutor
# behaves in Moodle as it did when tested.
from UltiR.averroes_designer.designer import (
    _ALLOWED_EXT, _MAX_FILE_BYTES, _MAX_FILES, _chunk_text, _extract_text,
)

logger = logging.getLogger(__name__)

_APP_DIR    = Path(__file__).parent
_STATIC_DIR = _APP_DIR / "static"
_TUTORS_DIR = _APP_DIR / "tutors"
_TUTORS_DIR.mkdir(exist_ok=True)

_MAX_ZIP_BYTES     = 250 * 1024 * 1024   # 10 docs x 20 MB, compressed
_MAX_PROMPT_CHARS  = 60_000
_MAX_CANVAS_BYTES  = 1024 * 1024

_SLUG_RE   = re.compile(r"^[a-z0-9][a-z0-9_]{1,39}$")
_RESERVED  = {"api", "static", "test", "info"}

_LANG_WELCOME = {
    "en": "Hello! I'm {name}. What are you thinking about today?",
    "es": "¡Hola! Soy {name}. ¿Sobre qué estás pensando hoy?",
    "fr": "Bonjour ! Je suis {name}. À quoi réfléchis-tu aujourd'hui ?",
    "de": "Hallo! Ich bin {name}. Worüber denkst du heute nach?",
    "it": "Ciao! Sono {name}. A cosa stai pensando oggi?",
    "nl": "Hallo! Ik ben {name}. Waar denk je vandaag over na?",
    "fi": "Hei! Olen {name}. Mitä mietit tänään?",
    "lt": "Sveiki! Aš esu {name}. Apie ką šiandien galvoji?",
    "sq": "Përshëndetje! Unë jam {name}. Për çfarë po mendon sot?",
}

admin_router = APIRouter(
    tags=["averroes_tutors"],
    dependencies=[Depends(tool_access_guard("averroes_designer", ()))],
)


# ── Tutor data ────────────────────────────────────────────────────────────────

def make_slug(name: str) -> str:
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:40].strip("_")


def is_valid_slug(slug: str) -> bool:
    return bool(_SLUG_RE.match(slug or "")) and slug not in _RESERVED


def tutor_exists(slug: str) -> bool:
    return is_valid_slug(slug) and (_TUTORS_DIR / slug / "meta.json").exists()


def _tutor_dir(slug: str) -> Path:
    if not is_valid_slug(slug):
        raise HTTPException(404, detail="Unknown tutor")
    return _TUTORS_DIR / slug


_cache: dict[str, tuple[int, dict]] = {}


def load_tutor(slug: str) -> dict:
    """canvas, system prompt and knowledge-base chunks, cached until re-upload."""
    d = _tutor_dir(slug)
    meta_path = d / "meta.json"
    if not meta_path.exists():
        raise HTTPException(404, detail="Unknown tutor")
    mtime = meta_path.stat().st_mtime_ns
    cached = _cache.get(slug)
    if cached and cached[0] == mtime:
        return cached[1]
    chunks_path = d / "chunks.json"
    tutor = {
        "meta":   json.loads(meta_path.read_text(encoding="utf-8")),
        "canvas": json.loads((d / "canvas.json").read_text(encoding="utf-8")),
        "prompt": (d / "system_prompt.txt").read_text(encoding="utf-8"),
        "chunks": json.loads(chunks_path.read_text(encoding="utf-8")) if chunks_path.exists() else [],
    }
    _cache[slug] = (mtime, tutor)
    return tutor


def list_slugs() -> list[str]:
    return sorted(
        p.name for p in _TUTORS_DIR.iterdir()
        if p.is_dir() and is_valid_slug(p.name) and (p / "meta.json").exists()
    )


def public_info(slug: str) -> dict:
    t = load_tutor(slug)
    c = t["canvas"]
    lang = str(c.get("language") or "en")
    name = str(c.get("tutor_name") or slug)
    return {
        "slug": slug,
        "tutor_name": name,
        "subject": str(c.get("subject") or ""),
        "course_name": str(c.get("course_name") or ""),
        "institution": str(c.get("institution") or ""),
        "language": lang,
        "learning_objective": str(c.get("learning_objective") or ""),
        "welcome": _LANG_WELCOME.get(lang, _LANG_WELCOME["en"]).format(name=name),
    }


# ── Package import ────────────────────────────────────────────────────────────

def _read_member(zf: zipfile.ZipFile, info: zipfile.ZipInfo, limit: int) -> bytes:
    if info.file_size > limit:
        raise HTTPException(400, detail=f"{info.filename} is too large")
    with zf.open(info) as f:
        data = f.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(400, detail=f"{info.filename} is too large")
    return data


def _import_package(content: bytes, slug: str | None, replace: bool, uploaded_by: str) -> dict:
    """Validate a designer ZIP and install it. Blocking; call in a thread."""
    try:
        zf = zipfile.ZipFile(BytesIO(content))
    except zipfile.BadZipFile:
        raise HTTPException(400, detail="Not a valid ZIP file")

    with zf:
        files = [i for i in zf.infolist()
                 if not i.is_dir() and not i.filename.startswith("__MACOSX/")]
        # The package may have been re-zipped inside a folder: find canvas.json
        # at the shallowest level and treat its folder as the package root.
        canvases = [i for i in files if PurePosixPath(i.filename).name == "canvas.json"]
        if not canvases:
            raise HTTPException(400, detail="canvas.json not found. Upload the ZIP exported by the Averroes Designer.")
        root = str(PurePosixPath(min(canvases, key=lambda i: i.filename.count("/")).filename).parent)
        prefix = "" if root == "." else root + "/"
        by_name = {i.filename: i for i in files}

        try:
            canvas = json.loads(_read_member(zf, by_name[prefix + "canvas.json"], _MAX_CANVAS_BYTES).decode("utf-8-sig"))
        except (ValueError, UnicodeDecodeError):
            raise HTTPException(400, detail="canvas.json is not valid JSON")
        if not isinstance(canvas, dict) or not str(canvas.get("tutor_name") or "").strip():
            raise HTTPException(400, detail="canvas.json has no tutor name")

        prompt_info = by_name.get(prefix + "system_prompt.txt")
        if not prompt_info:
            raise HTTPException(400, detail="system_prompt.txt not found in the ZIP")
        try:
            prompt = _read_member(zf, prompt_info, _MAX_PROMPT_CHARS * 4).decode("utf-8-sig").strip()
        except UnicodeDecodeError:
            raise HTTPException(400, detail="system_prompt.txt is not UTF-8 text")
        if not prompt:
            raise HTTPException(400, detail="system_prompt.txt is empty")
        if len(prompt) > _MAX_PROMPT_CHARS:
            raise HTTPException(400, detail="system_prompt.txt is too long")

        summary_info = by_name.get(prefix + "canvas_summary.txt")
        summary = _read_member(zf, summary_info, _MAX_CANVAS_BYTES) if summary_info else b""

        kb_prefix = prefix + "knowledge_base/"
        docs: dict[str, bytes] = {}
        ignored: list[str] = []
        for info in files:
            if not info.filename.startswith(kb_prefix):
                continue
            # Only the file name is used, never the path inside the ZIP.
            name = re.sub(r"[^\w.\-]", "_", PurePosixPath(info.filename).name)
            if not name or name.startswith(".") or Path(name).suffix.lower() not in _ALLOWED_EXT:
                ignored.append(info.filename)
                continue
            if len(docs) >= _MAX_FILES:
                raise HTTPException(400, detail=f"More than {_MAX_FILES} knowledge-base documents")
            docs[name] = _read_member(zf, info, _MAX_FILE_BYTES)

    slug = slug or make_slug(str(canvas["tutor_name"]))
    if not is_valid_slug(slug):
        raise HTTPException(400, detail="Choose a tutor ID of 2-40 characters: lowercase letters, digits and _, starting with a letter or digit")
    target = _TUTORS_DIR / slug
    if target.exists() and not replace:
        raise HTTPException(409, detail=f"A tutor with ID '{slug}' already exists. Tick 'Replace' to update it.")

    # Build the new version next to the old one, then swap it in.
    tmp = _TUTORS_DIR / f".tmp_{uuid.uuid4().hex}"
    try:
        kb = tmp / "knowledge_base"
        kb.mkdir(parents=True)
        (tmp / "canvas.json").write_text(json.dumps(canvas, indent=2, ensure_ascii=False), encoding="utf-8")
        (tmp / "system_prompt.txt").write_text(prompt, encoding="utf-8")
        if summary:
            (tmp / "canvas_summary.txt").write_bytes(summary)
        chunks: list[dict] = []
        for name, data in sorted(docs.items()):
            (kb / name).write_bytes(data)
            text = _extract_text(kb / name)
            if text.strip():
                chunks.extend(_chunk_text(text, name))
        (tmp / "chunks.json").write_text(json.dumps(chunks, ensure_ascii=False), encoding="utf-8")
        (tmp / "meta.json").write_text(json.dumps({
            "slug": slug,
            "uploaded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "uploaded_by": uploaded_by,
            "documents": sorted(docs),
        }, indent=2, ensure_ascii=False), encoding="utf-8")

        old = None
        if target.exists():
            old = _TUTORS_DIR / f".old_{uuid.uuid4().hex}"
            target.rename(old)
        tmp.rename(target)
        if old:
            shutil.rmtree(old, ignore_errors=True)
    finally:
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)

    _cache.pop(slug, None)
    return {"slug": slug, "documents": sorted(docs), "chunks": len(chunks), "ignored": ignored}


# ── Admin routes ──────────────────────────────────────────────────────────────

@admin_router.get("/averroes-tutors")
async def admin_page():
    return HTMLResponse((_STATIC_DIR / "admin.html").read_text(encoding="utf-8"))


@admin_router.get("/averroes-tutors/api/tutors")
async def admin_list():
    out = []
    for slug in list_slugs():
        try:
            info = public_info(slug)
            meta = load_tutor(slug)["meta"]
        except Exception:
            logger.exception("Averroes tutor %s could not be loaded", slug)
            continue
        out.append({
            **info,
            "uploaded_at": meta.get("uploaded_at", ""),
            "uploaded_by": meta.get("uploaded_by", ""),
            "documents": meta.get("documents", []),
        })
    return {"tutors": out}


@admin_router.post("/averroes-tutors/api/upload")
async def admin_upload(
    file: UploadFile = File(...),
    slug: str = Form(""),
    replace: bool = Form(False),
    session: dict = Depends(require_session),
):
    content = await file.read(_MAX_ZIP_BYTES + 1)
    if len(content) > _MAX_ZIP_BYTES:
        raise HTTPException(400, detail="ZIP is too large")
    result = await run_in_threadpool(
        _import_package, content, slug.strip().lower() or None, replace, session.get("username", ""),
    )
    return {"ok": True, **result}


@admin_router.delete("/averroes-tutors/api/tutors/{slug}")
async def admin_delete(slug: str):
    d = _tutor_dir(slug)
    if not d.exists():
        raise HTTPException(404, detail="Unknown tutor")
    trash = _TUTORS_DIR / f".old_{uuid.uuid4().hex}"
    d.rename(trash)
    shutil.rmtree(trash, ignore_errors=True)
    _cache.pop(slug, None)
    return {"ok": True}


@admin_router.post("/averroes-tutors/api/tutors/{slug}/test-session")
async def admin_test_session(slug: str, session: dict = Depends(require_session)):
    from UltiR.socratic.lti_provider import open_admin_session
    load_tutor(slug)  # 404 if missing
    return {"url": open_admin_session(slug, session.get("username", ""))}
