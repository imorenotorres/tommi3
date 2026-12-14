"""
UNINOVIS Directory — read-only staff directory for UNINOVIS partner
universities, mirroring https://uninovis.widening.eu/directory.

Data is served entirely from the local data.json snapshot; there is no
live API call at request time.
"""

import os

import json
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel

STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
DATA_PATH = os.path.join(os.path.dirname(__file__), "data.json")

# Tool Visibility is enforced on the server for every /api/ route (see auth.tool_access_guard).
from auth import tool_access_guard as _tool_access_guard

router = APIRouter(prefix="/directory", tags=["directory"], dependencies=[Depends(_tool_access_guard("directory", ("/api/my-profile",)))])

# ---------------------------------------------------------------------------
# Auth helpers (same pattern as apps/old apps/directory and apps/event_tracker)
# ---------------------------------------------------------------------------

from auth import require_login as _require_auth, can_edit as _can_edit_check, user_roles as _user_roles


# Creating people/units is restricted to content_manager and superuser —
# a narrower set than the general EDITOR_ROLES used for read/write elsewhere.
_CONTENT_MANAGER_ROLES = {"content_manager", "superuser"}


def _require_content_manager(session: dict = Depends(_require_auth)) -> dict:
    if not (_CONTENT_MANAGER_ROLES & set(_user_roles(session))):
        raise HTTPException(status_code=403, detail="content_manager or superuser role required")
    return session


# Bulk JSON import merges into the existing local snapshot, so it is
# restricted to superuser only — narrower than the content_manager/superuser
# create-one-at-a-time flow above.
def _require_superuser(session: dict = Depends(_require_auth)) -> dict:
    if "superuser" not in set(_user_roles(session)):
        raise HTTPException(status_code=403, detail="superuser role required")
    return session


def _unit_ancestor_ids(unit_id: int, units_by_id: dict) -> list[int]:
    """Return [unit_id, its parent, its grandparent, ...] up to the root."""
    chain = []
    seen = set()
    current = unit_id
    while current is not None and current in units_by_id and current not in seen:
        chain.append(current)
        seen.add(current)
        current = units_by_id[current].get("parent_id")
    return chain


def _leads_unit_or_ancestor(username: str, unit_id: int, units_by_id: dict) -> bool:
    """True if `username` is a listed leader of `unit_id` or any of its ancestors."""
    username = username.strip().lower()
    return any(
        username in {e.strip().lower() for e in units_by_id[uid].get("leaders", [])}
        for uid in _unit_ancestor_ids(unit_id, units_by_id)
    )


def _own_university(session: dict, data: dict) -> str | None:
    """The university of the directory entry matching this user's login email, if any."""
    own_person = _find_person_by_email(data, session.get("username", ""))
    return own_person.get("university") or None if own_person else None


def _require_person_edit_access(person: dict, session: dict, data: dict) -> None:
    """A content_manager may only edit/delete people from their own university; superuser may edit anyone."""
    roles = set(_user_roles(session))
    if "superuser" in roles:
        return
    own_uni = _own_university(session, data)
    if own_uni and person.get("university") == own_uni:
        return
    raise HTTPException(status_code=403, detail="You can only edit people from your own university")


# Static university reference data (website links to be filled in once known)
UNIVERSITIES = {
    "USPN": {"name": "Université Sorbonne Paris Nord", "country": "FR", "website": ""},
    "UDCLV": {"name": "University of Campania \"Luigi Vanvitelli\"", "country": "IT", "website": ""},
    "UMA": {"name": "Universidad de Málaga", "country": "ES", "website": ""},
    "KK": {"name": "Kauno kolegija Higher Education Institution", "country": "LT", "website": ""},
    "UT": {"name": "University of Tirana", "country": "AL", "website": ""},
    "THWS": {"name": "Technical University of Applied Sciences Würzburg-Schweinfurt", "country": "DE", "website": ""},
    "TAMK": {"name": "Tampere University of Applied Sciences", "country": "FI", "website": ""},
    "THUAS": {"name": "The Hague University of Applied Sciences", "country": "NL", "website": ""},
}


# ---------------------------------------------------------------------------
# Data I/O
# ---------------------------------------------------------------------------

DEFAULT_DATA = {
    "people": [],
    "units": [],
    "memberships": [],
    "last_sync": None,
    "university_overrides": {},
}


