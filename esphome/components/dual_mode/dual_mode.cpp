#include "dual_mode.h"

#include "esphome/core/log.h"

#ifdef USE_ESP32
#include <esp_ota_ops.h>
#include <esp_partition.h>
#include <esp_system.h>
#include <nvs.h>
#include <nvs_flash.h>
#endif

namespace esphome {
namespace dual_mode {

static const char *const TAG = "dual_mode";

uint8_t read_persisted_mode() {
#ifdef USE_ESP32
  // ESPHome initializes NVS before components run; this is a no-op
  // confirm in the normal path and must never erase shared storage.
  if (nvs_flash_init() != ESP_OK) {
    return MODE_PROXY;
  }
  nvs_handle_t handle;
  if (nvs_open(MODE_NVS_NAMESPACE, NVS_READONLY, &handle) != ESP_OK) {
    return MODE_PROXY;
  }
  uint8_t mode = MODE_PROXY;
  esp_err_t err = nvs_get_u8(handle, MODE_NVS_KEY, &mode);
  nvs_close(handle);
  if (err != ESP_OK) {
    return MODE_PROXY;
  }
  return mode == MODE_CAPTURE ? MODE_CAPTURE : MODE_PROXY;
#else
  return MODE_PROXY;
#endif
}

void DualModeComponent::setup() {
#ifdef USE_ESP32
  const esp_partition_t *running = esp_ota_get_running_partition();
  if (running != nullptr)
    running_partition_ = running->label;
#endif
  if (persisted_mode_) {
    capture_role_ = read_persisted_mode() == MODE_CAPTURE;
  }
  capture_started_ms_ = millis();
  ESP_LOGI(TAG, "Boot mode: %s (partition %s, %s)%s", mode_name().c_str(),
           running_partition_.c_str(),
           persisted_mode_ ? "persisted NVS mode, one image" : "partition switch",
           is_capture_mode() && !persisted_mode_
               ? " - timed capture window, auto-return to proxy"
               : "");
  if (!persisted_mode_ && running_partition_ == other_partition_) {
    ESP_LOGE(TAG,
             "Running partition equals other_partition; images were installed in the "
             "wrong order. Reinstall capture first, then proxy (see docs).");
  }
}

void DualModeComponent::loop() {
  if (persisted_mode_ || !is_capture_mode() || window_expired_)
    return;
  if (capture_remaining_s() == 0) {
    window_expired_ = true;
    ESP_LOGI(TAG, "Capture window expired; returning to proxy");
    return_to_proxy_and_reboot();
  }
}

uint32_t DualModeComponent::capture_remaining_s() const {
  if (persisted_mode_ || !is_capture_mode())
    return 0;
  uint32_t elapsed_s = (millis() - capture_started_ms_) / 1000;
  if (elapsed_s >= capture_window_s_)
    return 0;
  return capture_window_s_ - elapsed_s;
}

void DualModeComponent::write_mode_and_reboot_(uint8_t mode) {
#ifdef USE_ESP32
  nvs_handle_t handle;
  esp_err_t err = nvs_open(MODE_NVS_NAMESPACE, NVS_READWRITE, &handle);
  if (err == ESP_OK) {
    err = nvs_set_u8(handle, MODE_NVS_KEY, mode);
    if (err == ESP_OK) {
      err = nvs_commit(handle);
    }
    nvs_close(handle);
  }
  if (err != ESP_OK) {
    ESP_LOGE(TAG, "Persisting mode %u failed (%s); staying in %s mode", mode,
             esp_err_to_name(err), mode_name().c_str());
    return;
  }
  ESP_LOGI(TAG, "Mode persisted as %s; rebooting",
           mode == MODE_CAPTURE ? "capture" : "proxy");
  // Let the log line and queued API publishes leave before Wi-Fi drops.
  delay(250);
  esp_restart();
#endif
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
  ESP_LOGI(TAG, "Toggle: %s -> %s", mode_name().c_str(),
           is_capture_mode() ? "proxy" : "capture");
  if (persisted_mode_) {
    write_mode_and_reboot_(is_capture_mode() ? MODE_PROXY : MODE_CAPTURE);
  } else {
    switch_partition_and_reboot_();
  }
}

void DualModeComponent::return_to_proxy_and_reboot() {
  if (persisted_mode_ || is_proxy_mode())
    return;
  ESP_LOGI(TAG, "Returning to proxy");
  switch_partition_and_reboot_();
}

void DualModeComponent::dump_config() {
  ESP_LOGCONFIG(TAG, "Dual mode:");
  ESP_LOGCONFIG(TAG, "  Mode: %s", mode_name().c_str());
  ESP_LOGCONFIG(TAG, "  Shape: %s",
                persisted_mode_ ? "one image, persisted NVS mode"
                                : "two images, partition switch");
  ESP_LOGCONFIG(TAG, "  Running partition: %s", running_partition_.c_str());
  if (!persisted_mode_) {
    ESP_LOGCONFIG(TAG, "  Other partition: %s", other_partition_.c_str());
    ESP_LOGCONFIG(TAG, "  Capture window: %u s", capture_window_s_);
  }
}

}  // namespace dual_mode
}  // namespace esphome
