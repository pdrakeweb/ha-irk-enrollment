"""Pure logic for IRK Enrollment. No Home Assistant imports.

Nothing in this module logs or persists key material. The captured IRK
exists only inside a Capture object in memory and is handed directly to
the Private BLE Device config flow by the caller.
"""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

VERIFICATIONS = ("verified", "unverified", "mismatch")
# Record-level verification states. "verified_by_tracking" is set after
# enrollment when live tracking proves the IRK resolves; it is never a
# station capture result, so it stays out of VERIFICATIONS above.
RECORD_VERIFICATIONS = VERIFICATIONS + ("verified_by_tracking",)
VERIFICATION_EVIDENCE = ("tracker_home", "bermuda")
# Tracking evidence must be this fresh to auto-verify an enrollment.
TRACKING_EVIDENCE_MAX_AGE_SECONDS = 30 * 60

VERIFICATION_HELP = (
    "Verification is the capture station's check during pairing: does "
    "the captured IRK resolve the Bluetooth address the device "
    "connected from? Android phones often connect from their identity "
    "address instead of a rotating one, so the check is inconclusive "
    "and the result is paired, unverified. That is a verification gap, "
    "not a failure. Live tracking is stronger evidence: if the "
    "Private BLE tracker reads home or Bermuda places the device in a "
    "room, the IRK is resolving the device's rotating advertisements, "
    "and the enrollment is marked verified by tracking automatically. "
    "To re-verify manually, forget the pairing on the device and run "
    "the ceremony again."
)
PROFILES = ("Heart Sensor", "Keyboard")

_MAC_RE = re.compile(r"^([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}$")
_HEX_RE = re.compile(r"^[0-9A-Fa-f]{32}$")


class CaptureError(ValueError):
    """Raised when a capture event payload is not usable.

    Messages never include payload values.
    """


@dataclass(frozen=True)
class Capture:
    """One validated capture event. Holds the IRK in memory only."""

    irk: str = field(repr=False)
    mac: str = field(repr=False)
    verification: str = "unverified"
    device_id: str | None = None

    def redacted(self) -> dict:
        """Safe-to-log summary. Contains no key material or address."""
        return {
            "verification": self.verification,
            "device_id_present": self.device_id is not None,
            "irk_present": bool(self.irk),
            "mac_present": bool(self.mac),
        }


def normalize_irk(value: object) -> str:
    """Validate an IRK and return it in a form Private BLE accepts.

    Accepts 32-character hex or base64 encoding 16 bytes. Raises
    CaptureError without echoing the value.
    """
    if not isinstance(value, str) or not value.strip():
        raise CaptureError("irk missing or not a string")
    text = value.strip()
    if _HEX_RE.match(text):
        if set(text) == {"0"}:
            raise CaptureError("irk is all zero (no identity key distributed)")
        return text.lower()
    try:
        decoded = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        raise CaptureError("irk is neither 32-char hex nor valid base64") from None
    if len(decoded) != 16:
        raise CaptureError("irk does not decode to 16 bytes")
    if not any(decoded):
        raise CaptureError("irk is all zero (no identity key distributed)")
    return text


def irk_byte_variants(value: str) -> list[str]:
    """Captured form first, byte-reversed hex second.

    Some stacks report identity keys little-endian. The reversed
    form is only ever offered to Private BLE validation, which
    accepts it only if it resolves a device Home Assistant can
    currently see, so trying it cannot enroll the wrong device.
    """
    variants = [value]
    try:
        raw = bytes.fromhex(value) if _HEX_RE.match(value) else base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        return variants
    if len(raw) == 16:
        reversed_hex = raw[::-1].hex()
        if reversed_hex not in variants:
            variants.append(reversed_hex)
    return variants


def private_ble_error_summary(errors: object) -> tuple[str, bool]:
    """Return (safe field=code summary, retryable) for flow errors.

    Private BLE validates by checking the device is currently
    broadcasting a resolvable address in range. A not-visible
    failure is transient (wake the device, move near a proxy);
    a format failure is not. Codes are safe to surface; values
    are never key material.
    """
    if not isinstance(errors, dict) or not errors:
        return "unknown error", True
    parts = []
    retryable = False
    for field, code in sorted(errors.items()):
        code_text = str(code)
        parts.append(f"{field}={code_text}")
        lowered = code_text.lower()
        if any(token in lowered for token in (
            "not_found", "no_match", "not_visible", "not_seen",
            "unknown", "unavailable",
        )):
            retryable = True
        if any(token in lowered for token in ("invalid", "format", "required")):
            retryable = False
    return ", ".join(parts), retryable


