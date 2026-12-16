# Enrollment ceremony

## Consent script

Read this to the device owner before starting, and only proceed on a
clear yes:

> Pairing your device with this station once lets Home Assistant
> recognize it as it rotates its Bluetooth address. Home Assistant
> will store your device's IRK (Identity Resolving Key) in Private
> BLE Device so Bermuda can detect which room the device is in, in
> this home only. Home Assistant admins and backups can recover
> the IRK. You can revoke at any time by asking for the entry to be
> deleted; tracking stops immediately, but deleting the entry does
> not rotate your device's IRK. The key itself stays valid until
> your device identity rotates, for example with new hardware.

Record: person, device, date, profile, outcome. The integration
stores this record without the key and without the device address.

## Steps

1. Power the capture station. Confirm BLE Advertising is off.
2. Open **IRK Enrollment** in the sidebar (admin only) and follow the
   wizard: **1 Select** person, device, and profile (suggested from
   the device), **2 Confirm authorization** — tick **Owner consent
   (required)** ("The device owner agreed to this enrollment."; Start
   stays disabled until it is checked) — then **Start ceremony**.
   **3 Start and pair** shows the advertised name and countdown and
   advances automatically; **4 Verify connection** reports verified
   vs paired-unverified, Private BLE entry, tracker, and Bermuda
   sensors, with a retry page on failure. The panel's **Device
   Locations** tab (the landing tab) shows every IRK device grouped
   by room; **Enrollments / History** lists past ceremonies.
   Verification is the station's pairing-time check that the IRK
   resolves the connecting address. Android phones often connect
   from their identity address, making it inconclusive: paired,
   unverified is a gap, not a failure. Once the tracker reads home
   or Bermuda places the device, the enrollment is marked verified
   by tracking automatically. Manual re-verify: forget the pairing
   and run the ceremony again.
   - Heart Sensor: Apple devices, Apple Watch, Android watches.
     Advertises `IRK Capture`.
   - Keyboard: Android phones only. Advertises `Logitech K380`.
     Neither watch OS shows HID keyboards in Bluetooth settings,
     and Galaxy Watch also filters BLE sensors out of that list,
     so an Android watch pairs through the Gear Tracker II app
     (Devices, scan, IRK Capture) with Heart Sensor. Apple Watch
     pairs in Settings, Bluetooth, under Health Devices. Audio
     profiles do not help: watch headphone pairing is Bluetooth
     Classic, which does not distribute an IRK, and BLE Audio is
     not available on the ESP32 capture station.
   Changing profile reboots the station. The panel shows "Waiting
   for station" and turns advertising on when it returns; no manual
   timing needed. Fallback: call `irk_enrollment.start_ceremony`
   with person label, device label, profile, and
   `consent_confirmed: true`.
3. Owner pairs with the advertised name and confirms pairing:
   Bluetooth settings on phones and Apple Watch (Health Devices),
   Gear Tracker II on Android watches. Name missing: toggle
   Bluetooth off and on. Paired before: forget the old pairing
   first.
4. Watch the panel status, or wait for the outcome notification.
   - Enrolled: Private BLE Device entry created.
   - Mismatch: forget the pairing and capture again.
   - Validation failed: keep the device awake near a Bluetooth
     proxy and capture again. Some Android devices advertise rarely;
     the Companion app BLE Transmitter at high power / low latency
     increases advertisement frequency during validation.
   - Already configured: the device is already enrolled.
5. Owner forgets the pairing on their device.
6. Verify Bermuda area and distance sensors for the device. Bermuda
   tracks Private BLE devices automatically; there is no selection
   step.
7. Unplug the station. Advertising also turns itself off after the
   configured timeout if left on.

## Sacrificial test

Run the ceremony first with your own phone. Verify the Private BLE
entry resolves near a proxy and Bermuda sensors appear. Then either
keep it, or delete the Private BLE entry and forget the pairing.
Do not track the same phone by both Companion iBeacon and IRK
without a reason.


Panel Person and Device fields are searchable selectors: people come from Home Assistant `person.*` entities and devices from mobile-app/Bluetooth device-registry entries, shown by display name only. Typing a label manually always works for a person or device that does not exist in Home Assistant yet.
