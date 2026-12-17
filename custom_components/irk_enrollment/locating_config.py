"""Wizard locating config: selected areas, adjacency, proxy locations.

Pure Python, no HA imports. This is the storage contract behind
Pete's Dec 15, 2026 decisions:

1. Room connections are built in the app UI wizard/admin form.
2. Proxy spots are at the intersection of two rooms or in one room;
   the same wizard can give precise x/y/z.
3. All HA areas are supported, with a subset selected in the wizard.
4. Sensors/automation building blocks consume this config.

Stored shape (schema version 1, HA ``.storage`` via the manager)::

    {"version": 1,
     "selected_area_ids": ["living_room", "kitchen", ...],
     "adjacency": [{"a": area_id, "b": area_id,
                    "type": "door"|"open"|"stair"|...,
                    "confirmed": true}],
     "proxy_locations": [{"proxy_id": opaque ref,
                          "mode": "room"|"intersection",
                          "room_ids": [area_id] or [area_id, area_id],
                          "x": float|null, "y": ..., "z": ...}],
     "proxy_adjustment_profiles": [{"id": slug, "name": str,
                                    "rssi_offset_db": float,
                                    "vertical_attenuation_db": float}],
     "proxy_adjustments": [{"proxy_id": opaque ref,
                            "profile_id": slug|null,
                            "rssi_offset_override_db": float|null,
                            "vertical_attenuation_override_db":
                                float|null}],
     "client_adjustment_profiles": [{"id": slug, "name": str,
                                     "kind": str, "model": str,
                                     "formula": "constant_db"|"power_law",
                                     "tx_offset_db": float,
                                     "scale": float, "exponent": float}],
     "client_adjustments": [{"device_ref": hashed ref,
                             "profile_id": slug|null,
                             "tx_offset_override_db": float|null}],
     "updated_at": iso8601 | null}

Client profiles are the mirror image for tracked devices (Pete
Dec 16, 2026: watch 264 ft from attic, phone 20 ft, both on the
desk). ``tx_offset_db`` is added to that client's effective RSSI
in IRK distance/classifier scoring only (Bermuda has no per-client
offset): positive means the client transmits weaker than Bermuda's
reference, so reported distance shrinks. A profile matches by
model substring first, then kind; per-device overrides win.

Adjustment profiles are device-type offsets (Pete Dec 16, 2026:
one ATOM profile reused by future ATOM proxies; later that day,
separate horizontal and vertical offsets). ``rssi_offset_db`` is
the horizontal/same-floor RSSI offset written through to
Bermuda's per-scanner ``rssi_offsets``. ``vertical_attenuation_db``
is cross-floor attenuation applied only by IRK floor-aware
distance/room scoring: positive values increase reported
cross-floor distance. Per-proxy overrides win over profile values.
Attic/global calibration is never touched by a profile.

Semantics:

- Only ``confirmed`` edges are trusted by the HMM. An unconfirmed
  edge is a suggestion; a pair with no edge at all is *unknown*
  (``adjacency_value`` returns ``None``), never "confirmed not
  adjacent" -- the irk-house-map format has no such state either.
- ``proxy_id`` is an opaque hashed reference (``proxy_<16 hex>``),
  never a scanner MAC: the panel and exports must not carry
  addresses. The manager resolves refs to live proxies server-side.
- Edge endpoints and proxy rooms must be in ``selected_area_ids``
  (the wizard selects areas first, then connects/places within the
  selection). Validation against live HA area/proxy ids happens in
  the manager, which passes the known sets in.
- Export to irk-house-map v1 (``config_to_house_map``) carries
  adjacency + proxy boundary/room/position semantics exactly;
  geometry is placeholder rectangles, labelled ``placeholder:
  true``, because the wizard has no floor plan. Import
  (``house_map_to_config``) extracts the same subset from a real
  map, matching rooms by ``ha_area_id`` first, then exact area
  name hint, and proxies by hashed scanner ref or exact name.
"""

from __future__ import annotations

import copy
import hashlib
import math
import re
from itertools import combinations
from typing import Any, Iterable, Mapping

try:  # package import inside HA; plain import in offline tests
    from .geometry_priors import validate_geometry_settings
    from .house_map import HouseMap, parse_house_map
except ImportError:  # pragma: no cover
    try:
        from geometry_priors import validate_geometry_settings  # type: ignore[no-redef]
    except ImportError:
        import importlib.util as _ilu
        import sys as _sys
        from pathlib import Path as _Path
        _spec = _ilu.spec_from_file_location(
            "geometry_priors",
            _Path(__file__).with_name("geometry_priors.py"),
        )
        _mod = _ilu.module_from_spec(_spec)
        _sys.modules["geometry_priors"] = _mod
        _spec.loader.exec_module(_mod)
        validate_geometry_settings = _mod.validate_geometry_settings  # type: ignore[no-redef]
    from house_map import HouseMap, parse_house_map  # type: ignore[no-redef]

SCHEMA_VERSION = 1
EDGE_TYPES = (
    "door",
    "open",
    "stair",
    "hatch",
    "elevator",
    "exterior",
    "virtual",
    "unknown",
)
_EDGE_ALIASES = {"stairs": "stair", "hallway": "open", "none": "unknown"}
PROXY_MODES = ("room", "intersection")
MAX_AREAS = 200
MAX_EDGES = 2000
MAX_PROXIES = 100
MAX_PROFILES = 50
OFFSET_MIN_DB = -60.0
OFFSET_MAX_DB = 60.0
_MAX_COORD = 10000.0
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]*$")