def parse_capture_event(data: object) -> Capture:
    """Validate an esphome.irk_captured event payload.

    Expected fields (irk-capture package): irk, mac, verification,
    device_id. Unknown extra fields are ignored.
    """
    if not isinstance(data, dict):
        raise CaptureError("event data is not a mapping")
    irk = normalize_irk(data.get("irk"))
    mac = data.get("mac")
    if not isinstance(mac, str) or not _MAC_RE.match(mac.strip()):
        raise CaptureError("mac missing or malformed")
    verification = data.get("verification", "unverified")
    if verification not in VERIFICATIONS:
        verification = "unverified"
    device_id = data.get("device_id")
    if device_id is not None and not isinstance(device_id, str):
        device_id = None
    return Capture(
        irk=irk,
        mac=mac.strip().upper(),
        verification=verification,
        device_id=device_id,
    )


def redact(value: object) -> object:
    """Recursively redact anything that looks like key material.

    Used for diagnostics. Keys named irk/mac/address/key/password/token
    are replaced, as are bare 32-char hex strings and MAC-shaped strings.
    """
    sensitive = ("irk", "mac", "address", "key", "password", "token", "secret")
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if any(word in str(k).lower() for word in sensitive):
                out[k] = "**REDACTED**"
            else:
                out[k] = redact(v)
        return out
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    if isinstance(value, str):
        if _HEX_RE.match(value.strip()) or _MAC_RE.match(value.strip()):
            return "**REDACTED**"
    return value


CONSENT_CHECKBOX_LABEL = "The device owner agreed to this enrollment."

CONSENT_SCOPE = (
    "Home Assistant will store the device's IRK (Identity Resolving "
    "Key) in Private BLE Device so Bermuda can detect which room the "
    "device is in, in this home only. Home Assistant admins and "
    "backups can recover the IRK. Deleting the Private BLE Device "
    "entry stops tracking immediately, but does not rotate the "
    "device's IRK; the key itself stays valid until the device "
    "identity rotates (new hardware, possibly a factory reset)."
)


@dataclass
class ConsentRecord:
    """Enrollment record. Contains no IRK and no identity address."""

    person_label: str
    device_label: str
    profile: str
    started_at: str
    outcome: str = "pending"
    finished_at: str | None = None
    verification: str | None = None
    verification_evidence: str | None = None
    verification_at: str | None = None
    scope: str = CONSENT_SCOPE

    @classmethod
    def start(
        cls, person_label: str, device_label: str, profile: str
    ) -> "ConsentRecord":
        if profile not in PROFILES:
            raise ValueError("unknown profile")
        if not person_label.strip() or not device_label.strip():
            raise ValueError("person and device labels are required")
        return cls(
            person_label=person_label.strip(),
            device_label=device_label.strip(),
            profile=profile,
            started_at=datetime.now(timezone.utc).isoformat(),
        )

    def finish(self, outcome: str, verification: str | None = None) -> None:
        self.outcome = outcome
        self.verification = verification
        self.finished_at = datetime.now(timezone.utc).isoformat()

    def as_dict(self) -> dict:
        return {
            "person_label": self.person_label,
            "device_label": self.device_label,
            "profile": self.profile,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "outcome": self.outcome,
            "verification": self.verification,
            "verification_evidence": self.verification_evidence,
            "verification_at": self.verification_at,
            "scope": self.scope,
        }


@dataclass
class Watchdog:
    """Advertising timeout logic, separated from HA timers for testing."""

    timeout_seconds: float
    armed_at: float | None = None

    def advertising_changed(self, is_on: bool, now: float) -> None:
        self.armed_at = now if is_on else None

    def expired(self, now: float) -> bool:
        return (
            self.armed_at is not None
            and self.timeout_seconds > 0
            and now - self.armed_at >= self.timeout_seconds
        )

    def seconds_remaining(self, now: float) -> float | None:
        if self.armed_at is None:
            return None
        return max(0.0, self.timeout_seconds - (now - self.armed_at))


# --- Admin panel payload shaping (pure, testable) ---------------------------
# Everything returned here is safe to send to the browser: labels, dates,
# outcomes and states only. No IRK, no device address, no key material.

