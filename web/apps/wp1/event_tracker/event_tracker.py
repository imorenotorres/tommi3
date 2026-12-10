"""
UNINOVIS Event Tracker — shared calendar of UNINOVIS events, synced with the
Agora Event Catalogue API (https://uninovis.widening.eu/catalogue-api/v2/).

Catalogue token is read from the CATALOGUE_API_TOKEN environment variable
(or web/.env).  Catalogue events are cached locally and updated on demand
via POST /api/catalogue/sync.
"""

import ast
import csv
import io
import json
import os
import re
import secrets
import uuid
from datetime import datetime, timedelta

import httpx
from dotenv import dotenv_values
from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile, File
from fastapi.responses import FileResponse, StreamingResponse, Response
from pydantic import BaseModel, field_validator
from typing import Optional

STATIC_DIR  = os.path.join(os.path.dirname(__file__), "static")
DATA_PATH   = os.path.join(os.path.dirname(__file__), "data.json")
DIRECTORY_DATA_PATH = os.path.join(os.path.dirname(__file__), "..", "directory", "data.json")
ENV_PATH    = os.path.join(os.path.dirname(__file__), "..", "..", "..", ".env")

# Tool Visibility is enforced on the server for every /api/ route (see auth.tool_access_guard).
from auth import tool_access_guard as _tool_access_guard

router = APIRouter(prefix="/event-tracker", tags=["event_tracker"], dependencies=[Depends(_tool_access_guard("event_tracker", ("/api/feed/ical",)))])

# ---------------------------------------------------------------------------
# Catalogue API config
# ---------------------------------------------------------------------------

CATALOGUE_API_BASE = "https://uninovis.widening.eu/catalogue-api/v2"
CATALOGUE_MODEL    = "alliance_catalogue_app.eventcatalogue"

def _catalogue_token() -> str:
    token = os.getenv("DIRECTORY_API_TOKEN", "")
    if not token:
        env = dotenv_values(ENV_PATH)
        token = env.get("DIRECTORY_API_TOKEN", "")
    return token
#same token as for the directory

# University name → internal code
_UNI_NAME_TO_CODE = {
    "KAUNO KOLEGIJA":                                           "KK",
    "UNIVERSIDAD DE MÁLAGA":                                    "UMA",
    "UNIVERSITE PARIS 13":                                      "USPN",
    "TAMPEREEN AMMATTIKORKEAKOULU OY":                          "TAMK",
    "THE HAGUE UNIVERSITY OF APPLIED SCIENCES":                 "THUAS",
    "UNIVERSITA DEGLI STUDI DELLA CAMPANIA LUIGI VANVITELLI":   "UDCLV",
    "TECHNISCHE HOCHSCHULE WUERZBURG-SCHWEINFURT":              "THWS",
    "UNIVERSITETI I TIRANËS":                                   "UT",
}

# Each university's local IANA zone. Event times are stored as the wall-clock
# time typed into the form plus one of these zones, so 09:00 stays 09:00 local
# on both sides of a DST change.
UNI_TIMEZONES = {
    "KK":    "Europe/Vilnius",
    "UMA":   "Europe/Madrid",
    "USPN":  "Europe/Paris",
    "TAMK":  "Europe/Helsinki",
    "THUAS": "Europe/Amsterdam",
    "UDCLV": "Europe/Rome",
    "UT":    "Europe/Tirane",
    "THWS":  "Europe/Berlin",
}
DEFAULT_TIMEZONE = "Europe/Madrid"

# Agora event type → our category
_EVENT_TYPE_MAP = {
    "Blended Intensive Programme": "BIP",
    "Conference":    "Conference",
    "Hackathon":     "Hackathon",
    "Staff Week":    "Staff Week",
    "Summer School": "Summer School",
    "Workshop":      "Workshop",
}


# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------

from auth import (
    get_session, require_login as _require_auth, require_editor as _require_editor,
    can_edit as _can_edit_check, user_roles as _user_roles, list_users as _list_users,
)

# Project Management hooks: every new internal event gets its follow-up tasks
# (missing information, WP review). The hooks never raise, so a problem on the
# task side cannot stop an event from being saved.
from apps.wp1.project_management import project_management as _pm


def _can_modify_event(session: dict, ev: dict) -> bool:
    """Only the event's creator (or a superuser) may edit/delete a shared event.
    Catalogue-synced events are never editable, regardless of role."""
    if ev.get("source") == "catalogue":
        return False
    if "superuser" in _user_roles(session):
        return True
    return ev.get("created_by") == session["username"]


# ---------------------------------------------------------------------------
# Data I/O
# ---------------------------------------------------------------------------

DEFAULT_DATA = {
    "events": [],
    "catalogue_events": [],
    "catalogue_last_sync": None,
    "categories": [
        # Internal categories — keep in sync with INTERNAL_CATS in static/index.html.
        "WP1", "WP2", "WP3", "WP4", "WP5", "BoP", "ExecCouncil",
        "TB", "Management Committee", "Coordinators' Meeting",
        "Kick off meeting", "General Assembly", "Holidays", "Other internal events",
        # Catalogue (Agora) categories — keep in sync with EXTERNAL_CATEGORIES.
        "BIP", "Hackathon", "Conference", "Staff Week", "Summer School",
        "Workshop", "Other public events", "Innovation Camp", "International Week",
    ],
    "universities": ["KK", "UMA", "USPN", "TAMK", "THUAS", "UDCLV", "UT", "THWS"],
}


def _zone_for_event(ev: dict) -> str:
    unis = ev.get("universities") or ([ev["university"]] if ev.get("university") else [])
    return UNI_TIMEZONES.get(unis[0], DEFAULT_TIMEZONE) if unis else DEFAULT_TIMEZONE


def _normalize_timezones(data: dict) -> bool:
    """Replace fixed-offset labels with real zones; returns True if anything changed.

    Older events (and imports) were stored as "CEST"/"CET", a fixed UTC+2/+1
    that ignores DST, so a 09:00 CEST event showed as 08:00 after the switch to
    winter time. Their wall-clock time is kept and the label becomes the zone
    of the event's university. Catalogue times come from Agora (Odoo) in UTC.
    """
    changed = False
    for ev in data.get("catalogue_events", []):
        if ev.get("timezone") != "UTC":
            ev["timezone"] = "UTC"
            changed = True
    for ev in data.get("events", []):
        tz = ev.get("timezone") or ""
        if ev.get("source") == "catalogue":
            new_tz = "UTC"
        elif "/" in tz or tz in ("UTC", "GMT"):
            continue
        else:
            new_tz = _zone_for_event(ev)
        if tz != new_tz:
            ev["timezone"] = new_tz
            changed = True
    return changed