def proxy_ref(proxy_id: str) -> str:
    """Opaque panel/export reference for a live proxy id (a MAC)."""
    digest = hashlib.sha256(proxy_id.strip().lower().encode()).hexdigest()
    return f"proxy_{digest[:16]}"


def device_ref(device_key: str) -> str:
    """Opaque hashed reference for a tracked device key."""
    return hashlib.sha256(device_key.encode()).hexdigest()[:16]


def empty_config() -> dict:
    return {
        "version": SCHEMA_VERSION,
        "selected_area_ids": [],
        "adjacency": [],
        "proxy_locations": [],
        "proxy_adjustment_profiles": [],
        "proxy_adjustments": [],
        "client_adjustment_profiles": [],
        "client_adjustments": [],
        "geometry_priors": validate_geometry_settings(None),
        "updated_at": None,
    }


def _offset_db(value: Any, field: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a number or null")
    number = float(value)
    if not math.isfinite(number) or not OFFSET_MIN_DB <= number <= OFFSET_MAX_DB:
        raise ValueError(
            f"{field} must be {OFFSET_MIN_DB:g} to {OFFSET_MAX_DB:g} dB"
        )
    return round(number, 2)


CLIENT_FORMULAS = ("constant_db", "power_law")


def _client_scale(value: Any) -> float:
    if value is None:
        return 1.0
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("client_profile.scale must be a number")
    number = float(value)
    if not math.isfinite(number) or not 0.001 <= number <= 1000.0:
        raise ValueError("client_profile.scale must be 0.001 to 1000")
    return round(number, 6)


def _client_exponent(value: Any) -> float:
    if value is None:
        return 1.0
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("client_profile.exponent must be a number")
    number = float(value)
    if not math.isfinite(number) or not 0.2 <= number <= 2.0:
        raise ValueError("client_profile.exponent must be 0.2 to 2.0")
    return round(number, 4)


def _check_id(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} is required")
    text = value.strip()
    if len(text) > 128 or not _ID_RE.match(text):
        raise ValueError(f"{field} is invalid")
    return text


def _coord(value: Any, field: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a number or null")
    number = float(value)
    if not math.isfinite(number) or abs(number) > _MAX_COORD:
        raise ValueError(f"{field} is out of range")
    return round(number, 4)


def validate_locating_config(
    data: Any,
    *,
    known_area_ids: Iterable[str] | None = None,
    known_proxy_ids: Iterable[str] | None = None,
) -> dict:
    """Validate/normalize a locating config. Raises ValueError.

    Unknown fields are dropped. When ``known_area_ids`` /
    ``known_proxy_ids`` are given, every referenced id must exist
    (the manager passes live HA areas and hashed proxy refs).
    """
    if not isinstance(data, Mapping):
        raise ValueError("locating config must be a mapping")
    version = data.get("version", SCHEMA_VERSION)
    if version != SCHEMA_VERSION:
        raise ValueError("unsupported locating config version")
    known_areas = set(known_area_ids) if known_area_ids is not None else None
    known_proxies = (
        set(known_proxy_ids) if known_proxy_ids is not None else None
    )

    selected_in = data.get("selected_area_ids") or []
    if not isinstance(selected_in, list) or len(selected_in) > MAX_AREAS:
        raise ValueError("selected_area_ids must be a list of area ids")
    selected: list[str] = []
    for raw in selected_in:
        area_id = _check_id(raw, "selected_area_ids entry")
        if known_areas is not None and area_id not in known_areas:
            raise ValueError(f"unknown area id: {area_id}")
        if area_id not in selected:
            selected.append(area_id)
    selected_set = set(selected)

    adjacency_in = data.get("adjacency") or []
    if not isinstance(adjacency_in, list) or len(adjacency_in) > MAX_EDGES:
        raise ValueError("adjacency must be a list of edges")
    edges: dict[frozenset, dict] = {}
    for raw in adjacency_in:
        if not isinstance(raw, Mapping):
            raise ValueError("adjacency edge must be a mapping")
        a = _check_id(raw.get("a"), "adjacency.a")
        b = _check_id(raw.get("b"), "adjacency.b")
        if a == b:
            raise ValueError("adjacency edge endpoints must differ")
        for endpoint in (a, b):
            if known_areas is not None and endpoint not in known_areas:
                raise ValueError(f"unknown area id: {endpoint}")
            if selected_set and endpoint not in selected_set:
                raise ValueError(
                    f"adjacency area {endpoint} is not in the selected subset"
                )
        edge_type = raw.get("type") or "unknown"
        if not isinstance(edge_type, str):
            raise ValueError("adjacency.type must be a string")
        edge_type = _EDGE_ALIASES.get(edge_type.strip().lower(), edge_type.strip().lower())
        if edge_type not in EDGE_TYPES:
            raise ValueError(f"unknown adjacency type: {edge_type}")
        confirmed = raw.get("confirmed", False)
        if not isinstance(confirmed, bool):
            raise ValueError("adjacency.confirmed must be a boolean")
        # Canonical endpoint order; a later duplicate wins so the
        # wizard can re-save a pair with a new type/confirmed flag.
        first, second = sorted((a, b))
        edges[frozenset((a, b))] = {
            "a": first,
            "b": second,
            "type": edge_type,
            "confirmed": confirmed,
        }
    adjacency = sorted(edges.values(), key=lambda e: (e["a"], e["b"]))

    proxies_in = data.get("proxy_locations") or []
    if not isinstance(proxies_in, list) or len(proxies_in) > MAX_PROXIES:
        raise ValueError("proxy_locations must be a list")
    proxy_locations: dict[str, dict] = {}
    for raw in proxies_in:
        if not isinstance(raw, Mapping):
            raise ValueError("proxy location must be a mapping")
        pid = _check_id(raw.get("proxy_id"), "proxy_locations.proxy_id")
        if known_proxies is not None and pid not in known_proxies:
            raise ValueError(f"unknown proxy id: {pid}")
        mode = raw.get("mode")
        if mode not in PROXY_MODES:
            raise ValueError("proxy location mode must be room or intersection")
        room_ids_in = raw.get("room_ids") or []
        if not isinstance(room_ids_in, list):
            raise ValueError("proxy location room_ids must be a list")
        room_ids = [_check_id(r, "proxy location room_id") for r in room_ids_in]
        if len(set(room_ids)) != len(room_ids):
            raise ValueError("proxy location room_ids must be distinct")
        want = 1 if mode == "room" else 2
        if len(room_ids) != want:
            raise ValueError(
                f"proxy location mode {mode} needs exactly {want} room(s)"
            )
        for room_id in room_ids:
            if known_areas is not None and room_id not in known_areas:
                raise ValueError(f"unknown area id: {room_id}")
            if selected_set and room_id not in selected_set:
                raise ValueError(
                    f"proxy room {room_id} is not in the selected subset"
                )
        proxy_locations[pid] = {
            "proxy_id": pid,
            "mode": mode,
            "room_ids": room_ids,
            "x": _coord(raw.get("x"), "proxy location x"),
            "y": _coord(raw.get("y"), "proxy location y"),
            "z": _coord(raw.get("z"), "proxy location z"),
        }

    profiles_in = data.get("proxy_adjustment_profiles") or []
    if not isinstance(profiles_in, list) or len(profiles_in) > MAX_PROFILES:
        raise ValueError("proxy_adjustment_profiles must be a list")
    profiles: dict[str, dict] = {}
    for raw in profiles_in:
        if not isinstance(raw, Mapping):
            raise ValueError("adjustment profile must be a mapping")
        profile_id = _check_id(raw.get("id"), "profile.id")
        name = raw.get("name")
        if not isinstance(name, str) or not name.strip() or len(name) > 80:
            raise ValueError("profile.name is required")
        offset = _offset_db(raw.get("rssi_offset_db"), "profile.rssi_offset_db")
        if offset is None:
            raise ValueError("profile.rssi_offset_db is required")
        vertical = _offset_db(
            raw.get("vertical_attenuation_db"),
            "profile.vertical_attenuation_db",
        )
        profiles[profile_id] = {
            "id": profile_id,
            "name": name.strip(),
            "rssi_offset_db": offset,
            "vertical_attenuation_db": vertical or 0.0,
        }

    adjustments_in = data.get("proxy_adjustments") or []
    if not isinstance(adjustments_in, list) or len(adjustments_in) > MAX_PROXIES:
        raise ValueError("proxy_adjustments must be a list")
    adjustments: dict[str, dict] = {}
    for raw in adjustments_in:
        if not isinstance(raw, Mapping):
            raise ValueError("proxy adjustment must be a mapping")
        pid = _check_id(raw.get("proxy_id"), "proxy_adjustments.proxy_id")
        if known_proxies is not None and pid not in known_proxies:
            raise ValueError(f"unknown proxy id: {pid}")
        profile_id = raw.get("profile_id")
        if profile_id is not None:
            profile_id = _check_id(profile_id, "proxy_adjustments.profile_id")
            if profile_id not in profiles:
                raise ValueError(f"unknown adjustment profile: {profile_id}")
        override = _offset_db(
            raw.get("rssi_offset_override_db"),
            "proxy_adjustments.rssi_offset_override_db",
        )
        vertical_override = _offset_db(
            raw.get("vertical_attenuation_override_db"),
            "proxy_adjustments.vertical_attenuation_override_db",
        )
        if profile_id is None and override is None and vertical_override is None:
            continue  # no adjustment: drop rather than store a no-op
        adjustments[pid] = {
            "proxy_id": pid,
            "profile_id": profile_id,
            "rssi_offset_override_db": override,
            "vertical_attenuation_override_db": vertical_override,
        }

    client_profiles_in = data.get("client_adjustment_profiles") or []
    if not isinstance(client_profiles_in, list) \
            or len(client_profiles_in) > MAX_PROFILES:
        raise ValueError("client_adjustment_profiles must be a list")
    client_profiles: dict[str, dict] = {}
    for raw in client_profiles_in:
        if not isinstance(raw, Mapping):
            raise ValueError("client adjustment profile must be a mapping")
        profile_id = _check_id(raw.get("id"), "client_profile.id")
        name = raw.get("name")
        if not isinstance(name, str) or not name.strip() or len(name) > 80:
            raise ValueError("client_profile.name is required")
        kind = raw.get("kind") or ""
        model = raw.get("model") or ""
        if not isinstance(kind, str) or len(kind) > 40:
            raise ValueError("client_profile.kind is invalid")
        if not isinstance(model, str) or len(model) > 80:
            raise ValueError("client_profile.model is invalid")
        if not kind.strip() and not model.strip():
            raise ValueError(
                "client_profile needs a kind or model to match")
        formula = raw.get("formula") or "constant_db"
        if formula not in CLIENT_FORMULAS:
            raise ValueError(
                "client_profile.formula must be constant_db or power_law")
        tx_offset = _offset_db(
            raw.get("tx_offset_db"), "client_profile.tx_offset_db")
        if tx_offset is None:
            if formula == "constant_db":
                raise ValueError(
                    "client_profile.tx_offset_db is required")
            tx_offset = 0.0
        scale = _client_scale(raw.get("scale"))
        exponent = _client_exponent(raw.get("exponent"))
        client_profiles[profile_id] = {
            "id": profile_id,
            "name": name.strip(),
            "kind": kind.strip().lower(),
            "model": model.strip(),
            "formula": formula,
            "tx_offset_db": tx_offset,
            "scale": scale,
            "exponent": exponent,
        }

    client_adjustments_in = data.get("client_adjustments") or []
    if not isinstance(client_adjustments_in, list) \
            or len(client_adjustments_in) > MAX_PROXIES:
        raise ValueError("client_adjustments must be a list")
    client_adjustments: dict[str, dict] = {}
    for raw in client_adjustments_in:
        if not isinstance(raw, Mapping):
            raise ValueError("client adjustment must be a mapping")
        ref = _check_id(raw.get("device_ref"), "client_adjustments.device_ref")
        profile_id = raw.get("profile_id")
        if profile_id is not None:
            profile_id = _check_id(
                profile_id, "client_adjustments.profile_id")
            if profile_id not in client_profiles:
                raise ValueError(
                    f"unknown client adjustment profile: {profile_id}")
        override = _offset_db(
            raw.get("tx_offset_override_db"),
            "client_adjustments.tx_offset_override_db",
        )
        if profile_id is None and override is None:
            continue
        client_adjustments[ref] = {
            "device_ref": ref,
            "profile_id": profile_id,
            "tx_offset_override_db": override,
        }

    geometry_priors = validate_geometry_settings(data.get("geometry_priors"))
    updated_at = data.get("updated_at")
    if updated_at is not None and not isinstance(updated_at, str):
        raise ValueError("updated_at must be an ISO timestamp or null")
    return {
        "version": SCHEMA_VERSION,
        "selected_area_ids": selected,
        "adjacency": adjacency,
        "proxy_locations": sorted(
            proxy_locations.values(), key=lambda p: p["proxy_id"]
        ),
        "proxy_adjustment_profiles": sorted(
            profiles.values(), key=lambda p: p["id"]
        ),
        "proxy_adjustments": sorted(
            adjustments.values(), key=lambda p: p["proxy_id"]
        ),
        "client_adjustment_profiles": sorted(
            client_profiles.values(), key=lambda p: p["id"]
        ),
        "client_adjustments": sorted(
            client_adjustments.values(), key=lambda p: p["device_ref"]
        ),
        "geometry_priors": geometry_priors,
        "updated_at": updated_at,
    }


# -- adjacency queries ---------------------------------------------------


def confirmed_edges(config: Mapping) -> list[tuple[str, str]]:
    return [
        (e["a"], e["b"]) for e in config.get("adjacency", []) if e["confirmed"]
    ]


def adjacency_value(config: Mapping, a: str, b: str) -> bool | None:
    """True if confirmed-adjacent, else None (unknown/unconfirmed)."""
    if a == b:
        return None
    for edge in config.get("adjacency", []):
        if {edge["a"], edge["b"]} == {a, b} and edge["confirmed"]:
            return True
    return None


def unknown_pairs(config: Mapping) -> list[tuple[str, str]]:
    """Selected pairs with no confirmed edge: adjacency unknown."""
    confirmed = {frozenset(pair) for pair in confirmed_edges(config)}
    return [
        pair
        for pair in combinations(config.get("selected_area_ids", []), 2)
        if frozenset(pair) not in confirmed
    ]


def proxy_location_for(config: Mapping, pid: str) -> dict | None:
    for location in config.get("proxy_locations", []):
        if location["proxy_id"] == pid:
            return dict(location)
    return None


def proxy_adjustment_for(config: Mapping, pid: str) -> dict | None:
    for adjustment in config.get("proxy_adjustments", []):
        if adjustment["proxy_id"] == pid:
            return dict(adjustment)
    return None


def effective_proxy_offset_db(config: Mapping, pid: str) -> float:
    """Horizontal RSSI offset: override, then profile, else 0 dB."""
    adjustment = proxy_adjustment_for(config, pid)
    if adjustment is None:
        return 0.0
    override = adjustment.get("rssi_offset_override_db")
    if override is not None:
        return float(override)
    profile_id = adjustment.get("profile_id")
    for profile in config.get("proxy_adjustment_profiles", []):
        if profile["id"] == profile_id:
            return float(profile["rssi_offset_db"])
    return 0.0


def effective_proxy_vertical_attenuation_db(
    config: Mapping, pid: str
) -> float:
    """Cross-floor attenuation: override, then profile, else 0 dB.

    Positive attenuation is subtracted from effective RSSI only
    when candidate/device floor differs from proxy floor, which
    increases floor-aware reported distance.
    """
    adjustment = proxy_adjustment_for(config, pid)
    if adjustment is None:
        return 0.0
    override = adjustment.get("vertical_attenuation_override_db")
    if override is not None:
        return float(override)
    profile_id = adjustment.get("profile_id")
    for profile in config.get("proxy_adjustment_profiles", []):
        if profile["id"] == profile_id:
            return float(profile.get("vertical_attenuation_db") or 0.0)
    return 0.0


def floor_corrected_distance_ft(
    distance_ft: float,
    *,
    proxy_floor_id: str | None,
    room_floor_id: str | None,
    vertical_attenuation_db: float,
    path_loss_exponent: float = 3.0,
) -> float:
    """Apply cross-floor attenuation to a Bermuda distance.

    Bermuda distance follows ``10 ** ((ref - rssi) / (10*n))``.
    Subtracting attenuation from RSSI multiplies distance by
    ``10 ** (attenuation / (10*n))``. Unknown floors are not
    corrected: absence of floor data is not cross-floor evidence.
    """
    if (
        not proxy_floor_id
        or not room_floor_id
        or proxy_floor_id == room_floor_id
        or not vertical_attenuation_db
    ):
        return float(distance_ft)
    exponent = max(float(path_loss_exponent), 0.1)
    return float(distance_ft) * 10 ** (
        float(vertical_attenuation_db) / (10.0 * exponent)
    )


CLIENT_KIND_KEYWORDS = (
    ("watch", ("watch",)),
    ("tablet", ("tablet", "ipad")),
    ("phone", ("phone", "pixel", "iphone", "galaxy s", "galaxy z")),
)


def infer_client_kind(device_label: str) -> str:
    label = (device_label or "").lower()
    for kind, keywords in CLIENT_KIND_KEYWORDS:
        if any(keyword in label for keyword in keywords):
            return kind
    return ""


def _profile_transform(profile: Mapping) -> dict:
    return {
        "formula": profile.get("formula") or "constant_db",
        "tx_offset_db": float(profile.get("tx_offset_db") or 0.0),
        "scale": float(profile.get("scale") or 1.0),
        "exponent": float(profile.get("exponent") or 1.0),
    }


def effective_client_transform(
    config: Mapping,
    *,
    device_label: str = "",
    device_ref_value: str | None = None,
) -> dict | None:
    """Client distance transform: override, profile, model, kind.

    Returns None when no profile matches (identity). A per-device
    tx offset override is a constant_db transform.
    """
    profiles = {
        p["id"]: p
        for p in config.get("client_adjustment_profiles", [])
    }
    if device_ref_value:
        for adjustment in config.get("client_adjustments", []):
            if adjustment.get("device_ref") != device_ref_value:
                continue
            override = adjustment.get("tx_offset_override_db")
            if override is not None:
                return {
                    "formula": "constant_db",
                    "tx_offset_db": float(override),
                    "scale": 1.0,
                    "exponent": 1.0,
                }
            profile = profiles.get(adjustment.get("profile_id"))
            if profile is not None:
                return _profile_transform(profile)
    label = (device_label or "").lower()
    kind = infer_client_kind(device_label)
    model_match = None
    kind_match = None
    for profile in profiles.values():
        model = str(profile.get("model") or "").strip().lower()
        if model and model in label:
            # Longest model match wins: "galaxy watch ultra" is a
            # stronger claim than "galaxy".
            if model_match is None or len(model) > len(
                    str(model_match.get("model") or "")):
                model_match = profile
        elif kind and str(profile.get("kind") or "") == kind:
            # Prefer a pure kind profile over a model profile that
            # merely shares the kind.
            if kind_match is None or (
                    str(kind_match.get("model") or "").strip()
                    and not model):
                kind_match = profile
    chosen = model_match or kind_match
    return _profile_transform(chosen) if chosen else None


def effective_client_tx_offset_db(
    config: Mapping,
    *,
    device_label: str = "",
    device_ref_value: str | None = None,
) -> float:
    """Constant-dB component of the client transform (0 if none)."""
    transform = effective_client_transform(
        config, device_label=device_label,
        device_ref_value=device_ref_value)
    return float(transform["tx_offset_db"]) if transform else 0.0


def client_corrected_distance_ft(
    distance_ft: float,
    *,
    tx_offset_db: float = 0.0,
    transform: Mapping | None = None,
    path_loss_exponent: float = 3.0,
) -> float:
    """Map a Bermuda-reported distance to reference-client scale.

    constant_db: positive offset = weaker client = Bermuda
    overstates distance, corrected shrinks by
    ``10 ** (-offset / (10*n))``. Because Bermuda distance is
    exponential in RSSI, a constant TX-power difference is a
    constant multiplicative factor at every range.

    power_law: ``corrected = scale * reported ** exponent`` for
    clients whose ratio genuinely grows or shrinks with range
    (receiver-floor censoring, nonstandard advertising). Fitted
    Dec 17, 2026 on Pete's Galaxy Watch: exponent 1.003 across
    11 paired phone/watch medians, so constant_db won; the
    formula stays available for clients that need it.
    """
    distance = float(distance_ft)
    if transform is None:
        if not tx_offset_db:
            return distance
        transform = {"formula": "constant_db",
                     "tx_offset_db": float(tx_offset_db)}
    if transform.get("formula") == "power_law":
        scale = float(transform.get("scale") or 1.0)
        exponent = float(transform.get("exponent") or 1.0)
        if distance <= 0:
            return distance
        return scale * distance ** exponent
    offset = float(transform.get("tx_offset_db") or 0.0)
    if not offset:
        return distance
    exponent = max(float(path_loss_exponent), 0.1)
    return distance * 10 ** (-offset / (10.0 * exponent))


def client_raw_distance_ft(
    corrected_ft: float,
    *,
    transform: Mapping | None = None,
    path_loss_exponent: float = 3.0,
) -> float:
    """Inverse of client_corrected_distance_ft.

    Stored calibration windows stay in raw Bermuda scale so a
    profile change refits fingerprints instead of baking the old
    correction into the data; capture inverts before storing.
    """
    corrected = float(corrected_ft)
    if not transform:
        return corrected
    if transform.get("formula") == "power_law":
        scale = float(transform.get("scale") or 1.0)
        exponent = float(transform.get("exponent") or 1.0)
        if corrected <= 0 or scale <= 0 or not exponent:
            return corrected
        return (corrected / scale) ** (1.0 / exponent)
    offset = float(transform.get("tx_offset_db") or 0.0)
    if not offset:
        return corrected
    exponent = max(float(path_loss_exponent), 0.1)
    return corrected * 10 ** (offset / (10.0 * exponent))


def client_seed_suggestions() -> list[dict]:
    """Review-only seed: Galaxy Watch fitted Dec 17, 2026.

    Eleven paired phone/watch same-room medians (Living Room,
    Kitchen, Master Bedroom evening + overnight, office desk):
    watch/phone ratio median 12.6 = +33.0 dB at n=3. A power-law
    fit gave exponent 1.003, so the ratio does not grow with
    range; constant_db is the right formula and the Master
    Bedroom problem was the 90 ft censor discarding raw watch
    distances before correction, not nonlinearity.
    """
    return [{
        "id": "galaxy-watch",
        "name": "Galaxy Watch",
        "kind": "watch",
        "model": "Galaxy Watch",
        "formula": "constant_db",
        "tx_offset_db": 33.0,
        "scale": 1.0,
        "exponent": 1.0,
        "basis": ("11 paired phone/watch medians Dec 16-17, 2026, "
                  "ratio median 12.6; power-law exponent 1.003"),
        "confidence": "medium",
        "review_only": True,
    }]


def set_adjacency_edge(
    config: Mapping, a: str, b: str, *, adjacent: bool, edge_type: str = "unknown"
) -> dict:
    """Return a new config with one pair set confirmed or removed.

    ``adjacent=False`` removes the edge, returning the pair to
    unknown -- the format has no confirmed-not-adjacent state, and
    inventing one would silently wall off HMM transitions.
    """
    data = copy.deepcopy(dict(config))
    edges = [
        e
        for e in data.get("adjacency", [])
        if {e["a"], e["b"]} != {a, b}
    ]
    if adjacent:
        edges.append({"a": a, "b": b, "type": edge_type, "confirmed": True})
    data["adjacency"] = edges
    # Selecting the endpoints implicitly: a service call naming two
    # areas is an explicit statement both are locating rooms.
    selected = list(data.get("selected_area_ids") or [])
    for endpoint in (a, b):
        if endpoint not in selected:
            selected.append(endpoint)
    data["selected_area_ids"] = selected
    return validate_locating_config(data)


# -- irk-house-map export / import ---------------------------------------


def _map_id(text: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "_", text.lower()).strip("_-")
    return slug or "room"


def config_to_house_map(
    config: Mapping,
    *,
    areas: Mapping[str, Mapping] | None = None,
    proxies: Mapping[str, Mapping] | None = None,
    updated_at: str | None = None,
) -> dict:
    """Export wizard config as an irk-house-map v1 document.

    ``areas`` maps area_id -> {name, floor_id, floor_name,
    floor_level}; ``proxies`` maps proxy ref -> {name}. Adjacency,
    proxy room/intersection and precise x/y/z carry over exactly;
    room polygons are placeholder rectangles on a grid, labelled
    placeholder, because the wizard collects no geometry.
    """
    config = validate_locating_config(config)
    areas = areas or {}
    proxies = proxies or {}
    selected = config["selected_area_ids"]
    if not selected:
        raise ValueError("no selected areas to export")

    floors_by_id: dict[str, dict] = {}
    rooms = []
    used_room_ids: dict[str, str] = {}  # map room id -> area id
    area_to_room: dict[str, str] = {}
    for index, area_id in enumerate(selected):
        info = areas.get(area_id) or {}
        floor_key = str(info.get("floor_id") or "main")
        floor_map_id = _map_id(floor_key)
        if floor_map_id not in floors_by_id:
            level = info.get("floor_level")
            floors_by_id[floor_map_id] = {
                "id": floor_map_id,
                "name": str(info.get("floor_name") or "Main"),
                "level": int(level) if isinstance(level, int) else len(floors_by_id),
                "elevation_m": 0.0,
                "ha_floor_id": info.get("floor_id"),
                "placeholder": True,
                "notes": "Placeholder floor from wizard export.",
            }
        room_id = _map_id(area_id)
        suffix = 2
        while room_id in used_room_ids:
            room_id = f"{_map_id(area_id)}_{suffix}"
            suffix += 1
        used_room_ids[room_id] = area_id
        area_to_room[area_id] = room_id
        x0 = float(index * 5)
        rooms.append(
            {
                "id": room_id,
                "name": str(info.get("name") or area_id),
                "floor_id": floor_map_id,
                "kind": "enclosed",
                "ha_area_id": area_id,
                "ha_area_name_hint": str(info.get("name") or area_id),
                "polygon": {
                    "exterior": [
                        [x0, 0.0],
                        [x0 + 4.0, 0.0],
                        [x0 + 4.0, 4.0],
                        [x0, 4.0],
                        [x0, 0.0],
                    ]
                },
                "label_position": [x0 + 2.0, 2.0],
                "placeholder": True,
                "notes": "Placeholder rectangle; wizard collects no geometry.",
            }
        )

    transitions = []
    for index, edge in enumerate(config["adjacency"]):
        kind = edge["type"] if edge["type"] in EDGE_TYPES[:-1] else "virtual"
        transitions.append(
            {
                "id": f"tr_{index + 1}",
                "from_room_id": area_to_room[edge["a"]],
                "to_room_id": area_to_room[edge["b"]],
                "kind": kind,
                "bidirectional": True,
                "traversal_cost": 1.0,
                # Map semantics: placeholder == unconfirmed.
                "placeholder": not edge["confirmed"],
                "notes": "Adjacency from IRK Enrollment wizard.",
            }
        )

    map_proxies = []
    for index, location in enumerate(config["proxy_locations"]):
        info = proxies.get(location["proxy_id"]) or {}
        precise = [location["x"], location["y"], location["z"]]
        has_position = all(v is not None for v in precise)
        entry: dict[str, Any] = {
            "id": _map_id(location["proxy_id"]),
            "name": str(info.get("name") or location["proxy_id"]),
            "ha_scanner_id": None,
            "ha_area_id": location["room_ids"][0],
            "position": precise if has_position else [0.0, 0.0, 0.0],
            "boundary": location["mode"] == "intersection",
            "boundary_room_ids": [
                area_to_room[r] for r in location["room_ids"]
            ]
            if location["mode"] == "intersection"
            else [],
            "room_id": area_to_room[location["room_ids"][0]]
            if location["mode"] == "room"
            else None,
            "mount": "unknown",
            "placeholder": not has_position,
            "notes": (
                "Proxy location from IRK Enrollment wizard; "
                "ha_scanner_id intentionally omitted (address)."
            ),
        }
        map_proxies.append(entry)

    stamp = updated_at or config.get("updated_at") or "2026-12-15T00:00:00+00:00"
    document = {
        "format": "irk-house-map",
        "schema_version": "1.0.0",
        "metadata": {
            "map_id": "irk-enrollment-wizard-export",
            "name": "IRK Enrollment wizard export",
            "revision": 1,
            "created_at": stamp,
            "updated_at": stamp,
            "source": {"app": "irk_enrollment", "method": "manual"},
            "placeholder": True,
            "notes": (
                "Adjacency and proxy locations are wizard data; "
                "geometry is placeholder rectangles."
            ),
        },
        "coordinate_system": {
            "units": "m",
            "handedness": "right",
            "axes": {"x": "plan_right", "y": "plan_up", "z": "up"},
            "origin": {
                "description": "Placeholder origin; no surveyed geometry.",
                "anchor_room_id": rooms[0]["id"],
                "placeholder": True,
            },
            "frame_id": "irk-enrollment-wizard-frame",
            "north_offset_deg": None,
        },
        "floors": list(floors_by_id.values()),
        "rooms": rooms,
        "walls": [],
        "openings": [],
        "transitions": transitions,
        "proxies": map_proxies,
        "calibration_spots": [],
    }
    # Round-trip through the validator: an export that does not
    # parse is a bug here, not something to hand the panel.
    parse_house_map(document)
    return document


def house_map_to_config(
    house_map: HouseMap | Mapping | str,
    *,
    areas: Mapping[str, Mapping] | None = None,
    proxies: Mapping[str, Mapping] | None = None,
) -> tuple[dict, dict]:
    """Extract locating config from an irk-house-map document.

    Rooms match HA areas by ``ha_area_id``, else by exact
    ``ha_area_name_hint``/name against ``areas`` values. Proxies
    match by hashed scanner ref (``proxy_ref(ha_scanner_id)``) when
    the map carries one, else by exact name against ``proxies``
    values. Unmatched rooms/proxies are reported, never guessed.
    Returns ``(config, report)``.
    """
    parsed = (
        house_map
        if isinstance(house_map, HouseMap)
        else parse_house_map(house_map)
    )
    areas = areas or {}
    proxies = proxies or {}
    area_by_name = {
        str(info.get("name")): area_id
        for area_id, info in areas.items()
        if info.get("name")
    }
    room_to_area: dict[str, str] = {}
    unmatched_rooms: list[str] = []
    for room in parsed.rooms:
        area_id = None
        if room.ha_area_id and (not areas or room.ha_area_id in areas):
            area_id = room.ha_area_id
        else:
            hint = room.raw.get("ha_area_name_hint") or room.name
            area_id = area_by_name.get(str(hint)) or area_by_name.get(room.name)
        if area_id:
            room_to_area[room.id] = area_id
        else:
            unmatched_rooms.append(room.id)
    selected = sorted(set(room_to_area.values()))

    adjacency = []
    skipped_edges = 0
    for transition in parsed.transitions:
        a = room_to_area.get(transition.from_room_id)
        b = room_to_area.get(transition.to_room_id)
        if not a or not b or a == b:
            skipped_edges += 1
            continue
        adjacency.append(
            {
                "a": a,
                "b": b,
                "type": transition.kind,
                "confirmed": transition.confirmed,
            }
        )

    proxy_by_name = {
        str(info.get("name")): ref
        for ref, info in proxies.items()
        if info.get("name")
    }
    proxy_locations = []
    unmatched_proxies: list[str] = []
    for proxy in parsed.proxies:
        ref = None
        if proxy.ha_scanner_id:
            candidate = proxy_ref(proxy.ha_scanner_id)
            if not proxies or candidate in proxies:
                ref = candidate
        if ref is None:
            ref = proxy_by_name.get(proxy.name)
        if ref is None:
            unmatched_proxies.append(proxy.id)
            continue
        if proxy.boundary and len(proxy.boundary_room_ids) >= 2:
            room_ids = [
                room_to_area[r]
                for r in proxy.boundary_room_ids[:2]
                if r in room_to_area
            ]
            mode = "intersection"
            if len(room_ids) != 2:
                unmatched_proxies.append(proxy.id)
                continue
        elif proxy.room_id and proxy.room_id in room_to_area:
            room_ids = [room_to_area[proxy.room_id]]
            mode = "room"
        elif proxy.raw.get("ha_area_id") in selected:
            room_ids = [proxy.raw["ha_area_id"]]
            mode = "room"
        else:
            unmatched_proxies.append(proxy.id)
            continue
        position = proxy.position if not proxy.placeholder else (None, None, None)
        proxy_locations.append(
            {
                "proxy_id": ref,
                "mode": mode,
                "room_ids": room_ids,
                "x": position[0] if len(position) > 0 else None,
                "y": position[1] if len(position) > 1 else None,
                "z": position[2] if len(position) > 2 else None,
            }
        )

    config = validate_locating_config(
        {
            "version": SCHEMA_VERSION,
            "selected_area_ids": selected,
            "adjacency": adjacency,
            "proxy_locations": proxy_locations,
            "updated_at": None,
        }
    )
    report = {
        "matched_rooms": len(room_to_area),
        "unmatched_rooms": unmatched_rooms,
        "matched_proxies": len(proxy_locations),
        "unmatched_proxies": unmatched_proxies,
        "skipped_edges": skipped_edges,
        "warnings": list(parsed.warnings),
    }
    return config, report


def merge_config_into_map(
    map_document: Mapping,
    config: Mapping,
    *,
    areas: Mapping[str, Mapping] | None = None,
    proxies: Mapping[str, Mapping] | None = None,
) -> dict:
    """Apply wizard adjacency/proxy edits onto a stored real map.

    Rooms/floors/geometry/walls from the imported map survive;
    transitions are replaced by the wizard adjacency (matched by
    ha_area_id), and proxy boundary/room/position are updated for
    proxies matched by ref or name. Selected areas with no map room
    are ignored here (they have no geometry to attach to).
    """
    document = copy.deepcopy(dict(map_document))
    parsed = parse_house_map(document)
    config = validate_locating_config(config)
    room_by_area = {
        room.ha_area_id: room.id for room in parsed.rooms if room.ha_area_id
    }
    transitions = []
    for index, edge in enumerate(config["adjacency"]):
        a, b = room_by_area.get(edge["a"]), room_by_area.get(edge["b"])
        if not a or not b:
            continue
        kind = edge["type"] if edge["type"] in EDGE_TYPES[:-1] else "virtual"
        transitions.append(
            {
                "id": f"tr_wizard_{index + 1}",
                "from_room_id": a,
                "to_room_id": b,
                "kind": kind,
                "bidirectional": True,
                "traversal_cost": 1.0,
                "placeholder": not edge["confirmed"],
                "notes": "Adjacency from IRK Enrollment wizard.",
            }
        )
    document["transitions"] = transitions

    proxies = proxies or {}
    location_by_name = {}
    for location in config["proxy_locations"]:
        name = (proxies.get(location["proxy_id"]) or {}).get("name")
        if name:
            location_by_name[str(name)] = location
    for proxy in document.get("proxies") or []:
        location = None
        scanner = proxy.get("ha_scanner_id")
        if scanner:
            location = proxy_location_for(config, proxy_ref(scanner))
        if location is None:
            location = location_by_name.get(str(proxy.get("name")))
        if location is None:
            continue
        room_ids = [
            room_by_area[r] for r in location["room_ids"] if r in room_by_area
        ]
        if location["mode"] == "intersection" and len(room_ids) == 2:
            proxy["boundary"] = True
            proxy["boundary_room_ids"] = room_ids
            proxy["room_id"] = None
        elif room_ids:
            proxy["boundary"] = False
            proxy["boundary_room_ids"] = []
            proxy["room_id"] = room_ids[0]
        proxy["ha_area_id"] = location["room_ids"][0]
        if all(location[axis] is not None for axis in ("x", "y", "z")):
            proxy["position"] = [location["x"], location["y"], location["z"]]
            proxy["placeholder"] = False
    parse_house_map(document)
    return document
