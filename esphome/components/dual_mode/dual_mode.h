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
//    capture is a timed window that returns to proxy.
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

  bool is_proxy_mode() const { return !capture_role_; }
  bool is_capture_mode() const { return capture_role_; }
  bool persisted_mode() const { return persisted_mode_; }
  std::string mode_name() const { return capture_role_ ? "capture" : "proxy"; }
  std::string running_partition() const { return running_partition_; }

  // Seconds left in the capture window; 0 in proxy mode and in
  // persisted mode (no timed window there).
  uint32_t capture_remaining_s() const;
  bool capture_window_active() const { return capture_role_ && !persisted_mode_; }

  // Button action: switch mode and reboot. Never returns on success.
  // On failure (NVS write or partition switch) stays in the current
  // mode and logs the error instead of rebooting into the same mode.
  void toggle_mode_and_reboot();
  // Partition shape only: end the capture window and return to proxy.
  // No-op in proxy mode and in persisted mode.
  void return_to_proxy_and_reboot();

 protected:
  void switch_partition_and_reboot_();
  void write_mode_and_reboot_(uint8_t mode);

  bool capture_role_{false};
  bool persisted_mode_{false};
  std::string other_partition_{"ota_0"};
  std::string running_partition_{"unknown"};
  uint32_t capture_window_s_{300};
  uint32_t capture_started_ms_{0};
  bool window_expired_{false};
};

}  // namespace dual_mode
}  // namespace esphome