def load_data():
    if not os.path.exists(DATA_PATH):
        save_data(DEFAULT_DATA.copy())
        return DEFAULT_DATA.copy()
    with open(DATA_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)
    changed = _normalize_timezones(data)
    # Categories added to the app after a data file was created would otherwise
    # be offered in the form but refused on save/import as "unknown category".
    missing = [c for c in DEFAULT_DATA["categories"] if c not in data.setdefault("categories", [])]
    if missing:
        data["categories"].extend(missing)
        changed = True
    if changed:
        save_data(data)
    return data


def save_data(data: dict):
    _normalize_timezones(data)
    with open(DATA_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def load_directory():
    """Groups/subgroups + users view for the event participant picker,
    built from the Directory app's units, people, and memberships (choosing
    a unit/subunit here brings in everyone who belongs to it). Degrades to
    empty if that app's data file isn't there, rather than failing every
    page load.

    "Groups" are top-level units; "subgroups" are every unit nested under a
    top-level one, at any depth, flattened into one list — the event picker's
    own UI only shows one level of subgroups per group, so a deeper WP >
    subunit > sub-subunit chain is presented flat rather than re-nested.
    """
    if not os.path.exists(DIRECTORY_DATA_PATH):
        return {"groups": [], "users": []}
    with open(DIRECTORY_DATA_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)

    units = data.get("units", [])
    people = data.get("people", [])
    memberships = data.get("memberships", [])
    units_by_id = {u["id"]: u for u in units}

    children: dict = {}
    for u in units:
        pid = u.get("parent_id")
        if pid is not None and pid in units_by_id:
            children.setdefault(pid, []).append(u["id"])

    def descendants(uid):
        """Every unit nested under uid, at any depth (not including uid)."""
        out = []
        for cid in children.get(uid, []):
            out.append(cid)
            out.extend(descendants(cid))
        return out

    def top_level_id(uid):
        """Walk up parent_id links to the root of uid's unit tree."""
        u = units_by_id.get(uid)
        seen = set()
        while u and u.get("parent_id") in units_by_id and u["id"] not in seen:
            seen.add(u["id"])
            u = units_by_id[u["parent_id"]]
        return u["id"] if u else uid

    roots = [u["id"] for u in units if u.get("parent_id") not in units_by_id]
    groups = [
        {
            "id": str(rid),
            "name": units_by_id[rid]["name"],
            "subgroups": [
                {"id": str(did), "name": units_by_id[did]["name"]}
                for did in descendants(rid)
            ],
        }
        for rid in roots
    ]

    # person_id -> set of unit ids they're a direct member of
    memberships_by_person: dict = {}
    for m in memberships:
        if m.get("unit_id") is not None:
            memberships_by_person.setdefault(m["person_id"], set()).add(m["unit_id"])

    users = [
        {
            "id": str(p["id"]),
            "first_name": p.get("first_name", ""),
            "family_name": p.get("family_name", ""),
            "email": p.get("email", ""),
            "university": p.get("university", ""),
            # Selecting a top-level group also picks up members of its
            # subgroups, so "groups" carries the root of every unit this
            # person belongs to (directly or via a subunit).
            "groups": sorted({str(top_level_id(uid)) for uid in memberships_by_person.get(p["id"], set())}),
            # Selecting a specific subgroup should only match people
            # directly in that unit, so "subgroups" is their direct
            # memberships as-is.
            "subgroups": sorted(str(uid) for uid in memberships_by_person.get(p["id"], set())),
        }
        for p in people
    ]
    return {"groups": groups, "users": users}


# ---------------------------------------------------------------------------
# Recurrence helpers
# ---------------------------------------------------------------------------

def _nth_weekday_of_month(year, month, weekday, nth):
    from calendar import monthrange
    if nth == -1:
        last_day = monthrange(year, month)[1]
        d = datetime(year, month, last_day)
        while d.weekday() != weekday:
            d -= timedelta(days=1)
        return d
    d = datetime(year, month, 1)
    count = 0
    while d.month == month:
        if d.weekday() == weekday:
            count += 1
            if count == nth:
                return d
        d += timedelta(days=1)
    return None


def generate_occurrences(rule, start_dt, end_dt, until_dt):
    dates = []
    rtype = rule.get("type", "weekly")
    weekday = rule.get("weekday", 0)

    if rtype in ("weekly", "biweekly"):
        interval = 7 if rtype == "weekly" else 14
        d = start_dt
        while d.weekday() != weekday:
            d += timedelta(days=1)
        while d <= until_dt:
            dates.append(d)
            d += timedelta(days=interval)
    elif rtype == "monthly_nth":
        nth = rule.get("nth", 1)
        d = start_dt
        year, month = d.year, d.month
        while True:
            occ = _nth_weekday_of_month(year, month, weekday, nth)
            if occ and occ >= start_dt and occ <= until_dt:
                dates.append(occ)
            month += 1
            if month > 12:
                month = 1
                year += 1
            if datetime(year, month, 1) > until_dt:
                break
    return dates


# ---------------------------------------------------------------------------
# Catalogue helpers
# ---------------------------------------------------------------------------

def _parse_agora_field(raw_value):
    """Parse Agora string-serialised Python dict/list, or return None for 'False'/'[]'."""
    if not raw_value or raw_value == "False" or raw_value == "[]":
        return None
    if isinstance(raw_value, (list, dict)):
        return raw_value
    try:
        return ast.literal_eval(str(raw_value))
    except Exception:
        return None


def _agora_date(value) -> str:
    """Convert Agora datetime string "2026-10-22 06:00:00" to ISO "2026-10-22T06:00:00"."""
    if not value or value == "False":
        return ""
    try:
        return str(value).replace(" ", "T")
    except Exception:
        return ""


def _extract_unis(raw_partners) -> list[str]:
    """Return list of internal university codes from Agora x_partners field."""
    parsed = _parse_agora_field(raw_partners)
    if not parsed:
        return []
    if isinstance(parsed, dict):
        parsed = [parsed]
    codes = []
    for p in parsed:
        name = p.get("name", "").strip().upper()
        code = _UNI_NAME_TO_CODE.get(name)
        if code:
            codes.append(code)
        else:
            # Unknown university — use a short derived code
            short = re.sub(r'[^A-Z]', '', name)[:5]
            if short and short not in codes:
                codes.append(short)
    return codes


def _extract_event_type(raw_event_type) -> str:
    parsed = _parse_agora_field(raw_event_type)
    if not parsed:
        return "Other public events"
    name = parsed.get("name", "") if isinstance(parsed, dict) else ""
    return _EVENT_TYPE_MAP.get(name, "Other public events")


def _html_to_plain(html: str) -> str:
    """Strip HTML tags for plain text description preview."""
    if not html or html == "False":
        return ""
    # Drop <script>/<style> blocks (tags + content) first, so embedded JS/CSS
    # is discarded rather than leaking through as visible text once the
    # surrounding tags are stripped below.
    html = re.sub(r'<(script|style)\b[^>]*>.*?</\1>', ' ', html, flags=re.IGNORECASE | re.DOTALL)
    return re.sub(r'<[^>]+>', ' ', html).replace('&nbsp;', ' ').strip()


def _agora_item_to_event(item: dict) -> dict:
    """Convert one Agora catalogue item to our event format."""
    fields = item.get("fields", {})
    catalogue_id = item.get("id")
    name = fields.get("name") or fields.get("display_name") or "(Untitled)"
    category = _extract_event_type(fields.get("x_event_type"))
    unis = _extract_unis(fields.get("x_partners"))
    description_html = fields.get("x_description", "")
    if not description_html or description_html == "False":
        description_html = ""
    reg_link = fields.get("x_link", "")
    if not reg_link or reg_link == "False":
        reg_link = ""
    image = fields.get("x_image", "")
    if not image or image == "False":
        image = ""

    # BIP component dates: virtual (mandatory-ish) + physical + posterior (optional)
    virt_start = _agora_date(fields.get("x_virtualcomponentdatestart"))
    virt_end   = _agora_date(fields.get("x_virtualcomponentdateend"))
    phys_start = _agora_date(fields.get("x_physicaldatebipstart"))
    phys_end   = _agora_date(fields.get("x_physicaldatebipend"))
    post_start = _agora_date(fields.get("x_posteriorcomponentstart"))
    post_end   = _agora_date(fields.get("x_posteriorcomponentend"))

    component_starts = [d for d in (virt_start, phys_start, post_start) if d]
    component_ends = [d for d in (virt_end, phys_end, post_end) if d]
    if component_starts or component_ends:
        # BIP component fields take priority over x_date/x_end_date
        start = min(component_starts) if component_starts else None
        end = max(component_ends) if component_ends else start
    else:
        start = _agora_date(fields.get("x_date"))
        end   = _agora_date(fields.get("x_end_date"))

    # Discrete date ranges the event actually occupies (so the calendar can
    # highlight just those days instead of filling the gap between components).
    date_segments = []
    if virt_start:
        date_segments.append({"start": virt_start, "end": virt_end or virt_start, "label": "Virtual component"})
    if phys_start:
        date_segments.append({"start": phys_start, "end": phys_end or phys_start, "label": "Physical component"})
    if post_start:
        date_segments.append({"start": post_start, "end": post_end or post_start, "label": "Posterior component"})
    if not date_segments and start:
        date_segments.append({"start": start, "end": end or start, "label": ""})

    # Determine if physical or virtual (BIPs have both components)
    if phys_start and virt_start:
        event_type = "Physical"  # main event is physical; virtual component noted in description
    elif virt_start:
        event_type = "Virtual"
    else:
        event_type = "Physical"

    place = ""
    meeting_url = ""

    return {
        "id": f"cat{catalogue_id}",
        "catalogue_id": catalogue_id,
        "source": "catalogue",
        "name": name,
        "description": _html_to_plain(description_html),
        "category": category,
        "categories": [category] if category else [],
        "university": unis[0] if unis else "",
        "universities": unis,
        "uninovis_groups": [],
        "event_type": event_type,
        "place": place,
        "meeting_url": meeting_url,
        "timezone": "UTC",  # Agora (Odoo) returns datetimes in UTC
        "start_date": start,
        "end_date": end if end else start,
        "date_segments": date_segments,
        "registration_link": reg_link,
        "image": image,
        "visibility": "shared",
        "date_tbc": not bool(start),
        "date_tbc_label": "" if start else "TBC",
        "participants": [],
        "participant_groups": [],
        "series_id": "",
        "created_by": "agora_catalogue",
        # Extra Agora-specific info
        "x_virtual_start": virt_start,
        "x_virtual_end":   virt_end,
        "x_physical_start": phys_start,
        "x_physical_end":   phys_end,
        "x_posterior_start": post_start,
        "x_posterior_end":   post_end,
        "x_programme": fields.get("x_programme", ""),
        "x_target_group": _parse_agora_field(fields.get("x_target_group")),
        "x_number_of_participants": fields.get("x_numberofparticipants", "0"),
    }


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@router.get("/")
def index():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"), headers={"Cache-Control": "no-store"})


@router.get("/api/auth-check")
def auth_check(session: dict = Depends(_require_auth)):
    can_edit = _can_edit_check(session)
    return {
        "username": session["username"],
        "role": session["role"],
        "roles": session.get("roles", [session["role"]]),
        "can_edit": can_edit,
    }


@router.get("/api/events")
def get_events(session: dict = Depends(_require_auth)):
    """Return shared events + cached catalogue events."""
    data = load_data()
    catalogue = data.get("catalogue_events", [])
    catalogue_ids = {ev["id"] for ev in catalogue}
    # Guard against any stray internal event that duplicates a catalogue id
    # (e.g. from data created before the import/export hardening below).
    shared = [
        ev for ev in data["events"]
        if ev.get("visibility", "shared") == "shared" and ev["id"] not in catalogue_ids
    ]
    return shared + catalogue


@router.get("/api/config")
def get_config(session: dict = Depends(_require_auth)):
    data = load_data()
    return {
        "categories": data["categories"],
        "universities": data.get("universities", []),
        "university_timezones": UNI_TIMEZONES,
    }


@router.get("/api/directory")
def get_directory(session: dict = Depends(_require_auth)):
    directory = load_directory()
    groups = [{"id": g["id"], "name": g["name"], "subgroups": g.get("subgroups", [])} for g in directory.get("groups", [])]
    users = [
        {
            "id": u["id"],
            "first_name": u["first_name"],
            "family_name": u["family_name"],
            "email": u["email"],
            "university": u.get("university", ""),
            "groups": u.get("groups", []),
            "subgroups": u.get("subgroups", []),
        }
        for u in directory.get("users", [])
    ]
    return {"groups": groups, "users": users}


# ---------------------------------------------------------------------------
# Catalogue sync
# ---------------------------------------------------------------------------

@router.get("/api/catalogue/status")
def catalogue_status(session: dict = Depends(_require_auth)):
    """Return last sync time and count of cached catalogue events."""
    data = load_data()
    return {
        "last_sync": data.get("catalogue_last_sync"),
        "count": len(data.get("catalogue_events", [])),
        "token_configured": bool(_catalogue_token()),
    }


@router.post("/api/catalogue/sync")
async def catalogue_sync(session: dict = Depends(_require_editor)):
    """Fetch all events from the Agora catalogue API and cache them locally."""
    token = _catalogue_token()
    if not token:
        raise HTTPException(400, "CATALOGUE_API_TOKEN is not configured in web/.env")

    url = f"{CATALOGUE_API_BASE}/{CATALOGUE_MODEL}"
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(url, headers={"Authorization": f"Bearer {token}"})
    except Exception as e:
        raise HTTPException(502, f"Could not reach Agora API: {e}")

    if resp.status_code == 401:
        raise HTTPException(401, "Agora API returned 401 — the token may be expired. Generate a new token at uninovis.widening.eu and update CATALOGUE_API_TOKEN in web/.env")
    if resp.status_code != 200:
        raise HTTPException(502, f"Agora API returned {resp.status_code}: {resp.text[:200]}")

    payload = resp.json()
    items = payload.get("items", [])

    # Only import validated events
    validated = [i for i in items if str(i.get("fields", {}).get("validated", "")).lower() == "true"]

    converted = [_agora_item_to_event(i) for i in validated]

    data = load_data()
    data["catalogue_events"] = converted
    data["catalogue_last_sync"] = datetime.utcnow().isoformat() + "Z"
    save_data(data)

    return {
        "ok": True,
        "synced": len(converted),
        "total_in_api": len(items),
        "last_sync": data["catalogue_last_sync"],
    }


# ---------------------------------------------------------------------------
# Event CRUD
# ---------------------------------------------------------------------------

class EventBody(BaseModel):
    name: str
    description: str = ""
    category: str = ""
    categories: list[str] = []
    university: str = ""
    universities: list[str] = []
    # Directory unit ids (top-level units and subunits). Older events carry a
    # single unit name in `uninovis_group` instead; it is dropped on the next save.
    uninovis_groups: list[str] = []
    main_organiser: str = ""
    main_contact: str = ""  # Directory person id
    relevant_deliverable: str = ""
    partner_confirmation_deadline: str = ""  # YYYY-MM-DD
    expected_participants: dict[str, int] = {}  # university code -> expected count
    goals_outcomes: str = ""
    detailed_programme: str = ""
    practical_information: str = ""
    registration_documents: str = ""
    external_participants: str = ""
    event_type: str = "Physical"
    place: str = ""
    meeting_url: str = ""
    timezone: str = ""  # blank → the first university's zone (see _normalize_timezones)
    start_date: str = ""
    end_date: str = ""
    registration_link: str = ""
    image: str = ""
    participants: list[str] = []
    participant_groups: list[str] = []
    date_tbc: bool = False
    date_tbc_label: str = ""
    all_day: bool = False
    recurrence: Optional[dict] = None
    series_id: Optional[str] = None
    virtual_pre_name: str = ""
    virtual_pre_start: str = ""
    virtual_pre_end: str = ""
    virtual_pre_url: str = ""
    virtual_post_name: str = ""
    virtual_post_start: str = ""
    virtual_post_end: str = ""
    virtual_post_url: str = ""

    @field_validator("meeting_url", "registration_link", "virtual_pre_url", "virtual_post_url")
    @classmethod
    def _validate_url(cls, v):
        if v and not v.lower().startswith(("http://", "https://")):
            raise ValueError("URL must start with http:// or https://")
        return v


# Free-text event details shared by the form, the API and JSON/TSV import.
EXTRA_TEXT_FIELDS = (
    "main_organiser", "relevant_deliverable", "partner_confirmation_deadline",
    "goals_outcomes", "detailed_programme", "practical_information",
    "registration_documents", "external_participants",
)


def _extra_fields(body: EventBody) -> dict:
    """The planning fields every manual event carries, as stored on the event."""
    out = {k: getattr(body, k).strip() for k in EXTRA_TEXT_FIELDS}
    out["uninovis_groups"] = [g for g in body.uninovis_groups if g]
    out["main_contact"] = body.main_contact
    out["expected_participants"] = {u: n for u, n in body.expected_participants.items() if n}
    return out


def _apply_extra_fields(ev: dict, body: EventBody):
    ev.update(_extra_fields(body))
    ev.pop("uninovis_group", None)  # superseded by uninovis_groups


def _build_event(body: EventBody, start_date: str, end_date: str, series_id: str, username: str) -> dict:
    unis = body.universities if body.universities else ([body.university] if body.university else [])
    cats = body.categories if body.categories else ([body.category] if body.category else [])
    return {
        "id": "evt" + str(uuid.uuid4())[:8],
        "name": body.name,
        "description": body.description,
        "category": cats[0] if cats else "",
        "categories": cats,
        "university": unis[0] if unis else "",
        "universities": unis,
        **_extra_fields(body),
        "event_type": body.event_type,
        "place": body.place,
        "meeting_url": body.meeting_url,
        "timezone": body.timezone,
        "start_date": start_date,
        "end_date": end_date,
        "registration_link": body.registration_link,
        "image": body.image,
        "visibility": "shared",
        "date_tbc": body.date_tbc,
        "date_tbc_label": body.date_tbc_label,
        "all_day": body.all_day,
        "participants": body.participants,
        "participant_groups": body.participant_groups,
        "series_id": series_id,
        "created_by": username,
    }


def _build_virtual_components(body: EventBody, parent_id: str, username: str) -> list:
    components = []
    unis = body.universities if body.universities else ([body.university] if body.university else [])
    cats = body.categories if body.categories else ([body.category] if body.category else [])
    if body.virtual_pre_name and body.virtual_pre_start:
        components.append({
            "id": "evt" + str(uuid.uuid4())[:8],
            "name": body.virtual_pre_name,
            "description": f"Virtual component (before {body.name})",
            "category": cats[0] if cats else "",
            "categories": cats,
            "university": unis[0] if unis else "",
            "universities": unis,
            "event_type": "Virtual",
            "place": "",
            "meeting_url": body.virtual_pre_url,
            "timezone": body.timezone,
            "start_date": body.virtual_pre_start,
            "end_date": body.virtual_pre_end or body.virtual_pre_start,
            "registration_link": body.registration_link,
            "image": "",
            "visibility": "shared",
            "date_tbc": False,
            "date_tbc_label": "",
            "participants": body.participants,
            "participant_groups": body.participant_groups,
            "series_id": "",
            "created_by": username,
            "linked_event": parent_id,
            "component_type": "pre",
        })
    if body.virtual_post_name and body.virtual_post_start:
        components.append({
            "id": "evt" + str(uuid.uuid4())[:8],
            "name": body.virtual_post_name,
            "description": f"Virtual component (after {body.name})",
            "category": cats[0] if cats else "",
            "categories": cats,
            "university": unis[0] if unis else "",
            "universities": unis,
            "event_type": "Virtual",
            "place": "",
            "meeting_url": body.virtual_post_url,
            "timezone": body.timezone,
            "start_date": body.virtual_post_start,
            "end_date": body.virtual_post_end or body.virtual_post_start,
            "registration_link": body.registration_link,
            "image": "",
            "visibility": "shared",
            "date_tbc": False,
            "date_tbc_label": "",
            "participants": body.participants,
            "participant_groups": body.participant_groups,
            "series_id": "",
            "created_by": username,
            "linked_event": parent_id,
            "component_type": "post",
        })
    return components


EXTERNAL_CATEGORIES = {
    "BIP", "Hackathon", "Conference", "Staff Week", "Summer School",
    "Workshop", "Other public events", "Innovation Camp", "International Week",
}


def _validate_event(body: EventBody, data: dict):
    cats = body.categories if body.categories else ([body.category] if body.category else [])
    if not cats:
        raise HTTPException(400, "At least one category is required")
    for c in cats:
        if c not in data["categories"]:
            raise HTTPException(400, f"Unknown category: {c}")
        if c in EXTERNAL_CATEGORIES:
            raise HTTPException(400, f"'{c}' is reserved for catalogue-synced events and cannot be used for manually created events")
    unis = body.universities if body.universities else ([body.university] if body.university else [])
    unis = [u for u in unis if u and u.strip()]
    if not unis:
        raise HTTPException(400, "At least one organizing university is required")
    for u in unis:
        if u not in data["universities"]:
            raise HTTPException(400, f"Unknown university: {u}")
    if body.event_type not in ("Virtual", "Physical"):
        raise HTTPException(400, "event_type must be 'Virtual' or 'Physical'")
    if not body.date_tbc and (not body.start_date or not body.end_date):
        raise HTTPException(400, "Start and end dates are required unless date_tbc is true")
    if body.partner_confirmation_deadline:
        try:
            datetime.strptime(body.partner_confirmation_deadline, "%Y-%m-%d")
        except ValueError:
            raise HTTPException(400, "Deadline for partners to confirm participation must be a date (YYYY-MM-DD)")
    for u, n in body.expected_participants.items():
        if u not in data["universities"]:
            raise HTTPException(400, f"Expected participants: unknown university {u}")
        if n < 0:
            raise HTTPException(400, f"Expected participants for {u} cannot be negative")


def _store_event(ev: dict, username: str):
    data = load_data()
    data["events"].append(ev)
    save_data(data)


@router.post("/api/events")
def create_event(body: EventBody, session: dict = Depends(_require_editor)):
    data = load_data()
    _validate_event(body, data)

    recurrence = body.recurrence
    if recurrence and recurrence.get("type"):
        series_id = "ser" + str(uuid.uuid4())[:8]
        start_dt = datetime.fromisoformat(body.start_date)
        end_dt = datetime.fromisoformat(body.end_date)
        duration = end_dt - start_dt
        until_str = recurrence.get("until", "")
        if not until_str:
            raise HTTPException(400, "Recurrence requires an 'until' date")
        until_dt = datetime.fromisoformat(until_str)
        occurrences = generate_occurrences(recurrence, start_dt, end_dt, until_dt)
        if not occurrences:
            raise HTTPException(400, "No occurrences generated for the given rule")

        created = []
        for occ_start in occurrences:
            occ_start = occ_start.replace(hour=start_dt.hour, minute=start_dt.minute, second=0)
            occ_end = occ_start + duration
            ev = _build_event(body, occ_start.isoformat(), occ_end.isoformat(), series_id, session["username"])
            created.append(ev)

        for ev in created:
            data["events"].append(ev)
        save_data(data)
        # One set of tasks for the whole series, not one per occurrence.
        tasks_created = _pm.on_event_created(created[0], session["username"])
        return {"series_id": series_id, "count": len(created), "events": created, "tasks_created": tasks_created}
    else:
        ev = _build_event(body, body.start_date, body.end_date, "", session["username"])
        _store_event(ev, session["username"])
        components = _build_virtual_components(body, ev["id"], session["username"])
        for comp in components:
            _store_event(comp, session["username"])
        tasks_created = _pm.on_event_created(ev, session["username"])
        return {**ev, "tasks_created": tasks_created}


def _update_ev_fields(ev: dict, body: EventBody):
    ev["name"] = body.name
    ev["description"] = body.description
    cats = body.categories if body.categories else ([body.category] if body.category else [])
    ev["category"] = cats[0] if cats else ""
    ev["categories"] = cats
    unis = body.universities if body.universities else ([body.university] if body.university else [])
    ev["university"] = unis[0] if unis else ""
    ev["universities"] = unis
    _apply_extra_fields(ev, body)
    ev["event_type"] = body.event_type
    ev["place"] = body.place
    ev["meeting_url"] = body.meeting_url
    ev["timezone"] = body.timezone
    ev["start_date"] = body.start_date
    ev["end_date"] = body.end_date
    ev["registration_link"] = body.registration_link
    ev["image"] = body.image
    ev["participants"] = body.participants
    ev["participant_groups"] = body.participant_groups
    ev["visibility"] = "shared"
    ev["date_tbc"] = body.date_tbc
    ev["date_tbc_label"] = body.date_tbc_label
    ev["all_day"] = body.all_day


@router.put("/api/events/{event_id}")
def update_event(event_id: str, body: EventBody, session: dict = Depends(_require_auth)):
    data = load_data()
    _validate_event(body, data)

    for ev in data["events"]:
        if ev["id"] == event_id:
            if not _can_modify_event(session, ev):
                raise HTTPException(403, "Only the event's creator can edit it")
            _update_ev_fields(ev, body)
            save_data(data)
            _pm.on_event_updated(ev, session["username"])
            return ev
    raise HTTPException(404, "Event not found")


@router.put("/api/events/series/{series_id}")
def update_series(series_id: str, body: EventBody, session: dict = Depends(_require_auth)):
    data = load_data()
    _validate_event(body, data)
    series_events = [ev for ev in data["events"] if ev.get("series_id") == series_id]
    if not series_events:
        raise HTTPException(404, "Series not found")
    if not _can_modify_event(session, series_events[0]):
        raise HTTPException(403, "Only the series creator can edit it")
    cats = body.categories if body.categories else ([body.category] if body.category else [])
    unis = body.universities if body.universities else ([body.university] if body.university else [])
    updated = 0
    for ev in data["events"]:
        if ev.get("series_id") == series_id:
            ev["name"] = body.name
            ev["description"] = body.description
            ev["category"] = cats[0] if cats else ""
            ev["categories"] = cats
            ev["university"] = unis[0] if unis else ""
            ev["universities"] = unis
            _apply_extra_fields(ev, body)
            ev["event_type"] = body.event_type
            ev["place"] = body.place
            ev["meeting_url"] = body.meeting_url
            ev["timezone"] = body.timezone
            ev["registration_link"] = body.registration_link
            ev["image"] = body.image
            ev["participants"] = body.participants
            ev["participant_groups"] = body.participant_groups
            ev["all_day"] = body.all_day
            updated += 1
    if updated == 0:
        raise HTTPException(404, "Series not found")
    save_data(data)
    _pm.on_event_updated(series_events[0], session["username"])
    return {"ok": True, "updated": updated}


@router.delete("/api/events/{event_id}")
def delete_event(event_id: str, session: dict = Depends(_require_auth)):
    data = load_data()
    target = next((ev for ev in data["events"] if ev["id"] == event_id), None)
    if not target:
        raise HTTPException(404, "Event not found")
    if not _can_modify_event(session, target):
        raise HTTPException(403, "Only the event's creator can delete it")
    data["events"] = [ev for ev in data["events"] if ev["id"] != event_id]
    save_data(data)
    # Deleting one occurrence of a series leaves the series' tasks alone.
    _pm.on_events_deleted([event_id], "", session["username"])
    return {"ok": True}


@router.delete("/api/events/series/{series_id}")
def delete_series(series_id: str, session: dict = Depends(_require_auth)):
    data = load_data()
    series_events = [ev for ev in data["events"] if ev.get("series_id") == series_id]
    if not series_events:
        raise HTTPException(404, "Series not found")
    if not _can_modify_event(session, series_events[0]):
        raise HTTPException(403, "Only the series creator can delete it")
    data["events"] = [ev for ev in data["events"] if ev.get("series_id") != series_id]
    save_data(data)
    _pm.on_events_deleted([ev["id"] for ev in series_events], series_id, session["username"])
    return {"ok": True, "deleted": len(series_events)}


# ---------------------------------------------------------------------------
# Export / Import
# ---------------------------------------------------------------------------

TSV_FIELDS = [
    "id", "name", "description", "category", "university", "event_type",
    "timezone", "place", "meeting_url", "start_date", "end_date",
    "registration_link", "date_tbc", "date_tbc_label", "all_day", "series_id", "created_by",
    *EXTRA_TEXT_FIELDS,
]
TSV_BOOL_FIELDS = {"date_tbc", "all_day"}


def _import_extra(item: dict, universities: list) -> dict:
    """The planning fields present in an import row, with wrong types dropped."""
    out = {k: str(item[k]).strip() for k in EXTRA_TEXT_FIELDS if item.get(k) is not None}
    if isinstance(item.get("main_contact"), (str, int)):
        out["main_contact"] = str(item["main_contact"])
    if isinstance(item.get("uninovis_groups"), list):
        out["uninovis_groups"] = [str(g) for g in item["uninovis_groups"] if isinstance(g, (str, int)) and str(g)]
    if isinstance(item.get("expected_participants"), dict):
        out["expected_participants"] = {
            u: n for u, n in item["expected_participants"].items()
            if u in universities and isinstance(n, int) and not isinstance(n, bool) and n > 0
        }
    return out


def _tsv_bool(v) -> bool:
    return str(v).strip().lower() in ("true", "1", "yes")

def _ical_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _to_ical_dt(iso_str: str) -> str:
    dt = datetime.fromisoformat(iso_str)
    return dt.strftime("%Y%m%dT%H%M%S")


def _generate_ics(events_list: list) -> str:
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//UNINOVIS//Event Tracker//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "X-WR-CALNAME:UNINOVIS Event Tracker",
        "X-WR-TIMEZONE:Europe/Berlin",
    ]
    for ev in events_list:
        if not ev.get("start_date") or not ev.get("end_date"):
            continue
        tz = ev.get("timezone") or DEFAULT_TIMEZONE
        tbc_prefix = "[TBC] " if ev.get("date_tbc") else ""
        lines.append("BEGIN:VEVENT")
        lines.append(f"UID:{ev['id']}@uninovis.calendar")
        if ev.get("all_day"):
            start_dt = datetime.fromisoformat(ev["start_date"])
            end_dt = datetime.fromisoformat(ev["end_date"])
            end_exclusive = max(end_dt.date(), start_dt.date()) + timedelta(days=1)
            lines.append(f"DTSTART;VALUE=DATE:{start_dt.strftime('%Y%m%d')}")
            lines.append(f"DTEND;VALUE=DATE:{end_exclusive.strftime('%Y%m%d')}")
        elif tz in ("UTC", "GMT"):
            lines.append(f"DTSTART:{_to_ical_dt(ev['start_date'])}Z")
            lines.append(f"DTEND:{_to_ical_dt(ev['end_date'])}Z")
        else:
            lines.append(f"DTSTART;TZID={tz}:{_to_ical_dt(ev['start_date'])}")
            lines.append(f"DTEND;TZID={tz}:{_to_ical_dt(ev['end_date'])}")
        lines.append(f"SUMMARY:{_ical_escape(tbc_prefix + ev['name'])}")
        desc_parts = []
        if ev.get("date_tbc"):
            desc_parts.append(f"Date: To Be Confirmed ({ev.get('date_tbc_label', 'TBC')})")
        if ev.get("description"):
            # Strip HTML tags for iCal
            plain = re.sub(r'<[^>]+>', ' ', ev["description"])
            desc_parts.append(plain[:500])
        cats = ev.get("categories") or ([ev["category"]] if ev.get("category") else [])
        if cats:
            desc_parts.append(f"Category: {', '.join(cats)}")
        if ev.get("registration_link"):
            desc_parts.append(f"Registration: {ev['registration_link']}")
        if ev.get("source") == "catalogue":
            desc_parts.append("Source: UNINOVIS Event Catalogue")
        lines.append(f"DESCRIPTION:{_ical_escape(chr(10).join(desc_parts))}")
        if ev.get("event_type") == "Physical" and ev.get("place"):
            lines.append(f"LOCATION:{_ical_escape(ev['place'])}")
        if ev.get("registration_link"):
            lines.append(f"URL:{ev['registration_link']}")
        if cats:
            lines.append(f"CATEGORIES:{_ical_escape(','.join(cats))}")
        lines.append(f"DTSTAMP:{datetime.utcnow().strftime('%Y%m%dT%H%M%SZ')}")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines)