MAX_LABEL_LENGTH = 80

CEREMONY_IDLE = "idle"
CEREMONY_WAITING = "waiting_for_station"
CEREMONY_ADVERTISING = "advertising"


def validate_start_request(data: object) -> tuple[str, str, str]:
    """Validate a panel/service start request server-side.

    Returns (person_label, device_label, profile). Raises ValueError with
    a message that never echoes submitted values beyond field names.
    Consent must be explicit boolean true.
    """
    if not isinstance(data, dict):
        raise ValueError("request must be a mapping")
    if data.get("consent_confirmed") is not True:
        raise ValueError(
            "consent_confirmed must be true: the device owner agreed "
            "to this enrollment"
        )
    person = data.get("person_label")
    device = data.get("device_label")
    profile = data.get("profile")
    if not isinstance(person, str) or not person.strip():
        raise ValueError("person_label is required")
    if not isinstance(device, str) or not device.strip():
        raise ValueError("device_label is required")
    if len(person.strip()) > MAX_LABEL_LENGTH:
        raise ValueError("person_label is too long")
    if len(device.strip()) > MAX_LABEL_LENGTH:
        raise ValueError("device_label is too long")
    if profile not in PROFILES:
        raise ValueError("profile must be Heart Sensor or Keyboard")
    return person.strip(), device.strip(), profile


def station_switch_action(
    mode: str | None,
    advertising: bool | None,
    toggle_available: bool,
    profile_ready: bool = True,
) -> str:
    """Next step to get a dual-mode station advertising for a ceremony.

    mode is "proxy", "capture", "unavailable", or None when the
    station has no firmware-mode entity (single-mode capture
    station: legacy advertising-only flow). Returns one of
    "ready", "press_toggle", "set_profile", "turn_advertising_on",
    "wait", "legacy", "fail_no_toggle".
    """
    if mode is None:
        return "ready" if advertising else "legacy"
    if mode == "proxy":
        return "press_toggle" if toggle_available else "fail_no_toggle"
    if mode == "capture":
        if not profile_ready:
            return "set_profile"
        if advertising:
            return "ready"
        if advertising is False:
            return "turn_advertising_on"
        return "wait"
    return "wait"


def derive_ceremony_state(
    pending: bool, waiting_for_station: bool, advertising: bool | None
) -> str:
    """Panel ceremony state from manager flags."""
    if pending and waiting_for_station:
        return CEREMONY_WAITING
    if pending or advertising:
        return CEREMONY_ADVERTISING
    return CEREMONY_IDLE


def status_payload(
    *,
    ceremony_state: str,
    advertising: bool | None,
    profile: str | None,
    station_available: bool,
    pending_person: str | None,
    pending_device: str | None,
    last_outcome: str | None,
    timeout_seconds_remaining: float | None,
    pending_profile: str | None = None,
    last_verification: str | None = None,
    last_person: str | None = None,
    last_device: str | None = None,
    last_finished_at: str | None = None,
    private_ble_loaded: bool = False,
    tracker_home: bool | None = None,
    bermuda_sensors_present: bool = False,
    last_verification_evidence: str | None = None,
    last_verification_at: str | None = None,
    firmware_mode: str | None = None,
) -> dict:
    """Shape the panel status response. Labels and states only."""
    return {
        "ceremony_state": ceremony_state,
        "advertising": advertising,
        "profile": profile if profile in PROFILES else None,
        "station_available": bool(station_available),
        "firmware_mode": firmware_mode if firmware_mode in (
            "proxy", "capture") else None,
        "pending_person": pending_person,
        "pending_device": pending_device,
        "last_outcome": last_outcome,
        "timeout_seconds_remaining": (
            None
            if timeout_seconds_remaining is None
            else round(max(0.0, timeout_seconds_remaining))
        ),
        "consent_label": CONSENT_CHECKBOX_LABEL,
        "consent_scope": CONSENT_SCOPE,
        "profiles": list(PROFILES),
        "pending_profile": (
            pending_profile if pending_profile in PROFILES else None
        ),
        "advertised_name": advertised_name(pending_profile or profile),
        "last_verification": (
            last_verification
            if last_verification in RECORD_VERIFICATIONS
            else None
        ),
        "last_verification_evidence": (
            last_verification_evidence
            if last_verification_evidence in VERIFICATION_EVIDENCE
            else None
        ),
        "last_verification_at": last_verification_at,
        "verification_help": VERIFICATION_HELP,
        "last_person": last_person,
        "last_device": last_device,
        "last_finished_at": last_finished_at,
        "private_ble_loaded": bool(private_ble_loaded),
        "tracker_home": tracker_home,
        "bermuda_sensors_present": bool(bermuda_sensors_present),
    }


