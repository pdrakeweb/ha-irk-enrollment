#include "dual_mode.h"

#include "esphome/core/log.h"
#ifdef USE_WIFI
#include "esphome/components/wifi/wifi_component.h"
#endif
#ifdef USE_API
#include "esphome/components/api/api_server.h"
#endif

#ifdef USE_ESP32
#include <esp_ota_ops.h>
#include <esp_partition.h>
#include <esp_system.h>
#include <esp_heap_caps.h>
#include <esp_timer.h>
#include <nvs.h>
#include <nvs_flash.h>
#endif

namespace esphome {
namespace dual_mode {

static const char *const TAG = "dual_mode";
// One-time capture authorization, stored directly in NVS (own namespace,
// bypassing ESPHome preferences so write/read errors are logged here).
// Proxy toggle writes it; capture boot consumes (clears) it immediately.
// Any later capture boot without it (power cycle, crash, OTA install boot)
// returns to proxy at once, so normal boots always end in proxy mode.
static const uint32_t CAPTURE_FLAG_MAGIC = 0x43415031u;  // "CAP1"
static const char *const NVS_NAMESPACE = "dual_mode";
static const char *const NVS_FLAG_KEY = "cap_flag";
static const char *const NVS_REASON_KEY = "reason";
static const char *const NVS_BOOT_KEY = "boot_cnt";
static const char *const NVS_API_DISC_KEY = "api_disc";
static const char *const NVS_NUDGE_KEY = "wd_nudge";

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
  load_switch_reason_();
  load_debug_counters_();
  bump_counter_(NVS_BOOT_KEY, &boot_count_);
  ESP_LOGW(TAG,
           "DEBUG boot=%u reset=%s api_disconnects=%u watchdog_nudges=%u heap_free=%u heap_min=%u heap_largest=%u",
           (unsigned) boot_count_, reset_reason_.c_str(), (unsigned) api_disconnect_count_,
           (unsigned) watchdog_nudge_count_, (unsigned) heap_free(), (unsigned) heap_min_free(),
           (unsigned) heap_largest_block());
  ESP_LOGI(TAG, "Last mode switch reason: %s", last_switch_reason_.c_str());
  ESP_LOGI(TAG,
           "Boot mode: %s (running label=%s subtype=0x%02x address=0x%06x, "
           "other label=%s subtype=0x%02x address=0x%06x)%s",
           mode_name().c_str(), running_partition_.c_str(),
           static_cast<unsigned>(running_subtype_),
           static_cast<unsigned>(running_address_), other_partition_label_.c_str(),
           static_cast<unsigned>(other_subtype_),
           static_cast<unsigned>(other_address_),
           is_capture_mode() ? " - timed capture window, auto-return to proxy" : "");
  if (is_capture_mode()) {
    if (consume_capture_flag_()) {
      ESP_LOGI(TAG, "Capture authorized by one-time flag; window running");
      arm_expiry_timer_();
    } else {
      ESP_LOGW(TAG,
               "Capture boot without one-time authorization; returning to "
               "proxy (always-boot-proxy)");
      record_switch_reason_("capture_flag_missing");
      switch_partition_and_reboot_();
      return;
    }
  }
  if (other_address_ == 0 || other_address_ == running_address_) {
    ESP_LOGE(TAG,
             "No distinct other OTA app partition found; dual-mode switching "
             "unavailable. Reinstall capture image first, then proxy image "
             "(see docs).");
  }
}

void DualModeComponent::write_capture_flag_(bool authorized) {
#ifdef USE_ESP32
  nvs_flash_init();
  nvs_handle_t handle = 0;
  esp_err_t err = nvs_open(NVS_NAMESPACE, NVS_READWRITE, &handle);
  if (err != ESP_OK) {
    ESP_LOGE(TAG, "Capture flag NVS open failed: %s", esp_err_to_name(err));
    return;
  }
  uint32_t value = authorized ? CAPTURE_FLAG_MAGIC : 0u;
  err = nvs_set_u32(handle, NVS_FLAG_KEY, value);
  if (err == ESP_OK)
    err = nvs_commit(handle);
  uint32_t readback = 0;
  esp_err_t read_err = nvs_get_u32(handle, NVS_FLAG_KEY, &readback);
  nvs_close(handle);
  ESP_LOGI(TAG, "Capture flag write authorized=%d err=%s readback=0x%08x read_err=%s",
           authorized ? 1 : 0, esp_err_to_name(err),
           static_cast<unsigned>(readback), esp_err_to_name(read_err));
#endif
}

bool DualModeComponent::consume_capture_flag_() {
#ifdef USE_ESP32
  nvs_flash_init();
  nvs_handle_t handle = 0;
  esp_err_t err = nvs_open(NVS_NAMESPACE, NVS_READWRITE, &handle);
  if (err != ESP_OK) {
    ESP_LOGE(TAG, "Capture flag consume NVS open failed: %s", esp_err_to_name(err));
    return false;
  }
  uint32_t value = 0;
  err = nvs_get_u32(handle, NVS_FLAG_KEY, &value);
  esp_err_t clear_err = nvs_set_u32(handle, NVS_FLAG_KEY, 0u);
  if (clear_err == ESP_OK)
    clear_err = nvs_commit(handle);
  nvs_close(handle);
  ESP_LOGI(TAG, "Capture flag consume value=0x%08x err=%s clear_err=%s",
           static_cast<unsigned>(value), esp_err_to_name(err),
           esp_err_to_name(clear_err));
  return err == ESP_OK && value == CAPTURE_FLAG_MAGIC;
#else
  return false;
#endif
}

void DualModeComponent::record_switch_reason_(const char *reason) {
  last_switch_reason_ = reason;
#ifdef USE_ESP32
  nvs_flash_init();
  nvs_handle_t handle = 0;
  if (nvs_open(NVS_NAMESPACE, NVS_READWRITE, &handle) != ESP_OK)
    return;
  nvs_set_str(handle, NVS_REASON_KEY, reason);
  nvs_commit(handle);
  nvs_close(handle);
#endif
  ESP_LOGI(TAG, "Mode switch reason: %s", reason);
}

void DualModeComponent::load_switch_reason_() {
#ifdef USE_ESP32
  nvs_flash_init();
  nvs_handle_t handle = 0;
  if (nvs_open(NVS_NAMESPACE, NVS_READONLY, &handle) != ESP_OK)
    return;
  char buffer[48] = {0};
  size_t length = sizeof(buffer);
  if (nvs_get_str(handle, NVS_REASON_KEY, buffer, &length) == ESP_OK)
    last_switch_reason_ = buffer;
  nvs_close(handle);
#endif
}

void DualModeComponent::expiry_timer_callback_(void *arg) {
  auto *self = static_cast<DualModeComponent *>(arg);
  ESP_LOGW(TAG, "Capture expiry timer fired; returning to proxy");
  self->record_switch_reason_("capture_window_expired");
  self->switch_partition_and_reboot_();
}

void DualModeComponent::arm_expiry_timer_() {
#ifdef USE_ESP32
  // Independent of the ESPHome component loop: if the capture BLE stack
  // blocks loop(), the window still ends and proxy duty resumes.
  esp_timer_handle_t timer = nullptr;
  esp_timer_create_args_t args = {};
  args.callback = &DualModeComponent::expiry_timer_callback_;
  args.arg = this;
  args.name = "dual_expiry";
  if (esp_timer_create(&args, &timer) == ESP_OK) {
    uint64_t timeout_us = static_cast<uint64_t>(capture_window_s_ + 15) * 1000000ULL;
    esp_timer_start_once(timer, timeout_us);
    ESP_LOGI(TAG, "Capture expiry timer armed for %u s",
             static_cast<unsigned>(capture_window_s_ + 15));
  } else {
    ESP_LOGE(TAG, "Capture expiry timer create failed");
  }
#endif
}

void DualModeComponent::watchdog_loop_() {
  if (!is_proxy_mode())
    return;
#ifdef USE_WIFI
  if (wifi::global_wifi_component != nullptr)
    wifi_connected_ = wifi::global_wifi_component->is_connected();
#endif
#ifdef USE_API
  // Authoritative HA session: a client subscribed to state changes.
  // Any-client booleans lie when log/OTA probe clients connect while
  // the HA session is gone (solid green, watchdog silent, 2026-12-16).
  bool api_now = api::global_api_server != nullptr &&
                 api::global_api_server->is_connected_with_state_subscription();
  if (api_now != api_connected_) {
    api_connected_ = api_now;
    ESP_LOGW(TAG, "HA API session %s heap_free=%u heap_min=%u heap_largest=%u",
             api_now ? "connected" : "disconnected", (unsigned) heap_free(),
             (unsigned) heap_min_free(), (unsigned) heap_largest_block());
    if (!api_now)
      bump_counter_(NVS_API_DISC_KEY, &api_disconnect_count_);
  }
#endif
  uint32_t now = millis();
  if (ha_connected()) {
    disconnected_since_ms_ = 0;
    watchdog_backoff_s_ = 15;
    next_watchdog_ms_ = 0;
    return;
  }
  if (disconnected_since_ms_ == 0) {
    disconnected_since_ms_ = now;
    next_watchdog_ms_ = now + watchdog_backoff_s_ * 1000u;
    return;
  }
  if (static_cast<int32_t>(now - next_watchdog_ms_) < 0)
    return;
  // Bounded exponential backoff: nudge Wi-Fi reconnect at 15/30/60/120/240/480 s
  // intervals, capped. This watchdog never reboots; the final recovery
  // stage is ESPHome's official api reboot_timeout (5 min in the proxy
  // YAML), which reboots a node no authenticated client reaches.
  // Restarting the adapter also covers Wi-Fi-up/API-down, where
  // HA's ESPHome client can stall after an HA restart while this device
  // stays reachable; rejoining Wi-Fi forces rediscovery/reconnect.
  bump_counter_(NVS_NUDGE_KEY, &watchdog_nudge_count_);
  ESP_LOGW(TAG,
           "HA disconnected (wifi=%d api=%d) for %u s; Wi-Fi reconnect "
           "nudge, next in %u s",
           wifi_connected_ ? 1 : 0, api_connected_ ? 1 : 0,
           static_cast<unsigned>((now - disconnected_since_ms_) / 1000u),
           static_cast<unsigned>(watchdog_backoff_s_));
#ifdef USE_WIFI
  if (wifi::global_wifi_component != nullptr)
    wifi::global_wifi_component->restart_adapter();
#endif
  if (watchdog_backoff_s_ < 480)
    watchdog_backoff_s_ *= 2;
  next_watchdog_ms_ = now + watchdog_backoff_s_ * 1000u;
}

void DualModeComponent::heap_guard_loop_() {
  // Fragmentation guard (proxy duty only; capture is a 5-minute window
  // with its own expiry). A transient allocation of tens of KB (BLE
  // active-connection service discovery is the prime suspect) can
  // nearly exhaust the heap and free back into fragments. Total free
  // heap then reads healthy (~79 KB on 2026-12-17) while no contiguous
  // block remains for a new Noise/API or OTA session: the live HA
  // session keeps working, but the first HA disconnect strands the
  // device - new connections close in ~0.1 s, and neither the Wi-Fi
  // watchdog nor api reboot_timeout fires because the stale subscribed
  // session still counts as connected. Rebooting while the largest
  // block is still measurable defragments the heap under our control
  // instead of waiting for a power cycle. Sustained low readings only,
  // and never in the first minutes after boot, so a transient dip or
  // a boot-time allocation pattern cannot loop the device.
  if (!is_proxy_mode())
    return;
  uint32_t now = millis();
  if (now < 180000u)
    return;
  if (next_heap_guard_ms_ != 0 && static_cast<int32_t>(now - next_heap_guard_ms_) < 0)
    return;
  next_heap_guard_ms_ = now + 10000u;
  uint32_t largest = heap_largest_block();
  if (largest >= 10240u) {
    heap_guard_low_checks_ = 0;
    return;
  }
  heap_guard_low_checks_++;
  ESP_LOGW(TAG,
           "Heap fragmentation check %u/3: largest_block=%u heap_free=%u heap_min=%u",
           (unsigned) heap_guard_low_checks_, (unsigned) largest,
           (unsigned) heap_free(), (unsigned) heap_min_free());
  if (heap_guard_low_checks_ < 3)
    return;
  ESP_LOGE(TAG,
           "Heap fragmented (largest_block=%u heap_free=%u heap_min=%u); "
           "rebooting to defragment before a controller disconnect strands "
           "the API",
           (unsigned) largest, (unsigned) heap_free(), (unsigned) heap_min_free());
  record_switch_reason_("heap_fragmentation_guard");
  delay(250);
#ifdef USE_ESP32
  esp_restart();
#endif
}

void DualModeComponent::loop() {
  watchdog_loop_();
  heap_guard_loop_();
  if (!is_capture_mode() || window_expired_)
    return;
  if (capture_remaining_s() == 0) {
    window_expired_ = true;
    ESP_LOGI(TAG, "Capture window expired; returning to proxy");
    record_switch_reason_("capture_window_expired");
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
  record_switch_reason_(is_proxy_mode() ? "toggle_to_capture" : "toggle_to_proxy");
  write_capture_flag_(is_proxy_mode());
  switch_partition_and_reboot_();
}

void DualModeComponent::return_to_proxy_and_reboot() {
  if (is_proxy_mode())
    return;
  ESP_LOGI(TAG, "Returning to proxy");
  if (last_switch_reason_ != "capture_window_expired")
    record_switch_reason_("capture_success_return");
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
  ESP_LOGCONFIG(TAG, "  Build ID: %s", build_id_.c_str());
  ESP_LOGCONFIG(TAG, "  OTA target role (inactive slot): %s", ota_target_role().c_str());
  ESP_LOGCONFIG(TAG, "  Capture window: %u s",
                static_cast<unsigned>(capture_window_s_));
}

uint32_t DualModeComponent::heap_free() const {
#ifdef USE_ESP32
  return static_cast<uint32_t>(esp_get_free_heap_size());
#else
  return 0;
#endif
}
uint32_t DualModeComponent::heap_min_free() const {
#ifdef USE_ESP32
  return static_cast<uint32_t>(esp_get_minimum_free_heap_size());
#else
  return 0;
#endif
}
uint32_t DualModeComponent::heap_largest_block() const {
#ifdef USE_ESP32
  return static_cast<uint32_t>(
      heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT));
#else
  return 0;
#endif
}
void DualModeComponent::bump_counter_(const char *key, uint32_t *value) {
#ifdef USE_ESP32
  (*value)++;
  nvs_flash_init();
  nvs_handle_t handle = 0;
  if (nvs_open(NVS_NAMESPACE, NVS_READWRITE, &handle) != ESP_OK) return;
  nvs_set_u32(handle, key, *value);
  nvs_commit(handle);
  nvs_close(handle);
#else
  (void) key; (*value)++;
#endif
}
void DualModeComponent::load_debug_counters_() {
#ifdef USE_ESP32
  switch (esp_reset_reason()) {
    case ESP_RST_POWERON: reset_reason_ = "poweron"; break;
    case ESP_RST_EXT: reset_reason_ = "external"; break;
    case ESP_RST_SW: reset_reason_ = "software"; break;
    case ESP_RST_PANIC: reset_reason_ = "panic"; break;
    case ESP_RST_INT_WDT: reset_reason_ = "interrupt_watchdog"; break;
    case ESP_RST_TASK_WDT: reset_reason_ = "task_watchdog"; break;
    case ESP_RST_WDT: reset_reason_ = "watchdog"; break;
    case ESP_RST_DEEPSLEEP: reset_reason_ = "deepsleep"; break;
    case ESP_RST_BROWNOUT: reset_reason_ = "brownout"; break;
    case ESP_RST_SDIO: reset_reason_ = "sdio"; break;
    default: reset_reason_ = "unknown"; break;
  }
  nvs_flash_init();
  nvs_handle_t handle = 0;
  if (nvs_open(NVS_NAMESPACE, NVS_READONLY, &handle) != ESP_OK) return;
  nvs_get_u32(handle, NVS_BOOT_KEY, &boot_count_);
  nvs_get_u32(handle, NVS_API_DISC_KEY, &api_disconnect_count_);
  nvs_get_u32(handle, NVS_NUDGE_KEY, &watchdog_nudge_count_);
  nvs_close(handle);
#endif
}

}  // namespace dual_mode
}  // namespace esphome