# Calendar apps poll the subscription URL for months, so it carries a
# per-user feed token (stored in data["feed_tokens"]) that can only read this
# feed, never the user's login token. Regenerating it cuts off old copies.

def _feed_token_for(data: dict, username: str, regenerate: bool = False) -> str:
    tokens = data.setdefault("feed_tokens", {})
    if regenerate or username not in tokens:
        tokens[username] = secrets.token_urlsafe(32)
        save_data(data)
    return tokens[username]


@router.get("/api/feed/token")
def get_feed_token(session: dict = Depends(_require_auth)):
    return {"token": _feed_token_for(load_data(), session["username"])}


@router.post("/api/feed/token/regenerate")
def regenerate_feed_token(session: dict = Depends(_require_auth)):
    return {"token": _feed_token_for(load_data(), session["username"], regenerate=True)}


@router.get("/api/feed/ical")
def ical_feed(token: str = Query("")):
    data = load_data()
    owner = next(
        (u for u, t in data.get("feed_tokens", {}).items() if token and secrets.compare_digest(t, token)),
        None,
    )
    # The token stops working once its owner is deleted.
    if not owner or not any(u["username"] == owner for u in _list_users()):
        raise HTTPException(401, "Invalid or expired token")
    catalogue = data.get("catalogue_events", [])
    catalogue_ids = {ev["id"] for ev in catalogue}
    shared = [
        ev for ev in data["events"]
        if ev.get("visibility", "shared") == "shared" and ev["id"] not in catalogue_ids
    ]
    ics = _generate_ics(shared + catalogue)
    return Response(
        content=ics,
        media_type="text/calendar; charset=utf-8",
        headers={
            "Content-Disposition": "inline; filename=uninovis_calendar.ics",
            "Cache-Control": "no-cache, no-store, must-revalidate",
        },
    )


