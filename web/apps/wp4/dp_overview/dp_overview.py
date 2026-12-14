"""
UNINOVIS Overview of the DP — a tree of every Digital Platform service.

    Digital Platform
    ├── Common Distributed Platform   (one Moodle site per partner university)
    ├── Digital Platform Services
    │   ├── Agora   (WP1–WP5 intranet tools hosted on uninovis.widening.eu)
    │   └── Gloria  (WP1–WP5 intranet tools hosted on this server)
    └── Website     (uninovis.eu)

The page is read-only. /api/tree builds the tree on each request so that
"who can enter information" follows the live Tool Visibility settings
(TOOL_ACCESS): for a Gloria app, a role is listed only if the app's code lets
it write AND Tool Visibility lets it open the app. Agora content is always
entered by content managers. Superusers are never listed.

Keep SERVICES in step with the WP1–WP5 cards in web/static/intranet.html
(SECTIONS): a new WP app appears here only once it is added below. BIP tools,
System Administration and UMA internal tools are left out on purpose.
"""

import os

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse

from auth import (
    CONTENT_MANAGER_EDITOR_ROLES, EDITOR_ROLES, TOOL_ACCESS,
    can_access_tool, require_login, user_roles,
)
from auth import tool_access_guard as _tool_access_guard

STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
TOOL_ID = "dp_overview"

router = APIRouter(
    prefix="/dp-overview", tags=["dp_overview"],
    dependencies=[Depends(_tool_access_guard(TOOL_ID))],
)


def _require_auth(session: dict = Depends(require_login)) -> dict:
    if not can_access_tool(session, TOOL_ID):
        raise HTTPException(403, "You do not have access to the Overview of the DP")
    return session


# ---------------------------------------------------------------------------
# Tree data
# ---------------------------------------------------------------------------

WEBSITE_URL = "https://uninovis.eu"

# Partner universities in the Common Distributed Platform. url=None means the
# university has no course space to link to yet (shown greyed out).
UNIVERSITIES = [
    {"code": "USPN", "name": "Université Paris 13",
     "url": "https://moodle.univ-spn.fr/course/index.php?categoryid=1357"},
    {"code": "THWS", "name": "Technische Hochschule Würzburg-Schweinfurt",
     "url": "https://elearning.thws.de/course/view.php?id=31883"},
    {"code": "UDCLV", "name": "Università degli Studi della Campania Luigi Vanvitelli",
     "url": "https://uninovisvirtualcampus.unicampania.it/"},
    {"code": "TAMK", "name": "Tampereen ammattikorkeakoulu Oy",
     "url": "https://digicampus.fi/course/index.php?categoryid=401"},
    {"code": "KK", "name": "Kauno kolegija",
     "url": "https://uninovis.moodle.kauko.lt/"},
    {"code": "UMA", "name": "Universidad de Málaga",
     "url": "https://uninovis.cv.uma.es/course/view.php?id=67#section-3"},
    {"code": "UT", "name": "Universiteti i Tiranës", "url": None},
    {"code": "THUAS", "name": "The Hague University of Applied Sciences", "url": None},
]

# Same rule as the Agora/Gloria badge on the intranet cards (intranet.html).
AGORA_HOST = "uninovis.widening.eu"

