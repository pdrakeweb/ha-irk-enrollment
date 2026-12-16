#include "dual_mode.h"

#include "esphome/core/log.h"

#ifdef USE_ESP32
#include <esp_ota_ops.h>
#include <esp_partition.h>
#include <esp_system.h>
#endif

namespace esphome {
namespace dual_mode {

static const char *const TAG = "dual_mode";

void DualModeComponent::setup() {
#ifdef USE_ESP32
  const esp_partition_t *running = esp_ota_get_running_partition();
  if (running != nullptr)
    running_partition_ = running->label;
#endif
  capture_started_ms_ = millis();
  ESP_LOGI(TAG, "Boot mode: %s (partition %s, other %s)%s", mode_name().c_str(),
           running_partition_.c_str(), other_partition_.c_str(),
           is_capture_mode() ? " - timed capture window, auto-return to proxy" : "");
  if (running_partition_ == other_partition_) {
    ESP_LOGE(TAG,
             "Running partition equals other_partition; images were installed in the "
             "wrong order. Reinstall capture first, then proxy (see docs).");
  }
}

void DualModeComponent::loop() {
  if (!is_capture_mode() || window_expired_)
    return;
  if (capture_remaining_s() == 0) {
    window_expired_ = true;
    ESP_LOGI(TAG, "Capture window expired; returning to proxy");
    return_to_proxy_and_reboot();
  }
}

uint32_t DualModeComponent::capture_remaining_s() const {
  if (!is_capture_mode())
    return 0;
  uint32_t elapsed_s = (millis() - capture_started_ms_) / 1000;
  if (elapsed_s >= capture_window_s_)
    return 0;
  return capture_window_s_ - elapsed_s;
}

void DualModeComponent::switch_partition_and_reboot_() {
#ifdef USE_ESP32
  const esp_partition_t *other = esp_partition_find_first(
      ESP_PARTITION_TYPE_APP, ESP_PARTITION_SUBTYPE_ANY, other_partition_.c_str());
  if (other == nullptr) {
    ESP_LOGE(TAG, "Partition %s not found; staying in %s mode", other_partition_.c_str(),
             mode_name().c_str());
  } else {
    esp_err_t err = esp_ota_set_boot_partition(other);
    if (err != ESP_OK) {
      ESP_LOGE(TAG, "esp_ota_set_boot_partition(%s) failed (%s); staying in %s mode",
               other_partition_.c_str(), esp_err_to_name(err), mode_name().c_str());
    } else {
      ESP_LOGI(TAG, "Boot partition set to %s; rebooting", other_partition_.c_str());
      // Let the log line and queued API publishes leave before Wi-Fi drops.
      delay(250);
      esp_restart();
    }
  }
#endif
  // Switch failed: stay running rather than reboot into the same image.
  // The window timer is disarmed so loop() does not retry every tick;
  // a button press retries explicitly.
  window_expired_ = true;
}

void DualModeComponent::toggle_mode_and_reboot() {
  ESP_LOGI(TAG, "Button toggle: %s -> %s", mode_name().c_str(),
           is_capture_mode() ? "proxy" : "capture");
  switch_partition_and_reboot_();
}

void DualModeComponent::return_to_proxy_and_reboot() {
  if (is_proxy_mode())
    return;
  ESP_LOGI(TAG, "Returning to proxy");
  switch_partition_and_reboot_();
}

void DualModeComponent::dump_config() {
  ESP_LOGCONFIG(TAG, "Dual mode:");
  ESP_LOGCONFIG(TAG, "  Role: %s", mode_name().c_str());
  ESP_LOGCONFIG(TAG, "  Running partition: %s", running_partition_.c_str());
  ESP_LOGCONFIG(TAG, "  Other partition: %s", other_partition_.c_str());
  ESP_LOGCONFIG(TAG, "  Capture window: %u s", capture_window_s_);
}

}  // namespace dual_mode
}  // namespace esphome
