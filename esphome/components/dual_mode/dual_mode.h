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

  bool is_proxy_mode() const { return !capture_role_; }
  bool is_capture_mode() const { return capture_role_; }
  std::string mode_name() const { return capture_role_ ? "capture" : "proxy"; }
  std::string running_partition() const { return running_partition_; }

  // Seconds left in the capture window; 0 in proxy mode.
  uint32_t capture_remaining_s() const;
  bool capture_window_active() const { return capture_role_; }

  // Button action: switch boot partition to the other image and reboot.
  // Never returns on success.
  void toggle_mode_and_reboot();
  // Capture image only: end the window and return to proxy. No-op in
  // proxy image. Never returns in capture image on success.
  void return_to_proxy_and_reboot();

 protected:
  void switch_partition_and_reboot_();

  bool capture_role_{false};
  std::string running_partition_{"unknown"};
  std::string other_partition_label_{"unknown"};
  uint8_t running_subtype_{0};
  uint8_t other_subtype_{0};
  uint32_t running_address_{0};
  uint32_t other_address_{0};
  uint32_t capture_window_s_{300};
  uint32_t capture_started_ms_{0};
  bool window_expired_{false};
};

}  // namespace dual_mode
}  // namespace esphome