# The WP1–WP5 intranet tools (same ids, names, icons and URLs as SECTIONS in
# intranet.html). "input" says who can enter information in a Gloria app:
#   a set of roles — those whose writes the app's code accepts (they are then
#                    narrowed to the roles Tool Visibility lets in);
#   "auto"         — the data is collected automatically, nobody types it in;
#   "consult"      — a search/consultation tool with no data entry;
#   "soon"         — the app is not built yet.
# "self_service" marks apps where any user can also edit their own entry.
# "coming_soon" adds the coming-soon mark next to the roles of an app that is
# not fully available yet.
# Agora apps need no "input": content managers always enter Agora content.
SERVICES = [
    # WP1: Administration
    {"id": "directory", "name": "Directory", "icon": "📒", "wp": "WP1",
     "url": "/directory/", "input": {"content_manager", "wp_leader"},
     "self_service": True},
    {"id": "event_tracker", "name": "Event Tracker", "icon": "📅", "wp": "WP1",
     "url": "/event-tracker/", "input": EDITOR_ROLES},
    {"id": "project_management", "name": "Project Management", "icon": "✅", "wp": "WP1",
     "url": "/project-management/", "input": EDITOR_ROLES | {"wp_leader"}},
    {"id": "log_analytics", "name": "Agents Analytics", "icon": "📊", "wp": "WP1",
     "url": "#", "input": "auto"},
    # WP2: Learning & Mobility
    {"id": "course_catalogue", "name": "Course Catalogue", "icon": "📚", "wp": "WP2",
     "url": "https://uninovis.widening.eu/student-courses"},
    {"id": "module_overview", "name": "Module Overview", "icon": "📖", "wp": "WP2",
     "url": "https://uninovis.widening.eu", "coming_soon": True},
    {"id": "module_recognition", "name": "Module Recognition", "icon": "🔄", "wp": "WP2",
     "url": "#", "input": "soon"},
    {"id": "micro_credentials", "name": "Micro Credentials", "icon": "🏅", "wp": "WP2",
     "url": "https://uninovis.widening.eu/microcredentials"},
    {"id": "learning_support", "name": "Learning Support", "icon": "🏫", "wp": "WP2",
     "url": "https://uninovis.widening.eu/learningsupportcatalogue"},
    {"id": "unigracon", "name": "UNIGRACON", "icon": "🎓", "wp": "WP2",
     "url": "/unigracon/", "input": CONTENT_MANAGER_EDITOR_ROLES},
    # WP3: Research & Innovation
    {"id": "mobility_planner", "name": "Mobility Planner", "icon": "✈️", "wp": "WP3",
     "url": "/mobility-planner/", "input": CONTENT_MANAGER_EDITOR_ROLES},
    {"id": "internships", "name": "Internships", "icon": "💼", "wp": "WP3",
     "url": "https://uninovis.widening.eu/internships"},
    {"id": "researcher_connect", "name": "Researcher Connect", "icon": "🔬", "wp": "WP3",
     "url": "https://uninovis.widening.eu/researcher-connect"},
    {"id": "research_proposals", "name": "Research Proposals", "icon": "📝", "wp": "WP3",
     "url": "https://uninovis.widening.eu/research-proposals"},
    {"id": "research_portfolio", "name": "Research Portfolio", "icon": "📊", "wp": "WP3",
     "url": "https://uninovis.widening.eu/research-portfolio"},
    {"id": "research_explorers", "name": "Research Explorers", "icon": "🌐", "wp": "WP3",
     "url": "/research-explorers", "input": "consult"},
    {"id": "european_projects", "name": "European Projects", "icon": "🇪🇺", "wp": "WP3",
     "url": "/european-projects", "input": "consult"},
    # WP4: Digital Platform & Sustainability (this overview itself is left out)
    {"id": "dp_status", "name": "Status of DP Services", "icon": "📊", "wp": "WP4",
     "url": "https://uninovis.widening.eu/tb"},
    # WP5: Events & Communication
    {"id": "event_catalogue", "name": "Event Catalogue", "icon": "📅", "wp": "WP5",
     "url": "https://uninovis.widening.eu/event-catalogue"},
    {"id": "matomo_analytics", "name": "Site Analytics", "icon": "📈", "wp": "WP5",
     "url": "/site-analytics/", "input": "auto"},
]