@router.get("/api/export/ical")
def export_ical(session: dict = Depends(_require_auth)):
    data = load_data()
    catalogue = data.get("catalogue_events", [])
    catalogue_ids = {ev["id"] for ev in catalogue}
    shared = [
        ev for ev in data["events"]
        if ev.get("visibility", "shared") == "shared" and ev["id"] not in catalogue_ids
    ]
    ics = _generate_ics(shared + catalogue)
    return Response(
        content=ics,
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=uninovis_calendar.ics"},
    )


def _filter_events(events: list, date_from: str, date_to: str, university: str, category: str) -> list:
    result = events
    if date_from:
        result = [ev for ev in result if ev.get("start_date", "") >= date_from]
    if date_to:
        to_dt = date_to + "T23:59:59" if "T" not in date_to else date_to
        result = [ev for ev in result if ev.get("start_date", "") <= to_dt]
    if university:
        unis = [u.strip() for u in university.split(",")]
        result = [ev for ev in result if ev.get("university", "") in unis]
    if category:
        cats = [c.strip() for c in category.split(",")]
        result = [
            ev for ev in result
            if set(ev.get("categories") or ([ev["category"]] if ev.get("category") else [])) & set(cats)
        ]
    return result


@router.get("/api/export/json")
def export_json(
    session: dict = Depends(_require_auth),
    date_from: str = Query("", alias="from"),
    date_to: str = Query("", alias="to"),
    university: str = Query(""),
    category: str = Query(""),
):
    data = load_data()
    # Catalogue-synced events are excluded: they are re-derived from Agora on
    # every sync and must never be round-tripped through export/import, which
    # would re-create them as separate, editable internal events.
    all_events = [ev for ev in data["events"] if ev.get("visibility", "shared") == "shared"]
    filtered = _filter_events(all_events, date_from, date_to, university, category)
    content = json.dumps(filtered, indent=2, ensure_ascii=False)
    return Response(
        content=content,
        media_type="application/json",
        headers={"Content-Disposition": "attachment; filename=uninovis_calendar.json"},
    )