def enrollment_rows(records: object) -> list[dict]:
    """Shape consent records for the panel table, newest first.

    Only person, device, profile, dates, outcome and verification are
    exposed. Any other stored field is dropped, so a future record field
    cannot leak key material into the panel by accident.
    """
    if not isinstance(records, list):
        return []
    rows = []
    for record in records:
        if not isinstance(record, dict):
            continue
        rows.append(
            {
                "person_label": str(record.get("person_label", "")),
                "device_label": str(record.get("device_label", "")),
                "profile": (
                    record.get("profile")
                    if record.get("profile") in PROFILES
                    else None
                ),
                "started_at": record.get("started_at"),
                "finished_at": record.get("finished_at"),
                "outcome": str(record.get("outcome", "")),
                "verification": (
                    record.get("verification")
                    if record.get("verification") in RECORD_VERIFICATIONS
                    else None
                ),
                "verification_evidence": (
                    record.get("verification_evidence")
                    if record.get("verification_evidence")
                    in VERIFICATION_EVIDENCE
                    else None
                ),
                "verification_at": (
                    record.get("verification_at")
                    if isinstance(record.get("verification_at"), str)
                    else None
                ),
            }
        )
    rows.reverse()
    return rows


# --- Wizard + locations shaping (pure, testable) ---------------------------

ADVERTISED_NAMES = {"Keyboard": "Logitech K380", "Heart Sensor": "IRK Capture"}

# Outcomes that end a ceremony without a usable enrollment. The wizard
# shows a retry page for these instead of the verify page.
RETRY_OUTCOMES = (
    "advertising_timeout",
    "station_unavailable",
    "stopped",
    "mismatch_recapture",
    "private_ble_validation_failed",
)


def advertised_name(profile: str | None) -> str | None:
    """Exact BLE name the station advertises for a profile."""
    return ADVERTISED_NAMES.get(profile or "")


def suggest_profile(device_label: str) -> str:
    """Suggest a capture profile from a device label.

    Android phones pair as Keyboard; Apple devices and watches pair as
    Heart Sensor. Unknown labels default to Keyboard; the operator can
    always change it in the wizard.
    """
    text = (device_label or "").lower()
    apple = ("iphone", "ipad", "apple", "watch", "airpods")
    if any(word in text for word in apple):
        return "Heart Sensor"
    return "Keyboard"


def wizard_stage(
    *,
    ceremony_state: str,
    last_outcome: str | None,
    outcome_is_new: bool,
) -> str:
    """Wizard page the panel should show for a ceremony state.

    Returns "wait" while a ceremony runs, "verify" when a fresh outcome
    enrolled (or already existed), "retry" for a fresh failure outcome,
    and "select" when idle with nothing new to show. The panel only
    auto-advances on these transitions; manual Back/Next stays local.
    """
    if ceremony_state in (CEREMONY_WAITING, CEREMONY_ADVERTISING):
        return "wait"
    if outcome_is_new and last_outcome:
        if last_outcome in RETRY_OUTCOMES or last_outcome.startswith(
            ("private_ble_abort_", "private_ble_validation_failed")
        ):
            # already_configured abort means the device is enrolled.
            if last_outcome == "private_ble_abort_already_configured":
                return "verify"
            return "retry"
        return "verify"
    return "select"


def verification_label(verification: str | None) -> str:
    """Plain-words verification result for the verify page."""
    return {
        "verified": "Verified: the station confirmed the key resolves "
        "the address the device connected from.",
        "unverified": "Paired, unverified: the station could not confirm "
        "during pairing that the key resolves the connecting address. "
        "That is a verification gap, not a failure; a home tracker "
        "below is evidence the key is valid.",
        "mismatch": "Mismatch: the captured key did not verify against "
        "the connecting address. Forget the pairing and capture again.",
        "verified_by_tracking": "Verified by tracking: live tracking "
        "proves the IRK resolves this device's rotating advertisements. "
        "That is stronger evidence than the station check during "
        "pairing.",
    }.get(verification or "", "Verification result not recorded.")


