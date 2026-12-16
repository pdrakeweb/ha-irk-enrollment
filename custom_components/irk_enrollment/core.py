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
        return text.lower()
    try:
        decoded = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        raise CaptureError("irk is neither 32-char hex nor valid base64") from None
    if len(decoded) != 16:
        raise CaptureError("irk does not decode to 16 bytes")
    return text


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
) -> dict:
    """Shape the panel status response. Labels and states only."""
    return {
        "ceremony_state": ceremony_state,
        "advertising": advertising,
        "profile": profile if profile in PROFILES else None,
        "station_available": bool(station_available),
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
                    if record.get("verification") in VERIFICATIONS
                    else None
                ),
            }
        )
    rows.reverse()
    return rows