@router.get("/api/export/tsv")
def export_tsv(
    session: dict = Depends(_require_auth),
    date_from: str = Query("", alias="from"),
    date_to: str = Query("", alias="to"),
    university: str = Query(""),
    category: str = Query(""),
):
    data = load_data()
    # Catalogue-synced events are excluded: they are re-derived from Agora on
    # every sync and must never be round-tripped through export/import, which
    # would re-create them as separate, editable internal events.
    all_events = [ev for ev in data["events"] if ev.get("visibility", "shared") == "shared"]
    filtered = _filter_events(all_events, date_from, date_to, university, category)
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=TSV_FIELDS, extrasaction="ignore", delimiter="\t")
    writer.writeheader()
    for ev in filtered:
        writer.writerow(ev)
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/tab-separated-values",
        headers={"Content-Disposition": "attachment; filename=uninovis_calendar.tsv"},
    )


def _valid_url_or_blank(v: str) -> str:
    """Only allow real http(s) links through; anything else (e.g. a
    javascript: URI) is dropped rather than stored, matching the EventBody
    validator used by the regular create/update endpoints."""
    v = (v or "").strip()
    return v if v.lower().startswith(("http://", "https://")) else ""


class ImportResult(BaseModel):
    added: int = 0
    updated: int = 0
    errors: list[str] = []