def _clean_str(value: object) -> str | None:
    return value[:MAX_LABEL_LENGTH] if isinstance(value, str) and value else None


def _clean_float(value: object, digits: int = 3) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return round(float(value), digits)


def _clean_prob_map(value: object) -> dict[str, float]:
    """Belief map {area_id or room name: probability}, sanitized."""
    if not isinstance(value, dict):
        return {}
    out = {}
    for key, prob in list(value.items())[:64]:
        cleaned = _clean_float(prob, 4)
        if isinstance(key, str) and key and cleaned is not None:
            out[key[:MAX_LABEL_LENGTH]] = min(max(cleaned, 0.0), 1.0)
    return out


def _clean_str_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [
        item[:MAX_LABEL_LENGTH]
        for item in value[:64]
        if isinstance(item, str) and item
    ]


def _clean_device_detection(value: object) -> list[dict]:
    """Per-device detection rows. No proxy health fields, no MACs."""
    if not isinstance(value, list):
        return []
    rows = []
    for item in value[:32]:
        if not isinstance(item, dict):
            continue
        name = _clean_str(item.get("proxy"))
        if not name:
            continue
        rows.append(
            {
                "proxy": name,
                "proxy_id": _clean_str(item.get("proxy_id")),
                "detection": item.get("detection")
                if item.get("detection")
                in ("heard", "not_heard", "no_recent_sighting")
                else None,
                "distance_available": bool(
                    item.get("distance_available")
                ),
                "raw_ft": _clean_float(item.get("raw_ft"), 1),
                "debounced_ft": _clean_float(item.get("debounced_ft"), 1),
                "floor_corrected_ft": _clean_float(
                    item.get("floor_corrected_ft"), 1
                ),
                "proxy_floor_id": _clean_str(item.get("proxy_floor_id")),
                "distance_floor_id": _clean_str(
                    item.get("distance_floor_id")
                ),
                "vertical_attenuation_db": _clean_float(
                    item.get("vertical_attenuation_db"), 1
                ),
                "confidence": _clean_float(item.get("confidence"), 3),
                "last_detected_age_s": _clean_float(
                    item.get("last_detected_age_s"), 1
                ),
            }
        )
    return rows