# Services that exchange data. Each pair has its own mark; "cdp" is the
# Common Distributed Platform node.
CONNECTIONS = [
    {"mark": "★", "color": "#d97706", "a": "event_tracker", "b": "project_management",
     "note": "New events automatically create follow-up tasks."},
    {"mark": "✚", "color": "#0284c7", "a": "event_tracker", "b": "event_catalogue",
     "note": "Events from the public Event Catalogue are synchronised into the Event Tracker."},
    {"mark": "♥", "color": "#db2777", "a": "event_tracker", "b": "directory",
     "note": "Event participants are picked from the Directory's people and units."},
    {"mark": "◆", "color": "#7c3aed", "a": "project_management", "b": "directory",
     "note": "Task assignees (content managers, WP leaders) are checked against the Directory."},
    {"mark": "●", "color": "#059669", "a": "course_catalogue", "b": "cdp",
     "note": "Courses in the catalogue link to the universities' learning platforms."},
    {"mark": "▲", "color": "#dc2626", "a": "research_portfolio", "b": "internships",
     "note": "Connected services."},
    {"mark": "■", "color": "#475569", "a": "internships", "b": "research_proposals",
     "note": "Connected services."},
]

# Roles that can enter information, in display order. Superuser is never shown.
ROLE_LABELS = [
    {"id": "content_manager", "label": "Content managers", "emoji": "✍️"},
    {"id": "wp_leader", "label": "WP leaders", "emoji": "🧭"},
    {"id": "uninovis_staff", "label": "UNINOVIS staff", "emoji": "🤝"},
    {"id": "admin_staff", "label": "Administrative staff", "emoji": "🗂️"},
    {"id": "teaching_staff", "label": "Teaching staff", "emoji": "🧑‍🏫"},
    {"id": "tester", "label": "Testers", "emoji": "🧪"},
    {"id": "student", "label": "Students", "emoji": "🎒"},
]
_ROLE_ORDER = [r["id"] for r in ROLE_LABELS]


def _is_agora(service: dict) -> bool:
    return AGORA_HOST in service["url"]


def _input_for(service: dict) -> dict:
    """Who can enter information in a service, as shown in the tree."""
    coming_soon = bool(service.get("coming_soon"))
    if _is_agora(service):
        return {"mode": "roles", "roles": ["content_manager"], "self_service": False, "coming_soon": coming_soon}
    rule = service.get("input")
    if isinstance(rule, str):
        return {"mode": rule, "roles": [], "self_service": False, "coming_soon": coming_soon}
    rule = set(rule or ())
    allowed = set(TOOL_ACCESS.get(service["id"], []))
    if "public" in allowed:
        allowed = set(_ROLE_ORDER)
    roles = [r for r in _ROLE_ORDER if r in rule and r in allowed]
    return {
        "mode": "roles" if roles or service.get("self_service") else "none",
        "roles": roles,
        "self_service": bool(service.get("self_service")),
        "coming_soon": coming_soon,
    }


def build_tree() -> dict:
    names ={**{s["id"]: s["name"] for s in SERVICES}, "cdp": "Common Distributed Platform"}

    connections = []
    marks_of: dict[str, list[int]] = {}
    for i, c in enumerate(CONNECTIONS):
        connections.append({**c, "id": i, "a_name": names[c["a"]], "b_name": names[c["b"]]})
        marks_of.setdefault(c["a"], []).append(i)
        marks_of.setdefault(c["b"], []).append(i)

    def leaf(s: dict) -> dict:
        return {
            "id": s["id"], "name": s["name"], "icon": s["icon"], "wp": s["wp"],
            "input": _input_for(s), "connections": marks_of.get(s["id"], []),
        }

    return {
        "website_url": WEBSITE_URL,
        "cdp": {"connections": marks_of.get("cdp", []), "universities": UNIVERSITIES},
        "agora": [leaf(s) for s in SERVICES if _is_agora(s)],
        "gloria": [leaf(s) for s in SERVICES if not _is_agora(s)],
        "connections": connections,
        "roles": ROLE_LABELS,
    }


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@router.get("/")
def index():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"), headers={"Cache-Control": "no-store"})


@router.get("/api/auth-check")
def auth_check(session: dict = Depends(_require_auth)):
    return {"username": session["username"], "roles": user_roles(session)}


@router.get("/api/tree")
def get_tree(session: dict = Depends(_require_auth)):
    return build_tree()