def _import_unis(item: dict) -> Optional[list[str]]:
    """Organizing universities from an import row, or None if the row has neither field.

    Accepts `universities` (list, or comma-separated string in TSV) and the
    legacy single `university` column.
    """
    if "universities" not in item and "university" not in item:
        return None
    raw = item.get("universities")
    if isinstance(raw, str):
        raw = raw.split(",")
    unis = [str(u).strip() for u in (raw or []) if str(u).strip()]
    if not unis and str(item.get("university") or "").strip():
        unis = [str(item["university"]).strip()]
    return unis


def _check_import_unis(unis: Optional[list[str]], data: dict, required: bool) -> str:
    """Return an error message, or "" if the universities are acceptable."""
    if unis is None:
        return "missing organizing university" if required else ""
    if not unis:
        return "missing organizing university"
    unknown = [u for u in unis if u not in data["universities"]]
    if unknown:
        return f"unknown university '{unknown[0]}'"
    return ""


@router.post("/api/import/json")
async def import_json(file: UploadFile = File(...), session: dict = Depends(_require_editor)):
    content = await file.read()
    try:
        imported = json.loads(content)
    except json.JSONDecodeError as e:
        raise HTTPException(400, f"Invalid JSON: {e}")
    if not isinstance(imported, list):
        raise HTTPException(400, "JSON must be an array of event objects")

    data = load_data()
    existing_ids = {ev["id"] for ev in data["events"]}
    catalogue_ids = {ev["id"] for ev in data.get("catalogue_events", [])}
    result = ImportResult()
    added_events = []

    for i, item in enumerate(imported):
        if not isinstance(item, dict):
            result.errors.append(f"Row {i}: not an object")
            continue
        name = item.get("name", "").strip()
        if not name:
            result.errors.append(f"Row {i}: missing name")
            continue
        cat = item.get("category", "")
        if cat and cat not in data["categories"]:
            result.errors.append(f"Row {i}: unknown category '{cat}'")
            continue
        if cat in EXTERNAL_CATEGORIES:
            result.errors.append(f"Row {i}: '{cat}' is reserved for catalogue-synced events and cannot be imported")
            continue
        eid = item.get("id", "")
        if eid and eid in catalogue_ids:
            result.errors.append(f"Row {i}: id '{eid}' belongs to a catalogue-synced event and cannot be imported")
            continue
        is_update = bool(eid and eid in existing_ids)
        unis = _import_unis(item)
        uni_err = _check_import_unis(unis, data, required=not is_update)
        if uni_err:
            result.errors.append(f"Row {i}: {uni_err}")
            continue
        if is_update:
            for ev in data["events"]:
                if ev["id"] == eid:
                    if unis is not None:
                        ev["university"] = unis[0]
                        ev["universities"] = unis
                    for k in ["name", "description", "category",
                              "event_type", "timezone", "place", "meeting_url",
                              "start_date", "end_date", "registration_link",
                              "date_tbc", "date_tbc_label", "all_day", "series_id"]:
                        if k in item:
                            v = item[k]
                            if k in ("meeting_url", "registration_link"):
                                v = _valid_url_or_blank(v)
                            ev[k] = v
                    ev.update(_import_extra(item, data["universities"]))
                    break
            result.updated += 1
        else:
            ev = {
                "id": eid or ("evt" + str(uuid.uuid4())[:8]),
                "name": name,
                "description": item.get("description", ""),
                "category": cat,
                "university": unis[0],
                "universities": unis,
                **_import_extra(item, data["universities"]),
                "event_type": item.get("event_type", "Physical"),
                "timezone": item.get("timezone", ""),
                "place": item.get("place", ""),
                "meeting_url": _valid_url_or_blank(item.get("meeting_url", "")),
                "start_date": item.get("start_date", ""),
                "end_date": item.get("end_date", ""),
                "registration_link": _valid_url_or_blank(item.get("registration_link", "")),
                "image": item.get("image", ""),
                "date_tbc": item.get("date_tbc", False),
                "date_tbc_label": item.get("date_tbc_label", ""),
                "all_day": bool(item.get("all_day", False)),
                "participants": item.get("participants", []),
                "participant_groups": item.get("participant_groups", []),
                "series_id": item.get("series_id", ""),
                "created_by": session["username"],
            }
            data["events"].append(ev)
            existing_ids.add(ev["id"])
            added_events.append(ev)
            result.added += 1

    save_data(data)
    for ev in added_events:
        _pm.on_event_created(ev, session["username"])
    return result


