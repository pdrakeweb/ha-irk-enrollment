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

#ifdef USE_ESP32
// ESPHome's partition table labels the OTA app slots app0/app1 (not the
// ota_0/ota_1 names ESP-IDF examples use), and labels are not a contract.
// Identify partitions by type/subtype/address instead: the other image is
// the OTA app partition that is not the running one.
static bool is_ota_app_subtype(esp_partition_subtype_t subtype) {
  return subtype >= ESP_PARTITION_SUBTYPE_APP_OTA_MIN &&
         subtype <= ESP_PARTITION_SUBTYPE_APP_OTA_MAX;
}

static const esp_partition_t *find_other_partition(const esp_partition_t *running) {
  esp_partition_iterator_t it =
      esp_partition_find(ESP_PARTITION_TYPE_APP, ESP_PARTITION_SUBTYPE_ANY, nullptr);
  const esp_partition_t *other = nullptr;
  while (it != nullptr) {
    const esp_partition_t *part = esp_partition_get(it);
    ESP_LOGI(TAG, "App partition: label=%s subtype=0x%02x address=0x%06x size=0x%x%s",
             part->label, static_cast<unsigned>(part->subtype),
             static_cast<unsigned>(part->address), static_cast<unsigned>(part->size),
             (running != nullptr && part->address == running->address) ? " (running)" : "");
    if (is_ota_app_subtype(part->subtype) &&
        (running == nullptr || part->address != running->address)) {
      // Prefer the OTA slot adjacent to the running one; with two slots
      // there is exactly one candidate.
      if (other == nullptr)
        other = part;
    }
    it = esp_partition_next(it);
  }
  esp_partition_iterator_release(it);
  return other;
}
#endif

void DualModeComponent::setup() {
#ifdef USE_ESP32
  const esp_partition_t *running = esp_ota_get_running_partition();
  if (running != nullptr) {
    running_partition_ = running->label;
    running_subtype_ = static_cast<uint8_t>(running->subtype);
    running_address_ = running->address;
  }
  const esp_partition_t *other = find_other_partition(running);
  if (other != nullptr) {
    other_partition_label_ = other->label;
    other_subtype_ = static_cast<uint8_t>(other->subtype);
    other_address_ = other->address;
  }
#endif
  capture_started_ms_ = millis();
  ESP_LOGI(TAG,
           "Boot mode: %s (running label=%s subtype=0x%02x address=0x%06x, "
           "other label=%s subtype=0x%02x address=0x%06x)%s",
           mode_name().c_str(), running_partition_.c_str(),
           static_cast<unsigned>(running_subtype_),
           static_cast<unsigned>(running_address_), other_partition_label_.c_str(),
           static_cast<unsigned>(other_subtype_),
           static_cast<unsigned>(other_address_),
           is_capture_mode() ? " - timed capture window, auto-return to proxy" : "");
  if (other_address_ == 0 || other_address_ == running_address_) {
    ESP_LOGE(TAG,
             "No distinct other OTA app partition found; dual-mode switching "
             "unavailable. Reinstall capture image first, then proxy image "
             "(see docs).");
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
  const esp_partition_t *running = esp_ota_get_running_partition();
  const esp_partition_t *other = find_other_partition(running);
  if (other == nullptr) {
    ESP_LOGE(TAG, "No other OTA app partition found; staying in %s mode",
             mode_name().c_str());
  } else {
    esp_err_t err = esp_ota_set_boot_partition(other);
    if (err != ESP_OK) {
      ESP_LOGE(TAG,
               "esp_ota_set_boot_partition(label=%s subtype=0x%02x "
               "address=0x%06x) failed (%s); staying in %s mode",
               other->label, static_cast<unsigned>(other->subtype),
               static_cast<unsigned>(other->address), esp_err_to_name(err),
               mode_name().c_str());
    } else {
      ESP_LOGI(TAG,
               "Boot partition set to label=%s subtype=0x%02x "
               "address=0x%06x; rebooting",
               other->label, static_cast<unsigned>(other->subtype),
               static_cast<unsigned>(other->address));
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
  ESP_LOGCONFIG(TAG, "  Running partition: %s subtype=0x%02x address=0x%06x",
                running_partition_.c_str(),
                static_cast<unsigned>(running_subtype_),
                static_cast<unsigned>(running_address_));
  ESP_LOGCONFIG(TAG, "  Other partition: %s subtype=0x%02x address=0x%06x",
                other_partition_label_.c_str(),
                static_cast<unsigned>(other_subtype_),
                static_cast<unsigned>(other_address_));
  ESP_LOGCONFIG(TAG, "  Capture window: %u s", capture_window_s_);
}

}  // namespace dual_mode
}  // namespace esphome
