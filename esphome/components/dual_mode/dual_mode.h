#pragma once

#include "esphome/core/component.h"

#include <cstdint>
#include <string>

namespace esphome {
namespace dual_mode {

// Dual-image dual-mode gate.
//
// ESP-IDF compiles exactly one Bluetooth host stack per image (Kconfig
// choice: Bluedroid or NimBLE), and ESPHome's proxy stack is Bluedroid
// while IRK capture needs NimBLE's bond store. So the ATOM carries two
// images in its two OTA app partitions (ESPHome labels them app0/app1;
// the component identifies them by subtype/address, never by label):
//   capture image (NimBLE, irk_capture, timed window)
//   proxy image (Bluedroid, tracker + bluetooth_proxy)
// The physical button sets the boot partition to the other image and
// reboots. Proxy is normal duty. Capture is a timed window that returns
// to proxy on button press, capture success, or expiry. No OTA swap and
// no server involved in switching.
class DualModeComponent : public Component {
 public:
  void setup() override;
  void loop() override;
  void dump_config() override;
  float get_setup_priority() const override { return 1000.0f; }

  void set_role(bool capture_role) { capture_role_ = capture_role; }
  // Deprecated: partition labels are not a contract; the other OTA app
  // partition is found by subtype/address. Kept so old configs validate.
  void set_other_partition(const std::string &label) { (void) label; }
  void set_capture_window_s(uint32_t seconds) { capture_window_s_ = seconds; }
  void set_build_id(const std::string &build_id) { build_id_ = build_id; }

  bool is_proxy_mode() const { return !capture_role_; }
  bool is_capture_mode() const { return capture_role_; }
  std::string mode_name() const { return capture_role_ ? "capture" : "proxy"; }
  std::string running_partition() const { return running_partition_; }
  std::string other_partition() const { return other_partition_label_; }
  std::string build_id() const { return build_id_; }
  // Stock ESPHome OTA always writes the inactive app partition. On this
  // device that means an OTA received by proxy installs capture, and an
  // OTA received by capture installs proxy. The orchestrator protocol
  // (docs/stage1-ota.md) therefore updates the pair proxy-first from
  // proxy mode, then capture from the new proxy; roles swap slots.
  std::string ota_target_role() const { return capture_role_ ? "proxy" : "capture"; }
  static constexpr uint32_t ota_protocol_version() { return 1; }

  // Seconds left in the capture window; 0 in proxy mode.
  uint32_t capture_remaining_s() const;
  bool capture_window_active() const { return capture_role_; }

  // Button action: switch boot partition to the other image and reboot.
  // Proxy -> capture first writes the one-time capture authorization flag.
  // Never returns on success.
  void toggle_mode_and_reboot();
  // Physical-button guard: ignore presses in the first seconds after
  // boot. A press held through the reboot (or GPIO initial-state /
  // bounce on capture boot) must not immediately toggle back.
  bool button_toggle_allowed() const { return millis() > 10000; }
  // Capture-success guard: a previously bonded device reconnecting at
  // window start must not end the window before a ceremony can run.
  bool capture_success_return_allowed() const { return millis() > 20000; }
  // Last mode-switch reason, persisted in NVS for diagnosis.
  std::string last_switch_reason() const { return last_switch_reason_; }
  std::string reset_reason() const { return reset_reason_; }
  uint32_t boot_count() const { return boot_count_; }
  uint32_t api_disconnect_count() const { return api_disconnect_count_; }
  uint32_t watchdog_nudge_count() const { return watchdog_nudge_count_; }
  uint32_t heap_free() const;
  uint32_t heap_min_free() const;
  // Largest contiguous internal block. Total free heap lies after a
  // transient large allocation: free bytes recover, but fragmented
  // into pieces too small for a new Noise/API or OTA session, so the
  // device looks online until the controller disconnects and cannot
  // reconnect (2026-12-17: heap_min 148 B, heap_free ~79 KB, every
  // new connection closed in ~0.1 s, reboot_timeout never fired
  // because the stale subscribed session still counted as connected).
  uint32_t heap_largest_block() const;
  // HA connection state is authoritative, polled from the API server:
  // a client with an active state subscription (the HA session), not
  // any authenticated client. Per-client connect/disconnect hooks are
  // wrong with multiple clients (log/OTA probes): one probe connecting
  // set the old boolean true while HA was gone, so the watchdog never
  // fired and the LED stayed solid green with no HA session.
  bool ha_connected() const { return wifi_connected_ && api_connected_; }
  // Capture image only: end the window and return to proxy. No-op in
  // proxy image. Never returns in capture image on success.
  void return_to_proxy_and_reboot();

 protected:
  void switch_partition_and_reboot_();
  void write_capture_flag_(bool authorized);
  bool consume_capture_flag_();
  void record_switch_reason_(const char *reason);
  void load_switch_reason_();
  void load_debug_counters_();
  void bump_counter_(const char *key, uint32_t *value);
  void arm_expiry_timer_();
  static void expiry_timer_callback_(void *arg);
  void watchdog_loop_();
  void heap_guard_loop_();

  bool capture_role_{false};
  std::string running_partition_{"unknown"};
  std::string other_partition_label_{"unknown"};
  uint8_t running_subtype_{0};
  uint8_t other_subtype_{0};
  uint32_t running_address_{0};
  uint32_t other_address_{0};
  uint32_t capture_window_s_{300};
  std::string build_id_{"dev"};
  uint32_t capture_started_ms_{0};
  bool window_expired_{false};
  bool wifi_connected_{false};
  bool api_connected_{false};
  uint32_t disconnected_since_ms_{0};
  uint32_t next_watchdog_ms_{0};
  uint32_t watchdog_backoff_s_{15};
  uint32_t next_heap_guard_ms_{0};
  uint8_t heap_guard_low_checks_{0};
  std::string last_switch_reason_{"unknown"};
  std::string reset_reason_{"unknown"};
  uint32_t boot_count_{0};
  uint32_t api_disconnect_count_{0};
  uint32_t watchdog_nudge_count_{0};
};

}  // namespace dual_mode
}  // namespace esphome