def location_rows(devices: object) -> list[dict]:
    """Shape IRK device locations for the panel, grouped by area.

    Input dicts come from the manager's registry join. Only display
    labels, area, distance, scanner, tracker state and timestamps are
    exposed; any other field (ids, addresses, keys) is dropped.
    Devices without Bermuda sensors sort last under "awaiting Bermuda".
    """
    if not isinstance(devices, list):
        return []
    rows = []
    for device in devices:
        if not isinstance(device, dict):
            continue
        area = device.get("area")
        if not isinstance(area, str) or area in ("unknown", "unavailable", ""):
            area = None
        distance = device.get("distance")
        if not isinstance(distance, (int, float)) or isinstance(distance, bool):
            distance = None
        rows.append(
            {
                "person_label": str(device.get("person_label") or ""),
                "device_label": str(device.get("device_label") or "IRK device"),
                "area": area,
                "floor": (
                    device.get("floor")
                    if isinstance(device.get("floor"), str)
                    and device.get("floor") not in ("unknown", "unavailable")
                    else None
                ),
                "distance": None if distance is None else round(float(distance), 1),
                "distance_unit": (
                    device.get("distance_unit")
                    if isinstance(device.get("distance_unit"), str)
                    else None
                ),
                "nearest_scanner": (
                    device.get("nearest_scanner")
                    if isinstance(device.get("nearest_scanner"), str)
                    and device.get("nearest_scanner")
                    not in ("unknown", "unavailable")
                    else None
                ),
                "tracker_state": (
                    device.get("tracker_state")
                    if device.get("tracker_state") in ("home", "not_home")
                    else None
                ),
                "bermuda_present": bool(device.get("bermuda_present")),
                "verification": (
                    device.get("verification")
                    if device.get("verification") in RECORD_VERIFICATIONS
                    else None
                ),
                "verification_evidence": (
                    device.get("verification_evidence")
                    if device.get("verification_evidence")
                    in VERIFICATION_EVIDENCE
                    else None
                ),
                "verification_at": (
                    device.get("verification_at")
                    if isinstance(device.get("verification_at"), str)
                    else None
                ),
                "last_updated": (
                    device.get("last_updated")
                    if isinstance(device.get("last_updated"), str)
                    else None
                ),
                # Classifier shadow mode (phase 2). Display only;
                # Bermuda area above stays authoritative.
                "classifier_room": (
                    device.get("classifier_room")
                    if isinstance(device.get("classifier_room"), str)
                    else None
                ),
                "classifier_confidence": (
                    round(float(device["classifier_confidence"]), 3)
                    if isinstance(
                        device.get("classifier_confidence"), (int, float)
                    )
                    and not isinstance(
                        device.get("classifier_confidence"), bool
                    )
                    else None
                ),
                "classifier_runner_up": (
                    device.get("classifier_runner_up")
                    if isinstance(device.get("classifier_runner_up"), str)
                    else None
                ),
                "classifier_model": (
                    device.get("classifier_model")
                    if device.get("classifier_model")
                    in ("bayes", "knn", "none", "hmm_bayes", "hmm_knn")
                    else None
                ),
                "classifier_agrees": (
                    device.get("classifier_agrees")
                    if isinstance(device.get("classifier_agrees"), bool)
                    else None
                ),
                "calibration_windows": (
                    int(device["calibration_windows"])
                    if isinstance(device.get("calibration_windows"), int)
                    else 0
                ),
                "debounced_distances": _debounced_rows(
                    device.get("debounced_distances")
                ),
                # HMM shadow payload (0.6.0). Belief/status/credible
                # set are experimental; Bermuda stays authoritative.
                "shadow": True,
                "experimental": True,
                "belief": _clean_prob_map(device.get("belief")),
                "belief_by_room": _clean_prob_map(
                    device.get("belief_by_room")
                ),
                "status": device.get("status")
                if device.get("status")
                in ("known", "between", "unknown", "outside", "stale")
                else None,
                "credible_set": _clean_str_list(device.get("credible_set")),
                "credible_rooms": _clean_str_list(
                    device.get("credible_rooms")
                ),
                "best_area_id": _clean_str(device.get("best_area_id")),
                "confirmed_room": _clean_str(device.get("confirmed_room")),
                "display_room": _clean_str(device.get("display_room")),
                "display_room_source": _clean_str(device.get("display_room_source")),
                "last_known_room": _clean_str(device.get("last_known_room")),
                "last_known_source": _clean_str(device.get("last_known_source")),
                "last_known_age_seconds": _clean_float(device.get("last_known_age_seconds"), 1),
                "last_known_confidence": _clean_float(device.get("last_known_confidence"), 4),
                "last_known_freshness": _clean_str(device.get("last_known_freshness")),
                "confirmed_area_id": _clean_str(
                    device.get("confirmed_area_id")
                ),
                "runner_up_area_id": _clean_str(
                    device.get("runner_up_area_id")
                ),
                "margin": _clean_float(device.get("margin"), 3),
                "entropy": _clean_float(device.get("entropy"), 3),
                "effective_rooms": _clean_float(
                    device.get("effective_rooms"), 2
                ),
                "proxies_heard": device.get("proxies_heard")
                if isinstance(device.get("proxies_heard"), int)
                else 0,
                "proxies_online": device.get("proxies_online")
                if isinstance(device.get("proxies_online"), int)
                else 0,
                "nearest_proxy": _clean_str(device.get("nearest_proxy")),
                "nearest_proxy_distance_ft": _clean_float(
                    device.get("nearest_proxy_distance_ft"), 1
                ),
                "last_seen": _clean_str(device.get("last_seen")),
                "data_age_seconds": _clean_float(
                    device.get("data_age_seconds"), 1
                ),
                "floor_id": _clean_str(device.get("floor_id")),
                "classifier_floor": _clean_str(device.get("floor")),
                "calibration_status": device.get("calibration_status")
                if device.get("calibration_status")
                in ("not_calibrated", "collecting", "ready", "stale")
                else None,
                "calibration_counts": {
                    str(k)[:MAX_LABEL_LENGTH]: int(v)
                    for k, v in list(
                        (device.get("calibration_counts") or {}).items()
                    )[:64]
                    if isinstance(v, int)
                }
                if isinstance(device.get("calibration_counts"), dict)
                else {},
                "adjacency_placeholder": bool(
                    device.get("adjacency_placeholder", True)
                ),
                "selected_area_ids": _clean_str_list(
                    device.get("selected_area_ids")
                ),
                "device_detection": _clean_device_detection(
                    device.get("device_detection")
                ),
            }
        )
    rows.sort(
        key=lambda r: (
            r["area"] is None,
            (r["area"] or "").lower(),
            r["person_label"].lower(),
            r["device_label"].lower(),
        )
    )
    return rows


