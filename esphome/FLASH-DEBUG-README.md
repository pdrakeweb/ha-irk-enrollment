# Office Proxy debug flash (ATOM Lite, laptop USB)

OTA from proxy mode closes before version even after reboot, so the debug
firmware goes on by USB from the laptop (ATOM on COM3).

## Pull and run (laptop, PowerShell)

```powershell
cd $env:USERPROFILE\Source\ha-irk-enrollment
git fetch origin
git checkout atom-dual-mode-custom-proxy
git pull
cd esphome
powershell -ExecutionPolicy Bypass -File .\flash-office-proxy-debug.ps1
```

No clone yet:

```powershell
cd $env:USERPROFILE\Source
git clone -b atom-dual-mode-custom-proxy https://github.com/pdrakeweb/ha-irk-enrollment.git
cd ha-irk-enrollment\esphome
powershell -ExecutionPolicy Bypass -File .\flash-office-proxy-debug.ps1
```

## What the script does (steps 1/7-7/7, headers + wait notes)

1. Checks esphome.exe and COM3 (`-Port COMx` to override).
2. Copies existing secrets.yaml from
   `%USERPROFILE%\Source\private-config\s-10\secrets.yaml`
   (or prompts for a path; values never printed; gitignored).
3. Compiles DEBUG proxy image (several minutes, quiet is normal).
4. USB-flashes proxy to COM3 (about 1 minute).
5. Captures 60s serial log to `office-proxy-serial.log`.
6. Compiles DEBUG capture image.
7. OTA-flashes capture to `irk-capture.local`. Capture must go second
   and by OTA: it lands in the other flash slot, then its flagless boot
   returns to proxy. A second USB flash would overwrite the proxy image.

Debug firmware: logger DEBUG (api/wifi/ota/bluetooth_proxy/
esp32_ble_tracker/dual_mode), `debug:` component, Reset Reason /
Boot Count / API Disconnect Count / Watchdog Nudge Count / Heap Free /
Heap Min Free entities, NVS counters, proxy `reboot_timeout: 5min`,
capture `15min`.

Done = LED blink yellow, then solid green once HA connects;
HA Firmware Mode = proxy; debug entities visible.
If step 7 fails, device is proxy-only debug, still usable:
report it and send `office-proxy-serial.log`.