def load_data():
    if not os.path.exists(DATA_PATH):
        save_data(DEFAULT_DATA.copy())
        return DEFAULT_DATA.copy()
    with open(DATA_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def save_data(data: dict):
    with open(DATA_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Tree building
# ---------------------------------------------------------------------------

def _build_unit_tree(units: list, memberships: list, people_by_id: dict, university: str | None = None) -> list:
    """Build the unit/subunit hierarchy with members attached.

    UNINOVIS units (WP3, Content Managers, etc.) are cross-institutional working
    groups — they are not owned by a single university, so unit["university"] is
    always empty. Filtering by university therefore happens per-member: when
    `university` is given, each node keeps only members from that university,
    and any branch left with no qualifying members anywhere below it is pruned.
    """
    people_by_unit: dict = {}
    for m in memberships:
        if m["unit_id"] is not None:
            people_by_unit.setdefault(m["unit_id"], []).append((m["person_id"], m.get("role", "")))

    units_by_id = {u["id"]: u for u in units}
    children: dict = {}
    roots = []
    for u in units:
        pid = u.get("parent_id")
        if pid and pid in units_by_id:
            children.setdefault(pid, []).append(u["id"])
        else:
            roots.append(u["id"])

    def node(uid):
        u = units_by_id[uid]
        # unit_role is this person's role in THIS unit specifically (distinct
        # from their job position), surfaced so the unit-edit UI can prefill it.
        members = [
            {**people_by_id[pid], "unit_role": role}
            for pid, role in people_by_unit.get(uid, [])
            if pid in people_by_id
        ]
        if university:
            members = [p for p in members if p.get("university") == university]
        members.sort(key=lambda p: (p.get("family_name", ""), p.get("first_name", "")))
        subunits = [n for n in (node(cid) for cid in children.get(uid, [])) if n is not None]
        if university and not members and not subunits:
            return None
        return {
            "id": u["id"],
            "name": u["name"],
            "university": u["university"],
            "university_name": u["university_name"],
            "leaders": u.get("leaders", []),
            "members": members,
            "subunits": subunits,
        }

    return [n for n in (node(rid) for rid in roots) if n is not None]


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@router.get("/")
def index():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"), headers={"Cache-Control": "no-store"})


@router.get("/api/auth-check")
def auth_check(session: dict = Depends(_require_auth)):
    username = session.get("username", "").strip().lower()
    data = load_data()
    led_unit_ids = [
        u["id"] for u in data.get("units", [])
        if username in {e.strip().lower() for e in u.get("leaders", [])}
    ]
    return {
        "username": session["username"],
        "role": session["role"],
        "roles": session.get("roles", [session["role"]]),
        "can_edit": _can_edit_check(session),
        "led_unit_ids": led_unit_ids,
        "own_university": _own_university(session, data),
    }


@router.get("/api/status")
def status(session: dict = Depends(_require_auth)):
    data = load_data()
    return {
        "last_sync": data.get("last_sync"),
        "people": len(data.get("people", [])),
        "units": len(data.get("units", [])),
        "memberships": len(data.get("memberships", [])),
    }


@router.get("/api/people")
def get_people(session: dict = Depends(_require_auth)):
    data = load_data()
    units_by_id = {u["id"]: u for u in data.get("units", [])}
    units_by_person: dict = {}
    for m in data.get("memberships", []):
        if m["person_id"] is not None:
            units_by_person.setdefault(m["person_id"], []).append(m["unit_id"])

    result = []
    for p in data.get("people", []):
        unit_names = [units_by_id[uid]["name"] for uid in units_by_person.get(p["id"], []) if uid in units_by_id]
        result.append({**p, "units": unit_names})
    return result


@router.get("/api/units")
def get_units(session: dict = Depends(_require_auth), university: str = Query("")):
    data = load_data()
    people_by_id = {p["id"]: p for p in data.get("people", [])}
    return _build_unit_tree(data.get("units", []), data.get("memberships", []), people_by_id, university or None)


@router.get("/api/universities")
def get_universities(session: dict = Depends(_require_auth)):
    data = load_data()
    counts: dict = {}
    for p in data.get("people", []):
        if p.get("university"):
            counts[p["university"]] = counts.get(p["university"], 0) + 1
    overrides = data.get("university_overrides", {})
    return [
        {
            "code": code,
            "name": info["name"],
            "country": info["country"],
            "website": overrides.get(code, {}).get("website", info["website"]),
            "staff_count": counts.get(code, 0),
        }
        for code, info in sorted(UNIVERSITIES.items())
    ]


# The static UNIVERSITIES table above has no website filled in yet; editing one
# is restricted to content_manager/superuser, same as creating people/units.
class UniversityUpdate(BaseModel):
    website: str = ""


@router.put("/api/universities/{code}")
def update_university(code: str, body: UniversityUpdate, session: dict = Depends(_require_content_manager)):
    if code not in UNIVERSITIES:
        raise HTTPException(status_code=404, detail="Unknown university")
    data = load_data()

    # A content_manager may only edit their own university's website;
    # superuser is unrestricted.
    if "superuser" not in set(_user_roles(session)) and code != _own_university(session, data):
        raise HTTPException(status_code=403, detail="Content managers can only edit their own university's website")

    website = body.website.strip()
    # Only http(s) links are allowed — anything else (e.g. a "javascript:"
    # URI) would run as code when someone clicks the rendered link.
    if website and not website.lower().startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="Website must start with http:// or https://")

    overrides = data.setdefault("university_overrides", {})
    overrides[code] = {"website": website}
    save_data(data)
    return {"ok": True, "code": code, "website": overrides[code]["website"]}


# ---------------------------------------------------------------------------
# Create person / unit — content_manager and superuser only
# ---------------------------------------------------------------------------

class PersonUnitAssignment(BaseModel):
    unit_id: int
    role: str = ""


class PersonCreate(BaseModel):
    first_name: str
    family_name: str
    email: str = ""
    phone: str = ""
    position: str = ""
    university: str = ""
    units: list[PersonUnitAssignment] = []


class UnitCreate(BaseModel):
    name: str
    parent_id: int | None = None
    university: str = ""
    leaders: list[str] = []


@router.post("/api/people")
def create_person(body: PersonCreate, session: dict = Depends(_require_content_manager)):
    first_name = body.first_name.strip()
    family_name = body.family_name.strip()
    if not first_name or not family_name:
        raise HTTPException(status_code=400, detail="First name and family name are required")
    if body.university and body.university not in UNIVERSITIES:
        raise HTTPException(status_code=400, detail=f"Unknown university: {body.university}")

    data = load_data()

    # A content_manager may only add people to their own university —
    # otherwise they could plant a fabricated entry under a university they
    # don't manage; superuser is unrestricted.
    if "superuser" not in set(_user_roles(session)) and body.university != _own_university(session, data):
        raise HTTPException(status_code=403, detail="Content managers can only add people to their own university")

    unit_ids = {u["id"] for u in data.get("units", [])}
    for assignment in body.units:
        if assignment.unit_id not in unit_ids:
            raise HTTPException(status_code=400, detail=f"Unknown unit: {assignment.unit_id}")

    new_id = max([p["id"] for p in data.get("people", [])], default=0) + 1
    person = {
        "id": new_id,
        "first_name": first_name,
        "family_name": family_name,
        "email": body.email.strip(),
        "phone": body.phone.strip(),
        "position": body.position.strip(),
        "university": body.university,
        "university_name": UNIVERSITIES.get(body.university, {}).get("name", ""),
    }
    data.setdefault("people", []).append(person)
    seen_units = set()
    for assignment in body.units:
        if assignment.unit_id in seen_units:
            continue
        seen_units.add(assignment.unit_id)
        data.setdefault("memberships", []).append({
            "person_id": new_id,
            "unit_id": assignment.unit_id,
            "role": assignment.role.strip(),
        })
    save_data(data)
    return {"ok": True, "id": new_id}


# ---------------------------------------------------------------------------
# Edit / delete an existing person — content_manager (own university only)
# and superuser (any university).
# ---------------------------------------------------------------------------

class PersonUpdate(BaseModel):
    first_name: str
    family_name: str
    email: str = ""
    phone: str = ""
    position: str = ""
    university: str = ""
    units: list[PersonUnitAssignment] = []


def _find_person_or_404(data: dict, person_id: int) -> dict:
    person = next((p for p in data.get("people", []) if p["id"] == person_id), None)
    if not person:
        raise HTTPException(status_code=404, detail="Person not found")
    return person


@router.get("/api/people/{person_id}")
def get_person(person_id: int, session: dict = Depends(_require_content_manager)):
    data = load_data()
    person = _find_person_or_404(data, person_id)
    _require_person_edit_access(person, session, data)
    memberships = [
        {"unit_id": m["unit_id"], "role": m.get("role", "")}
        for m in data.get("memberships", [])
        if m["person_id"] == person_id
    ]
    return {**person, "memberships": memberships}


@router.put("/api/people/{person_id}")
def update_person(person_id: int, body: PersonUpdate, session: dict = Depends(_require_content_manager)):
    data = load_data()
    person = _find_person_or_404(data, person_id)
    _require_person_edit_access(person, session, data)

    first_name = body.first_name.strip()
    family_name = body.family_name.strip()
    if not first_name or not family_name:
        raise HTTPException(status_code=400, detail="First name and family name are required")
    if body.university and body.university not in UNIVERSITIES:
        raise HTTPException(status_code=400, detail=f"Unknown university: {body.university}")

    # A content_manager's edit scope is their own university, so they may not
    # use an edit to move someone out of it; superuser is unrestricted.
    if "superuser" not in set(_user_roles(session)) and body.university != _own_university(session, data):
        raise HTTPException(status_code=403, detail="Content managers cannot move a person to a different university")

    unit_ids = {u["id"] for u in data.get("units", [])}
    for assignment in body.units:
        if assignment.unit_id not in unit_ids:
            raise HTTPException(status_code=400, detail=f"Unknown unit: {assignment.unit_id}")

    person["first_name"] = first_name
    person["family_name"] = family_name
    person["email"] = body.email.strip()
    person["phone"] = body.phone.strip()
    person["position"] = body.position.strip()
    person["university"] = body.university
    person["university_name"] = UNIVERSITIES.get(body.university, {}).get("name", "")

    data["memberships"] = [m for m in data.get("memberships", []) if m["person_id"] != person_id]
    seen_units = set()
    for assignment in body.units:
        if assignment.unit_id in seen_units:
            continue
        seen_units.add(assignment.unit_id)
        data["memberships"].append({
            "person_id": person_id,
            "unit_id": assignment.unit_id,
            "role": assignment.role.strip(),
        })

    save_data(data)
    return {"ok": True, "id": person_id}


@router.delete("/api/people/{person_id}")
def delete_person(person_id: int, session: dict = Depends(_require_content_manager)):
    data = load_data()
    person = _find_person_or_404(data, person_id)
    _require_person_edit_access(person, session, data)

    data["people"] = [p for p in data.get("people", []) if p["id"] != person_id]
    data["memberships"] = [m for m in data.get("memberships", []) if m["person_id"] != person_id]
    save_data(data)
    return {"ok": True, "id": person_id}


@router.post("/api/units")
def create_unit(body: UnitCreate, session: dict = Depends(_require_auth)):
    roles = set(_user_roles(session))
    data = load_data()
    units_by_id = {u["id"]: u for u in data.get("units", [])}

    if _CONTENT_MANAGER_ROLES & roles:
        pass  # content_manager/superuser may create anywhere, including top-level units
    elif "wp_leader" in roles:
        if body.parent_id is None:
            raise HTTPException(status_code=403, detail="WP leaders can only add subunits under a unit they lead, not top-level units")
        if body.parent_id not in units_by_id:
            raise HTTPException(status_code=400, detail="Unknown parent unit")
        if not _leads_unit_or_ancestor(session.get("username", ""), body.parent_id, units_by_id):
            raise HTTPException(status_code=403, detail="You can only add subunits within a work package you lead")
    else:
        raise HTTPException(status_code=403, detail="content_manager, superuser, or wp_leader role required")

    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Unit name is required")
    if body.university and body.university not in UNIVERSITIES:
        raise HTTPException(status_code=400, detail=f"Unknown university: {body.university}")
    if body.parent_id is not None and body.parent_id not in units_by_id:
        raise HTTPException(status_code=400, detail="Unknown parent unit")

    new_id = max([u["id"] for u in data.get("units", [])], default=0) + 1
    unit = {
        "id": new_id,
        "name": name,
        "parent_id": body.parent_id,
        "university": body.university,
        "university_name": UNIVERSITIES.get(body.university, {}).get("name", ""),
        "leaders": sorted({e.strip().lower() for e in body.leaders if e.strip()}),
    }
    data.setdefault("units", []).append(unit)
    save_data(data)
    return {"ok": True, "id": new_id}


def _unit_descendant_ids(unit_id: int, units: list) -> set[int]:
    """Every unit nested (at any depth) under `unit_id`, not including itself."""
    children: dict = {}
    for u in units:
        pid = u.get("parent_id")
        if pid is not None:
            children.setdefault(pid, []).append(u["id"])
    out: set[int] = set()
    stack = [unit_id]
    while stack:
        current = stack.pop()
        for child_id in children.get(current, []):
            if child_id not in out:
                out.add(child_id)
                stack.append(child_id)
    return out


def _require_unit_edit_access(unit_id: int, session: dict, units_by_id: dict) -> None:
    roles = set(_user_roles(session))
    if _CONTENT_MANAGER_ROLES & roles:
        return
    if "wp_leader" in roles and _leads_unit_or_ancestor(session.get("username", ""), unit_id, units_by_id):
        return
    raise HTTPException(status_code=403, detail="content_manager, superuser, or a work package leader for this unit is required")


class UnitMemberAssignment(BaseModel):
    person_id: int
    role: str = ""


# Editing a unit (rename, reparent, set leaders, set direct members) is open
# to content_manager and superuser for any unit, and to a wp_leader for a unit
# they lead or that sits under one of their ancestors — mirroring the scope
# create_unit already uses for adding subunits.
#
# Restructuring a unit's children (attaching existing units as subunits,
# detaching subunits to top-level, or creating new subunits inline) is
# content_manager/superuser only. These are sent as deltas rather than a full
# child list so that a client viewing a university-filtered (pruned) tree
# can't silently detach children it never saw.
class UnitEditUpdate(BaseModel):
    name: str
    parent_id: int | None = None
    leaders: list[str] = []
    members: list[UnitMemberAssignment] = []
    add_subunit_ids: list[int] = []
    remove_subunit_ids: list[int] = []
    new_subunit_names: list[str] = []


@router.put("/api/units/{unit_id}")
def update_unit(unit_id: int, body: UnitEditUpdate, session: dict = Depends(_require_auth)):
    roles = set(_user_roles(session))
    data = load_data()
    units = data.get("units", [])
    units_by_id = {u["id"]: u for u in units}
    unit = units_by_id.get(unit_id)
    if not unit:
        raise HTTPException(status_code=404, detail="Unit not found")

    is_privileged = bool(_CONTENT_MANAGER_ROLES & roles)
    _require_unit_edit_access(unit_id, session, units_by_id)

    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Unit name is required")

    current_parent = unit.get("parent_id")
    new_parent = body.parent_id
    if new_parent != current_parent:
        if new_parent is not None and new_parent not in units_by_id:
            raise HTTPException(status_code=400, detail="Unknown parent unit")
        if new_parent is not None and (new_parent == unit_id or new_parent in _unit_descendant_ids(unit_id, units)):
            raise HTTPException(status_code=400, detail="A unit cannot be moved under itself or one of its own subunits")
        if not is_privileged:
            if new_parent is None:
                raise HTTPException(status_code=403, detail="WP leaders cannot make a unit top-level")
            if not _leads_unit_or_ancestor(session.get("username", ""), new_parent, units_by_id):
                raise HTTPException(status_code=403, detail="You can only move a unit under a work package you lead")

    person_ids = {p["id"] for p in data.get("people", [])}
    for assignment in body.members:
        if assignment.person_id not in person_ids:
            raise HTTPException(status_code=400, detail=f"Unknown person: {assignment.person_id}")

    # Subunit restructuring — validated in full before anything is mutated.
    add_ids = list(dict.fromkeys(body.add_subunit_ids))
    remove_ids = list(dict.fromkeys(body.remove_subunit_ids))
    new_names = [n.strip() for n in body.new_subunit_names if n.strip()]
    if (add_ids or remove_ids or new_names) and not is_privileged:
        raise HTTPException(status_code=403, detail="Only content managers or superusers can add or remove subunits here")
    if set(add_ids) & set(remove_ids):
        raise HTTPException(status_code=400, detail="A unit cannot be both added and removed as a subunit")
    # The unit itself plus every unit above it once its (possibly new) parent
    # is applied — none of these may become its subunit, or the tree would loop.
    ancestors = {unit_id} | (set(_unit_ancestor_ids(new_parent, units_by_id)) if new_parent is not None else set())
    for cid in add_ids:
        if cid not in units_by_id:
            raise HTTPException(status_code=400, detail=f"Unknown unit: {cid}")
        if cid in ancestors:
            raise HTTPException(status_code=400, detail=f"'{units_by_id[cid].get('name', cid)}' cannot be a subunit of this unit: it is this unit or one of its parents")
    for cid in remove_ids:
        if cid not in units_by_id or units_by_id[cid].get("parent_id") != unit_id:
            raise HTTPException(status_code=400, detail=f"Unit {cid} is not a subunit of this unit")

    unit["name"] = name
    unit["parent_id"] = new_parent
    unit["leaders"] = sorted({e.strip().lower() for e in body.leaders if e.strip()})

    for cid in add_ids:
        units_by_id[cid]["parent_id"] = unit_id
    # Detached subunits keep their own children and members and become
    # top-level, matching what delete_unit does to a deleted unit's children.
    for cid in remove_ids:
        units_by_id[cid]["parent_id"] = None
    next_id = max([u["id"] for u in units], default=0) + 1
    for sub_name in new_names:
        units.append({
            "id": next_id,
            "name": sub_name,
            "parent_id": unit_id,
            "university": "",
            "university_name": "",
            "leaders": [],
        })
        next_id += 1

    # Replace only THIS unit's direct memberships — memberships this person
    # holds in other units are untouched.
    data["memberships"] = [m for m in data.get("memberships", []) if m["unit_id"] != unit_id]
    seen_people = set()
    for assignment in body.members:
        if assignment.person_id in seen_people:
            continue
        seen_people.add(assignment.person_id)
        data["memberships"].append({
            "person_id": assignment.person_id,
            "unit_id": unit_id,
            "role": assignment.role.strip(),
        })

    save_data(data)
    return {"ok": True, "id": unit_id}


# Display order of units is their order in data["units"]: _build_unit_tree
# keeps list order for both top-level units and each unit's subunits. Moving
# a unit therefore swaps it with its neighbouring sibling in that list, so no
# separate "order" field is needed and the JSON import (which updates units in
# place and appends new ones) keeps the chosen order. Superuser only.
class UnitMove(BaseModel):
    direction: str  # "up" or "down"


@router.post("/api/units/{unit_id}/move")
def move_unit(unit_id: int, body: UnitMove, session: dict = Depends(_require_superuser)):
    if body.direction not in ("up", "down"):
        raise HTTPException(status_code=400, detail="direction must be 'up' or 'down'")
    data = load_data()
    units = data.get("units", [])
    unit_ids = {u["id"] for u in units}

    # Siblings share a parent; top-level units (no parent, or a parent that no
    # longer exists — the tree builder treats those as roots too) are siblings
    # when they share a university, matching the per-university grouping of
    # the Units view.
    def sibling_group(u):
        pid = u.get("parent_id")
        if pid and pid in unit_ids:
            return ("parent", pid)
        return ("root", u.get("university") or "")

    idx = next((i for i, u in enumerate(units) if u["id"] == unit_id), None)
    if idx is None:
        raise HTTPException(status_code=404, detail="Unit not found")

    group = sibling_group(units[idx])
    positions = [i for i, u in enumerate(units) if sibling_group(u) == group]
    k = positions.index(idx)
    target = k - 1 if body.direction == "up" else k + 1
    if target < 0 or target >= len(positions):
        return {"ok": True, "id": unit_id, "moved": False}

    j = positions[target]
    units[idx], units[j] = units[j], units[idx]
    save_data(data)
    return {"ok": True, "id": unit_id, "moved": True}


@router.delete("/api/units/{unit_id}")
def delete_unit(unit_id: int, session: dict = Depends(_require_auth)):
    data = load_data()
    units = data.get("units", [])
    units_by_id = {u["id"]: u for u in units}
    if unit_id not in units_by_id:
        raise HTTPException(status_code=404, detail="Unit not found")

    _require_unit_edit_access(unit_id, session, units_by_id)

    # Direct subunits are promoted to top-level rather than cascade-deleted,
    # so removing a unit never silently destroys its children's own subtrees
    # or memberships — only this unit's own direct memberships are dropped.
    for u in units:
        if u.get("parent_id") == unit_id:
            u["parent_id"] = None

    data["units"] = [u for u in units if u["id"] != unit_id]
    data["memberships"] = [m for m in data.get("memberships", []) if m["unit_id"] != unit_id]
    save_data(data)
    return {"ok": True, "id": unit_id}


# ---------------------------------------------------------------------------
# Self-service profile — any authenticated user can view/edit their OWN
# directory entry, matched by email == login username. No role restriction:
# this is not the content_manager/superuser create-anyone flow above.
# ---------------------------------------------------------------------------

class MyProfileUpdate(BaseModel):
    first_name: str
    family_name: str
    phone: str = ""
    position: str = ""
    # The university drives every per-university permission (Directory,
    # UNIGRACON, Mobility Planner, Gloria), so only a superuser may change their
    # own here; everyone else's is set through the scoped person-edit endpoint.
    # Units can be edited by everyone. None = keep the current value.
    university: str | None = None
    units: list[PersonUnitAssignment] | None = None


def _find_person_by_email(data: dict, email: str) -> dict | None:
    email_lower = email.lower()
    return next((p for p in data.get("people", []) if p.get("email", "").lower() == email_lower), None)


@router.get("/api/my-profile")
def get_my_profile(session: dict = Depends(_require_auth)):
    username = session.get("username", "")
    if not username or username == "guest":
        raise HTTPException(status_code=404, detail="No directory profile found")

    data = load_data()
    person = _find_person_by_email(data, username)
    if not person:
        raise HTTPException(status_code=404, detail="No directory profile found")

    all_units = data.get("units", [])
    unit_names = {u["id"]: u.get("name", "") for u in all_units}
    memberships = [
        {"unit_id": m["unit_id"], "unit_name": unit_names.get(m["unit_id"], ""), "role": m.get("role", "")}
        for m in data.get("memberships", [])
        if m["person_id"] == person["id"]
    ]
    return {**person, "memberships": memberships, "unit_tree": _unit_name_tree(all_units)}


def _unit_name_tree(units: list) -> list:
    """Units as a names-only tree (no members), so users without Directory
    access can still pick their own units in the profile form."""
    ids = {u["id"] for u in units}
    children: dict = {}
    for u in units:
        parent = u.get("parent_id") if u.get("parent_id") in ids else None
        children.setdefault(parent, []).append(u)

    def build(parent, seen):
        return [
            {"id": u["id"], "name": u.get("name", ""), "subunits": build(u["id"], seen | {u["id"]})}
            for u in children.get(parent, []) if u["id"] not in seen
        ]
    return build(None, frozenset())


@router.put("/api/my-profile")
def update_my_profile(body: MyProfileUpdate, session: dict = Depends(_require_auth)):
    username = session.get("username", "")
    if not username or username == "guest":
        raise HTTPException(status_code=403, detail="Authentication required")

    first_name = body.first_name.strip()
    family_name = body.family_name.strip()
    if not first_name or not family_name:
        raise HTTPException(status_code=400, detail="First name and family name are required")
    if body.university and body.university not in UNIVERSITIES:
        raise HTTPException(status_code=400, detail=f"Unknown university: {body.university}")

    data = load_data()
    person = _find_person_by_email(data, username)
    if not person:
        raise HTTPException(status_code=404, detail="No directory profile found for your account")

    is_superuser = "superuser" in set(_user_roles(session))
    if not is_superuser and body.university is not None and body.university != (person.get("university") or ""):
        raise HTTPException(status_code=403, detail="Your university can only be changed by a content manager of your university or a superuser")

    unit_ids = {u["id"] for u in data.get("units", [])}
    for assignment in body.units or []:
        if assignment.unit_id not in unit_ids:
            raise HTTPException(status_code=400, detail=f"Unknown unit: {assignment.unit_id}")

    person["first_name"] = first_name
    person["family_name"] = family_name
    person["phone"] = body.phone.strip()
    person["position"] = body.position.strip()
    # A non-superuser reaching this point submitted their unchanged university (or none).
    if is_superuser and body.university is not None:
        person["university"] = body.university
        person["university_name"] = UNIVERSITIES.get(body.university, {}).get("name", "")

    if body.units is not None:
        # Replace this person's memberships wholesale with the submitted set
        data["memberships"] = [m for m in data.get("memberships", []) if m["person_id"] != person["id"]]
        seen_units = set()
        for assignment in body.units:
            if assignment.unit_id in seen_units:
                continue
            seen_units.add(assignment.unit_id)
            data["memberships"].append({
                "person_id": person["id"],
                "unit_id": assignment.unit_id,
                "role": assignment.role.strip(),
            })

    save_data(data)
    return {"ok": True, "id": person["id"]}


# ---------------------------------------------------------------------------
# Bulk JSON import — superuser only. Merges an uploaded snapshot into the
# existing data.json rather than replacing it. Per-university exports share
# one global id space (a "WP3" unit or a person has the same id in every
# university's file and in data.json itself), and an export only lists the
# people/units relevant to that university — so a unit's parent, or a shared
# cross-institutional unit, is often already in data.json without appearing
# in the uploaded file at all. Ids are therefore matched first, falling back
# to name/email only for entries that predate this id scheme:
#   - a person/unit whose id already exists locally is updated in place
#   - otherwise a person is matched by email (case-insensitive), and a unit
#     by (name, university); a match updates that existing record in place
#   - otherwise it is added as new, keeping the id from the uploaded file
#     (not reassigned), so later imports referencing that id still resolve
#   - memberships are remapped through the id matches above and appended,
#     skipping any (person, unit, role) combination that already exists
# ---------------------------------------------------------------------------

class UnitImport(BaseModel):
    id: int
    name: str
    parent_id: int | None = None
    university: str = ""
    university_name: str = ""


class PersonImport(BaseModel):
    id: int
    first_name: str
    family_name: str
    email: str = ""
    phone: str = ""
    position: str = ""
    university: str = ""
    university_name: str = ""


class MembershipImport(BaseModel):
    person_id: int
    unit_id: int | None = None
    role: str = ""


class DataImport(BaseModel):
    people: list[PersonImport] = []
    units: list[UnitImport] = []
    memberships: list[MembershipImport] = []
    last_sync: str | None = None


@router.post("/api/import-json")
def import_json(body: DataImport, session: dict = Depends(_require_superuser)):
    person_ids = [p.id for p in body.people]
    if len(person_ids) != len(set(person_ids)):
        raise HTTPException(status_code=400, detail="Duplicate person id in people")
    unit_ids = [u.id for u in body.units]
    if len(unit_ids) != len(set(unit_ids)):
        raise HTTPException(status_code=400, detail="Duplicate unit id in units")

    data = load_data()
    people = data.setdefault("people", [])
    units = data.setdefault("units", [])
    memberships = data.setdefault("memberships", [])

    # A reference is valid if it resolves either within this upload or against
    # what's already stored — a partial, per-university export commonly omits
    # a shared parent/unit that a full export (or an earlier import) already
    # established locally.
    known_unit_ids = set(unit_ids) | {u["id"] for u in units}
    known_person_ids = set(person_ids) | {p["id"] for p in people}
    for u in body.units:
        if u.parent_id is not None and u.parent_id not in known_unit_ids:
            raise HTTPException(status_code=400, detail=f"Unit {u.id} references unknown parent_id {u.parent_id}")
    for m in body.memberships:
        if m.person_id not in known_person_ids:
            raise HTTPException(status_code=400, detail=f"Membership references unknown person_id {m.person_id}")
        if m.unit_id is not None and m.unit_id not in known_unit_ids:
            raise HTTPException(status_code=400, detail=f"Membership references unknown unit_id {m.unit_id}")

    # ---- merge units: matched by id first, then by (name, university) ----
    units_by_id = {u["id"]: u for u in units}
    units_by_key = {(u["name"].strip().lower(), u["university"]): u for u in units}
    unit_id_map: dict[int, int] = {}
    for u in body.units:
        existing = units_by_id.get(u.id) or units_by_key.get((u.name.strip().lower(), u.university))
        if existing:
            existing["name"] = u.name.strip()
            existing["university"] = u.university
            existing["university_name"] = UNIVERSITIES.get(u.university, {}).get("name", u.university_name)
            unit_id_map[u.id] = existing["id"]
        else:
            new_unit = {
                "id": u.id,
                "name": u.name.strip(),
                "parent_id": None,  # resolved below, once every unit has a final id
                "university": u.university,
                "university_name": UNIVERSITIES.get(u.university, {}).get("name", u.university_name),
                "leaders": [],  # not part of the external sync data; assigned locally via the UI
            }
            units.append(new_unit)
            units_by_id[new_unit["id"]] = new_unit
            units_by_key[(new_unit["name"].lower(), new_unit["university"])] = new_unit
            unit_id_map[u.id] = new_unit["id"]

    for u in body.units:
        if u.parent_id is None:
            continue
        target = units_by_id[unit_id_map[u.id]]
        resolved_parent = unit_id_map.get(u.parent_id, u.parent_id)
        if target.get("parent_id") is None:
            target["parent_id"] = resolved_parent

    # ---- merge people: matched by id first, then by email ----
    people_by_id = {p["id"]: p for p in people}
    people_by_email = {p["email"].strip().lower(): p for p in people if p.get("email")}
    person_id_map: dict[int, int] = {}
    for p in body.people:
        email_key = p.email.strip().lower()
        existing = people_by_id.get(p.id) or (people_by_email.get(email_key) if email_key else None)
        if existing:
            existing["first_name"] = p.first_name.strip()
            existing["family_name"] = p.family_name.strip()
            existing["email"] = p.email.strip()
            existing["phone"] = p.phone.strip()
            existing["position"] = p.position.strip()
            existing["university"] = p.university
            existing["university_name"] = UNIVERSITIES.get(p.university, {}).get("name", p.university_name)
            person_id_map[p.id] = existing["id"]
        else:
            new_person = {
                "id": p.id,
                "first_name": p.first_name.strip(),
                "family_name": p.family_name.strip(),
                "email": p.email.strip(),
                "phone": p.phone.strip(),
                "position": p.position.strip(),
                "university": p.university,
                "university_name": UNIVERSITIES.get(p.university, {}).get("name", p.university_name),
            }
            people.append(new_person)
            people_by_id[new_person["id"]] = new_person
            if email_key:
                people_by_email[email_key] = new_person
            person_id_map[p.id] = new_person["id"]

    # ---- merge memberships, skipping ones that already exist ----
    existing_membership_keys = {(m["person_id"], m["unit_id"], m.get("role", "")) for m in memberships}
    for m in body.memberships:
        resolved_person = person_id_map.get(m.person_id, m.person_id)
        resolved_unit = unit_id_map.get(m.unit_id, m.unit_id) if m.unit_id is not None else None
        key = (resolved_person, resolved_unit, m.role.strip())
        if key in existing_membership_keys:
            continue
        memberships.append({"person_id": resolved_person, "unit_id": resolved_unit, "role": m.role.strip()})
        existing_membership_keys.add(key)

    if body.last_sync is not None:
        data["last_sync"] = body.last_sync

    save_data(data)
    return {"ok": True, "people": len(people), "units": len(units), "memberships": len(memberships)}