@router.post("/api/import/tsv")
async def import_tsv(file: UploadFile = File(...), session: dict = Depends(_require_editor)):
    content = (await file.read()).decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(content), delimiter="\t")

    data = load_data()
    existing_ids = {ev["id"] for ev in data["events"]}
    catalogue_ids = {ev["id"] for ev in data.get("catalogue_events", [])}
    result = ImportResult()
    added_events = []

    for i, row in enumerate(reader):
        name = row.get("name", "").strip()
        if not name:
            result.errors.append(f"Row {i + 2}: missing name")
            continue
        cat = row.get("category", "")
        if cat and cat not in data["categories"]:
            result.errors.append(f"Row {i + 2}: unknown category '{cat}'")
            continue
        if cat in EXTERNAL_CATEGORIES:
            result.errors.append(f"Row {i + 2}: '{cat}' is reserved for catalogue-synced events and cannot be imported")
            continue
        eid = row.get("id", "").strip()
        if eid and eid in catalogue_ids:
            result.errors.append(f"Row {i + 2}: id '{eid}' belongs to a catalogue-synced event and cannot be imported")
            continue
        is_update = bool(eid and eid in existing_ids)
        # TSV updates skip blank cells, so a blank university column means "keep".
        uni_row = {k: row[k] for k in ("universities", "university") if (row.get(k) or "").strip()}
        unis = _import_unis(uni_row)
        uni_err = _check_import_unis(unis, data, required=not is_update)
        if uni_err:
            result.errors.append(f"Row {i + 2}: {uni_err}")
            continue
        if is_update:
            for ev in data["events"]:
                if ev["id"] == eid:
                    if unis is not None:
                        ev["university"] = unis[0]
                        ev["universities"] = unis
                    for k in TSV_FIELDS:
                        if k in ("id", "university", "universities"):
                            continue
                        if k in row and row[k]:
                            v = row[k]
                            if k in ("meeting_url", "registration_link"):
                                v = _valid_url_or_blank(v)
                            elif k in TSV_BOOL_FIELDS:
                                v = _tsv_bool(v)
                            ev[k] = v
                    break
            result.updated += 1
        else:
            ev = {
                "id": eid or ("evt" + str(uuid.uuid4())[:8]),
                "name": name,
                "description": row.get("description", ""),
                "category": cat,
                "university": unis[0],
                "universities": unis,
                **_import_extra(row, data["universities"]),
                "event_type": row.get("event_type", "Physical"),
                "timezone": row.get("timezone", ""),
                "place": row.get("place", ""),
                "meeting_url": _valid_url_or_blank(row.get("meeting_url", "")),
                "start_date": row.get("start_date", ""),
                "end_date": row.get("end_date", ""),
                "registration_link": _valid_url_or_blank(row.get("registration_link", "")),
                "image": "",
                "date_tbc": _tsv_bool(row.get("date_tbc", "")),
                "date_tbc_label": row.get("date_tbc_label", ""),
                "all_day": _tsv_bool(row.get("all_day", "")),
                "participants": [],
                "participant_groups": [],
                "series_id": row.get("series_id", ""),
                "created_by": session["username"],
            }
            data["events"].append(ev)
            existing_ids.add(ev["id"])
            added_events.append(ev)
            result.added += 1

    save_data(data)
    for ev in added_events:
        _pm.on_event_created(ev, session["username"])
    return result