def _parse_timestamp(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def tracking_evidence(device: dict, now: datetime) -> str | None:
    """Evidence type proving an IRK resolves, or None.

    Bermuda room placement is the strongest signal; a home Private BLE
    tracker also proves resolution. Either must have updated recently,
    so a stale state cannot verify an enrollment.
    """
    updated = _parse_timestamp(device.get("last_updated"))
    if updated is None:
        return None
    age = (now - updated).total_seconds()
    if age < -60 or age > TRACKING_EVIDENCE_MAX_AGE_SECONDS:
        return None
    if device.get("bermuda_present") and device.get("area"):
        return "bermuda"
    if device.get("tracker_state") == "home":
        return "tracker_home"
    return None


def apply_tracking_verification(
    records: list, devices: list, now: datetime | None = None
) -> int:
    """Mark unverified enrollments verified by tracking, in place.

    Records and devices match by enrollment order, the same join the
    locations view uses (records store no key or address to match on).
    Only enrolled records with no station verification upgrade;
    verified and mismatch results never change. Returns the number of
    records changed. Stores evidence type and timestamp only.
    """
    if now is None:
        now = datetime.now(timezone.utc)
    enrolled = [
        r
        for r in records
        if isinstance(r, dict)
        and str(r.get("outcome", "")).startswith(
            ("enrolled", "private_ble_abort_already_configured")
        )
    ]
    changed = 0
    for record, device in zip(enrolled, devices):
        if record.get("verification") not in (None, "unverified"):
            continue
        if not isinstance(device, dict):
            continue
        evidence = tracking_evidence(device, now)
        if evidence is None:
            continue
        record["verification"] = "verified_by_tracking"
        record["verification_evidence"] = evidence
        record["verification_at"] = now.isoformat()
        changed += 1
    return changed


def _debounced_rows(value: object) -> list[dict]:
    """Shape per-proxy debounced distances for the panel.

    Input: list of {"proxy": name, "distance_ft": float}. Names,
    rounded distances, and floor-correction metadata only; proxy
    addresses never reach the panel.
    """
    if not isinstance(value, list):
        return []
    rows = []
    for item in value:
        if not isinstance(item, dict):
            continue
        proxy = item.get("proxy")
        feet = item.get("distance_ft")
        if not isinstance(proxy, str) or not proxy:
            continue
        if not isinstance(feet, (int, float)) or isinstance(feet, bool):
            continue
        rows.append(
            {
                "proxy": proxy[:MAX_LABEL_LENGTH],
                "distance_ft": round(float(feet), 1),
                "raw_distance_ft": _clean_float(
                    item.get("raw_distance_ft"), 1
                ),
                "proxy_floor_id": _clean_str(item.get("proxy_floor_id")),
                "distance_floor_id": _clean_str(
                    item.get("distance_floor_id")
                ),
                "vertical_attenuation_db": _clean_float(
                    item.get("vertical_attenuation_db"), 1
                ),
            }
        )
    rows.sort(key=lambda r: r["distance_ft"])
    return rows


def validate_calibration_start(data: object) -> tuple[int, str, str, int]:
    """Validate a calibration capture start request.

    Returns (device_index, room, spot, duration_seconds). Room/spot
    are Pete's ground-truth labels; duration is bounded so a capture
    cannot run away.
    """
    if not isinstance(data, dict):
        raise ValueError("request must be a mapping")
    index = data.get("device_index")
    if not isinstance(index, int) or isinstance(index, bool) or index < 0:
        raise ValueError("device_index is required")
    room = data.get("room")
    spot = data.get("spot")
    for field, value in (("room", room), ("spot", spot)):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field} is required")
        if len(value.strip()) > MAX_LABEL_LENGTH:
            raise ValueError(f"{field} is too long")
    duration = data.get("duration_seconds", 60)
    if not isinstance(duration, int) or isinstance(duration, bool):
        raise ValueError("duration_seconds must be an integer")
    if not 10 <= duration <= 180:
        raise ValueError("duration_seconds must be between 10 and 180")
    return index, room.strip(), spot.strip(), duration
