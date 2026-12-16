#pragma once

#include "esphome/core/component.h"

#include <cstdint>
#include <string>

namespace esphome {
namespace dual_mode {

// Mode persistence contract, shared by three components that cannot
// include each other's headers (dual_mode and the bluetooth_proxy
// override in this repo, irk_capture in its fork):
//   NVS namespace "irk_dual", key "mode", uint8:
//     0 = proxy (default when absent), 1 = capture.
// The mode is read once per boot and only changes across a reboot, so
// every reader in one boot agrees.
static constexpr const char *MODE_NVS_NAMESPACE = "irk_dual";
static constexpr const char *MODE_NVS_KEY = "mode";
static constexpr uint8_t MODE_PROXY = 0;
static constexpr uint8_t MODE_CAPTURE = 1;

// Capture authorization contract (two-image partition shape only):
//   NVS namespace "irk_dual", key "capture_auth", uint8: 1 while a
//     button/HA-authorized capture window is open, else 0.
//   key "capture_boots", uint8: authorized capture boots this window
//     (crash/watchdog resumes), capped so a crash loop returns to proxy.
// The proxy image sets capture_auth before switching the boot
// partition to capture. The capture image keeps it for the whole
// window and clears it on every intentional return (second press,
// capture success, window timeout). A power-cycle boot of the capture
// partition therefore returns to proxy whether or not the flag is
// still set: power loss never leaves capture advertising running, and
// a capture boot with no flag after a power cycle is never a window.
// A software-reset capture boot with no flag is the OTA install boot
// (capture image installed first, proxy second); it runs one bounded
// window so the proxy image can be OTA'd over it, then returns.
static constexpr const char *CAPTURE_AUTH_NVS_KEY = "capture_auth";
static constexpr const char *CAPTURE_BOOTS_NVS_KEY = "capture_boots";
static constexpr uint8_t MAX_CAPTURE_BOOTS = 3;

// Physical-button guard (capture image): a press only ends the window
// after the button has been seen released, stably, and this long
// after boot. The press that opened the window, a button held through
// the reboot, and contact bounce can never read as the second press.
static constexpr uint32_t BUTTON_ARM_AFTER_BOOT_MS = 3000;
static constexpr uint32_t BUTTON_RELEASE_STABLE_MS = 500;

// Read the persisted mode. Returns MODE_PROXY when unset or unreadable:
// proxy is normal duty and the safe failure default (capture
// advertising stays off).
uint8_t read_persisted_mode();

// Dual-mode gate, two shapes:
//
// 1. One image, persisted mode (atom-lite-dual-mode.yaml): a custom
//    NimBLE bluetooth_proxy override and irk_capture share one image
//    and one NimBLE stack. Exactly one of them initializes Bluetooth
//    per boot, selected by the persisted mode. Toggle writes NVS and
//    reboots. Simultaneous capture+proxy never happens.
//
// 2. Two images, partition switch (rollback configs
//    atom-lite-dual-capture.yaml / atom-lite-dual-proxy.yaml): stock
//    Bluedroid proxy image in one OTA partition, NimBLE capture image
//    in the other; toggle sets the boot partition and reboots, and
//    capture is an authorized, timed window that returns to proxy
//    only on a second press, a capture success, or window expiry.
//    The authorized capture boot marks its OTA image valid at once:
//    ESPHome safe_mode otherwise marks it valid only after 60 s, and
//    the bootloader (app rollback enabled) would silently roll any
//    reboot inside that minute back to the proxy image, ending the
//    window early with no log line on either side.
class DualModeComponent : public Component {
 public:
  void setup() override;
  void loop() override;
  void dump_config() override;
  float get_setup_priority() const override { return 1000.0f; }

  void set_role(bool capture_role) { capture_role_ = capture_role; }
  void set_other_partition(const std::string &label) { other_partition_ = label; }
  void set_capture_window_s(uint32_t seconds) { capture_window_s_ = seconds; }
  void set_persisted_mode(bool persisted) { persisted_mode_ = persisted; }
  void set_button_pin(uint8_t pin) { button_pin_ = pin; }

  bool is_proxy_mode() const { return !capture_role_; }
  bool is_capture_mode() const { return capture_role_; }
  bool persisted_mode() const { return persisted_mode_; }
  std::string mode_name() const { return capture_role_ ? "capture" : "proxy"; }
  std::string running_partition() const { return running_partition_; }
  // True while this boot is an authorized capture window.
  bool capture_authorized() const { return capture_authorized_; }
  bool button_armed() const { return button_armed_; }

  // Seconds left in the capture window; 0 in proxy mode and in
  // persisted mode (no timed window there).
  uint32_t capture_remaining_s() const;
  bool capture_window_active() const { return capture_role_ && !persisted_mode_; }

  // Physical button (or its HA simulation): proxy press opens the
  // authorized window; capture press ends it only once armed (see
  // BUTTON_ARM_AFTER_BOOT_MS). Persisted mode toggles directly; its
  // long-press guard lives in the YAML on_click lengths.
  void button_pressed();
  // HA toggle button / switch: switch mode and reboot, bypassing the
  // physical-button guard. Never returns on success. On failure (NVS
  // write or partition switch) stays in the current mode and logs the
  // error instead of rebooting into the same mode.
  void toggle_mode_and_reboot();
  // Partition shape only: a genuine capture succeeded; end the window
  // and return to proxy. No-op in proxy/persisted mode.
  void capture_succeeded_and_reboot();
  // Partition shape only: end the capture window and return to proxy.
  // No-op in proxy mode and in persisted mode.
  void return_to_proxy_and_reboot();

 protected:
  void switch_partition_and_reboot_();
  void write_mode_and_reboot_(uint8_t mode);
  // Clear authorization, then switch to the proxy partition. The one
  // exit path for second press, success, timeout, power cycle, and
  // the crash-loop cap, so the flag can never outlive the window.
  void end_window_and_reboot_(const char *reason);
  bool write_capture_auth_(bool authorized);
  void mark_app_valid_();

  bool capture_role_{false};
  bool persisted_mode_{false};
  bool capture_authorized_{false};
  std::string other_partition_{"ota_0"};
  std::string running_partition_{"unknown"};
  uint32_t capture_window_s_{300};
  uint32_t capture_started_ms_{0};
  bool window_expired_{false};
  uint8_t button_pin_{39};
  bool button_armed_{false};
  bool button_released_since_valid_{false};
  uint32_t button_released_since_ms_{0};
};

}  // namespace dual_mode
}  // namespace esphome
