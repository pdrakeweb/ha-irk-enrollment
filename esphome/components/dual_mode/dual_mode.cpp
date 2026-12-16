#include "dual_mode.h"

#include "esphome/core/log.h"

#ifdef USE_ESP32
#include <driver/gpio.h>
#include <esp_ota_ops.h>
#include <esp_partition.h>
#include <esp_system.h>
#include <nvs.h>
#include <nvs_flash.h>
#endif

namespace esphome {
namespace dual_mode {

static const char *const TAG = "dual_mode";

namespace {

#ifdef USE_ESP32
uint8_t read_nvs_u8(const char *key, uint8_t fallback) {
  if (nvs_flash_init() != ESP_OK) {
    return fallback;
  }
  nvs_handle_t handle;
  if (nvs_open(MODE_NVS_NAMESPACE, NVS_READONLY, &handle) != ESP_OK) {
    return fallback;
  }
  uint8_t value = fallback;
  esp_err_t err = nvs_get_u8(handle, key, &value);
  nvs_close(handle);
  return err == ESP_OK ? value : fallback;
}

bool write_nvs_u8(const char *key, uint8_t value) {
  nvs_handle_t handle;
  esp_err_t err = nvs_open(MODE_NVS_NAMESPACE, NVS_READWRITE, &handle);
  if (err == ESP_OK) {
    err = nvs_set_u8(handle, key, value);
    if (err == ESP_OK) {
      err = nvs_commit(handle);
    }
    nvs_close(handle);
  }
  if (err != ESP_OK) {
    ESP_LOGE(TAG, "Writing %s=%u failed (%s)", key, value, esp_err_to_name(err));
    return false;
  }
  return true;
}

const char *reset_reason_name(esp_reset_reason_t reason) {
  switch (reason) {
    case ESP_RST_POWERON:
      return "power-on";
    case ESP_RST_SW:
      return "software";
    case ESP_RST_PANIC:
      return "panic";
    case ESP_RST_INT_WDT:
      return "interrupt watchdog";
    case ESP_RST_TASK_WDT:
      return "task watchdog";
    case ESP_RST_WDT:
      return "watchdog";
    case ESP_RST_BROWNOUT:
      return "brownout";
    case ESP_RST_EXT:
      return "external reset";
    case ESP_RST_DEEPSLEEP:
      return "deep sleep";
    default:
      return "unknown";
  }
}

// Power loss, not a reboot the firmware asked for. A capture boot
// after one of these is never an authorized window.
bool is_power_cycle(esp_reset_reason_t reason) {
  return reason == ESP_RST_POWERON || reason == ESP_RST_BROWNOUT;
}
#endif

}  // namespace

uint8_t read_persisted_mode() {
#ifdef USE_ESP32
  // ESPHome initializes NVS before components run; this is a no-op
  // confirm in the normal path and must never erase shared storage.
  uint8_t mode = read_nvs_u8(MODE_NVS_KEY, MODE_PROXY);
  return mode == MODE_CAPTURE ? MODE_CAPTURE : MODE_PROXY;
#else
  return MODE_PROXY;
#endif
}

bool DualModeComponent::write_capture_auth_(bool authorized) {
#ifdef USE_ESP32
  bool ok = write_nvs_u8(CAPTURE_AUTH_NVS_KEY, authorized ? 1 : 0);
  if (authorized) {
    ok = write_nvs_u8(CAPTURE_BOOTS_NVS_KEY, 0) && ok;
  }
  return ok;
#else
  (void) authorized;
  return true;
#endif
}

void DualModeComponent::mark_app_valid_() {
#ifdef USE_ESP32
  // Cancel bootloader rollback now instead of at safe_mode's 60 s
  // mark. Without this, any reboot inside the first minute of a
  // capture boot (crash, watchdog, power cycle) silently rolls back
  // to the proxy image and ends the window with no log on either
  // side; with it, the authorization flag + reset reason decide.
  esp_err_t err = esp_ota_mark_app_valid_cancel_rollback();
  if (err != ESP_OK) {
    ESP_LOGW(TAG, "Marking app valid failed (%s); rollback still armed",
             esp_err_to_name(err));
  }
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
  if (persisted_mode_) {
    return;
  }
  if (running_partition_ == other_partition_) {
    ESP_LOGE(TAG,
             "Running partition equals other_partition; images were installed in the "
             "wrong order. Reinstall capture first, then proxy (see docs).");
  }
#ifdef USE_ESP32
  const esp_reset_reason_t reason = esp_reset_reason();
  const bool authorized = read_nvs_u8(CAPTURE_AUTH_NVS_KEY, 0) == 1;
  ESP_LOGI(TAG, "Reset reason: %s; capture authorization flag: %s",
           reset_reason_name(reason), authorized ? "set" : "clear");
  if (is_proxy_mode()) {
    // Normal duty is the safe image: never let a reboot roll back
    // into capture, and never carry a stale authorization into a
    // later capture boot (OTA install, rollback recovery).
    mark_app_valid_();
    if (authorized) {
      ESP_LOGI(TAG, "Clearing stale capture authorization in proxy mode");
      write_capture_auth_(false);
      write_nvs_u8(CAPTURE_BOOTS_NVS_KEY, 0);
    }
    return;
  }
  // Capture image. Decide before irk_capture setup (priority 10;
  // this component runs at 1000) so a rejected boot never advertises.
  if (is_power_cycle(reason)) {
    // Power-cycle with or without the flag returns to proxy. The
    // window is opened by a software reboot from the proxy image,
    // so a power-on capture boot is a power loss during the window
    // or a stale boot partition, never the start of one.
    end_window_and_reboot_(authorized ? "power cycle during authorized window"
                                      : "power cycle with no authorization flag");
    return;
  }
  if (!authorized) {
    // Software-reset capture boot with no flag: the OTA install boot
    // (capture installed first, proxy second). Run one bounded
    // window so the proxy image can be OTA'd over it; the window
    // timer returns to proxy if nobody does. Rollback stays armed
    // here: a crashing install image should fall back to proxy.
    ESP_LOGW(TAG,
             "Capture boot without authorization (software reset); treating as OTA "
             "install boot, one %u s window, then return to proxy",
             capture_window_s_);
    return;
  }
  const uint8_t boots = read_nvs_u8(CAPTURE_BOOTS_NVS_KEY, 0) + 1;
  write_nvs_u8(CAPTURE_BOOTS_NVS_KEY, boots);
  if (boots > MAX_CAPTURE_BOOTS) {
    end_window_and_reboot_("capture crash-loop cap reached");
    return;
  }
  capture_authorized_ = true;
  mark_app_valid_();
  ESP_LOGI(TAG,
           "Authorized capture window open (%u s, boot %u of max %u); ends only on "
           "second press, capture success, or expiry",
           capture_window_s_, boots, MAX_CAPTURE_BOOTS);
#endif
}

void DualModeComponent::loop() {
  if (persisted_mode_ || !is_capture_mode() || window_expired_)
    return;
#ifdef USE_ESP32
  if (!button_armed_) {
    // Button is active-low (GPIO39, inverted in the YAML). Arm only
    // after a stable release past the boot guard, so the opening
    // press, a held button, and bounce cannot end the window.
    const bool pressed = gpio_get_level(static_cast<gpio_num_t>(button_pin_)) == 0;
    const uint32_t now = millis();
    if (pressed) {
      button_released_since_valid_ = false;
    } else if (!button_released_since_valid_) {
      button_released_since_valid_ = true;
      button_released_since_ms_ = now;
    } else if (now - capture_started_ms_ >= BUTTON_ARM_AFTER_BOOT_MS &&
               now - button_released_since_ms_ >= BUTTON_RELEASE_STABLE_MS) {
      button_armed_ = true;
      ESP_LOGI(TAG, "Mode button armed; a fresh press now ends the capture window");
    }
  }
#endif
  if (capture_remaining_s() == 0) {
    window_expired_ = true;
    end_window_and_reboot_("capture window expired");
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
  if (!write_nvs_u8(MODE_NVS_KEY, mode)) {
    ESP_LOGE(TAG, "Persisting mode %u failed; staying in %s mode", mode,
             mode_name().c_str());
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

void DualModeComponent::end_window_and_reboot_(const char *reason) {
  const uint32_t elapsed_s = (millis() - capture_started_ms_) / 1000;
  ESP_LOGI(TAG, "Ending capture window after %u s: %s; returning to proxy", elapsed_s,
           reason);
  capture_authorized_ = false;
  if (!write_capture_auth_(false)) {
    ESP_LOGE(TAG,
             "Clearing capture authorization failed; returning to proxy anyway, "
             "proxy boot clears the stale flag");
  }
#ifdef USE_ESP32
  write_nvs_u8(CAPTURE_BOOTS_NVS_KEY, 0);
#endif
  switch_partition_and_reboot_();
}

void DualModeComponent::button_pressed() {
  if (persisted_mode_ || is_proxy_mode()) {
    toggle_mode_and_reboot();
    return;
  }
  if (!button_armed_) {
    ESP_LOGI(TAG,
             "Mode button press ignored %u ms into capture window (not armed: "
             "opening press, held button, or bounce); window continues",
             millis() - capture_started_ms_);
    return;
  }
  end_window_and_reboot_("second button press");
}

void DualModeComponent::toggle_mode_and_reboot() {
  ESP_LOGI(TAG, "Toggle: %s -> %s", mode_name().c_str(),
           is_capture_mode() ? "proxy" : "capture");
  if (persisted_mode_) {
    write_mode_and_reboot_(is_capture_mode() ? MODE_PROXY : MODE_CAPTURE);
    return;
  }
  if (is_capture_mode()) {
    end_window_and_reboot_("toggle to proxy");
    return;
  }
  // Authorize first: if the flag cannot be written, the capture boot
  // would be indistinguishable from an install/power-cycle boot, so
  // stay in proxy instead of opening an unaccountable window.
  if (!write_capture_auth_(true)) {
    ESP_LOGE(TAG, "Authorizing capture window failed; staying in proxy mode");
    return;
  }
  ESP_LOGI(TAG, "Capture window authorized; switching to capture image");
  switch_partition_and_reboot_();
}

void DualModeComponent::capture_succeeded_and_reboot() {
  if (persisted_mode_ || is_proxy_mode())
    return;
  end_window_and_reboot_("capture success");
}

void DualModeComponent::return_to_proxy_and_reboot() {
  if (persisted_mode_ || is_proxy_mode())
    return;
  end_window_and_reboot_("return to proxy requested");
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
    ESP_LOGCONFIG(TAG, "  Capture authorized: %s", capture_authorized_ ? "yes" : "no");
    ESP_LOGCONFIG(TAG, "  Button pin: GPIO%u", button_pin_);
  }
}

}  // namespace dual_mode
}  // namespace esphome
