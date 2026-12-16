#pragma once

#include "esphome/core/defines.h"

#ifdef USE_BLUETOOTH_PROXY

#include <cstdint>
#include <deque>
#include <mutex>
#include <span>
#include <vector>

#include "esphome/components/api/api_connection.h"
#include "esphome/components/api/api_pb2.h"
#include "esphome/core/component.h"
#include "esphome/core/helpers.h"

// Custom NimBLE bluetooth_proxy override (see __init__.py for why).
//
// Implements exactly the surface esphome/components/api/api_connection.cpp
// calls under USE_BLUETOOTH_PROXY / USE_BLUETOOTH_PROXY_CONNECTIONS:
// advertisement subscription + raw forwarding, scanner state/mode, and
// (when active) device connect/disconnect/pair/unpair/clear-cache,
// GATT service discovery, read/write, descriptor read/write, notify,
// connection params, and connections-free accounting. 3 slots.
//
// Boot-mode gate: mode is persisted in NVS ("irk_dual"/"mode",
// 0=proxy, 1=capture; contract in dual_mode.h). Capture mode: feature
// flags 0, no Bluetooth calls at all, irk_capture owns NimBLE. Proxy
// mode: this component initializes NimBLE (central+observer), clears
// the RAM bond store, and irk_capture is gated off, so no capture
// advertising or GATT service exists in a proxy boot.
//
// Threading: NimBLE callbacks run on the host task. They never call
// the API directly; they copy results into a bounded outbound queue
// that loop() drains on the main task. Advertisement batches are
// filled under the same mutex and flushed from loop().

namespace esphome::bluetooth_proxy {

enum BluetoothProxyFeature : uint32_t {
  FEATURE_PASSIVE_SCAN = 1 << 0,
  FEATURE_ACTIVE_CONNECTIONS = 1 << 1,
  FEATURE_REMOTE_CACHING = 1 << 2,
  FEATURE_PAIRING = 1 << 3,
  FEATURE_CACHE_CLEARING = 1 << 4,
  FEATURE_RAW_ADVERTISEMENTS = 1 << 5,
  FEATURE_STATE_AND_MODE = 1 << 6,
  FEATURE_CONNECTION_PARAMS_SETTING = 1 << 7,
};

enum BluetoothProxySubscriptionFlag : uint32_t {
  SUBSCRIPTION_RAW_ADVERTISEMENTS = 1 << 0,
};

#ifdef USE_BLUETOOTH_PROXY_CONNECTIONS
struct GattDescriptor {
  uint16_t handle{0};
  uint8_t uuid_type{0};
  uint32_t uuid_short{0};
  uint8_t uuid128[16]{};
};
struct GattCharacteristic {
  uint16_t def_handle{0};
  uint16_t val_handle{0};
  uint8_t properties{0};
  uint8_t uuid_type{0};
  uint32_t uuid_short{0};
  uint8_t uuid128[16]{};
  std::vector<GattDescriptor> descriptors;
};
struct GattService {
  uint16_t start_handle{0};
  uint16_t end_handle{0};
  uint8_t uuid_type{0};
  uint32_t uuid_short{0};
  uint8_t uuid128[16]{};
  std::vector<GattCharacteristic> characteristics;
};

enum class SlotState : uint8_t { FREE, CONNECTING, CONNECTED, DISCONNECTING };
enum class PendingOp : uint8_t {
  NONE,
  MTU,
  DISCOVER_SERVICES,
  DISCOVER_CHARS,
  DISCOVER_DESCS,
  READ,
  WRITE,
  READ_DESC,
  WRITE_DESC,
  NOTIFY_WRITE,
};

struct ConnectionSlot {
  SlotState state{SlotState::FREE};
  uint64_t address{0};
  uint8_t addr_type{0};
  uint16_t conn_handle{0xFFFF};
  uint16_t mtu{23};
  bool connected_reported{false};
  bool pair_requested{false};
  PendingOp pending{PendingOp::NONE};
  uint16_t pending_handle{0};
  size_t discover_service_idx{0};
  size_t discover_char_idx{0};
  std::vector<GattService> services;
  bool services_discovered{false};
};
#endif  // USE_BLUETOOTH_PROXY_CONNECTIONS

class BluetoothProxy final : public Component {
 public:
  BluetoothProxy();
  void setup() override;
  void loop() override;
  void dump_config() override;
  float get_setup_priority() const override { return setup_priority::AFTER_WIFI - 1.0f; }

  void set_active(bool active) { this->active_ = active; }
  bool has_active() { return this->active_; }
  void set_scan_params(uint32_t interval_ms, uint32_t window_ms) {
    this->scan_interval_ms_ = interval_ms;
    this->scan_window_ms_ = window_ms;
  }
  void set_scan_active(bool active) { this->scan_active_ = active; }
  bool proxy_mode() const { return this->proxy_mode_; }

  // --- api_connection.cpp surface ---
  void subscribe_api_connection(api::APIConnection *api_connection, uint32_t flags);
  void unsubscribe_api_connection(api::APIConnection *api_connection);
  api::APIConnection *get_api_connection() { return this->api_connection_; }
  void bluetooth_scanner_set_mode(bool active);

#ifdef USE_BLUETOOTH_PROXY_CONNECTIONS
  void bluetooth_device_request(const api::BluetoothDeviceRequest &msg);
  void bluetooth_gatt_read(const api::BluetoothGATTReadRequest &msg);
  void bluetooth_gatt_write(const api::BluetoothGATTWriteRequest &msg);
  void bluetooth_gatt_read_descriptor(const api::BluetoothGATTReadDescriptorRequest &msg);
  void bluetooth_gatt_write_descriptor(const api::BluetoothGATTWriteDescriptorRequest &msg);
  void bluetooth_gatt_send_services(const api::BluetoothGATTGetServicesRequest &msg);
  void bluetooth_gatt_notify(const api::BluetoothGATTNotifyRequest &msg);
  void bluetooth_set_connection_params(const api::BluetoothSetConnectionParamsRequest &msg);
  void send_connections_free(api::APIConnection *api_connection);
#endif

  uint32_t get_legacy_version() const {
    // 0 = no proxy (capture boot), 1 = passive only,
    // 4 = active + pairing, no remote cache.
    if (!this->proxy_mode_) {
      return 0;
    }
    return this->active_ ? 4 : 1;
  }
  uint32_t get_feature_flags() const {
    if (!this->proxy_mode_) {
      return 0;  // capture boot: HA must not register a scanner
    }
    uint32_t flags = FEATURE_PASSIVE_SCAN | FEATURE_RAW_ADVERTISEMENTS | FEATURE_STATE_AND_MODE;
    if (this->active_) {
      flags |= FEATURE_ACTIVE_CONNECTIONS | FEATURE_PAIRING | FEATURE_CACHE_CLEARING |
               FEATURE_CONNECTION_PARAMS_SETTING;
      // No FEATURE_REMOTE_CACHING: service tables live in RAM per
      // connection and are rediscovered; clear-cache is accepted and
      // drops the RAM table.
    }
    return flags;
  }
  void get_bluetooth_mac_address_pretty(std::span<char, MAC_ADDRESS_PRETTY_BUFFER_SIZE> output);

  uint32_t advertisements_forwarded() const { return this->forwarded_; }
  uint32_t advertisements_dropped() const { return this->dropped_; }

 protected:
  struct OutEvent {
    enum class Type : uint8_t {
      CONNECTED,
      DISCONNECTED,
      PAIRING,
      UNPAIRING,
      CLEAR_CACHE,
      SERVICES_READY,
      GATT_READ,
      GATT_WRITE_DONE,
      GATT_READ_DESC,
      GATT_WRITE_DESC_DONE,
      GATT_NOTIFY_ACK,
      GATT_NOTIFY_DATA,
      GATT_ERROR,
      CONNECTIONS_FREE,
      SET_CONN_PARAMS,
    };
    Type type;
    uint64_t address{0};
    uint16_t handle{0};
    int32_t error{0};
    bool flag{false};
    uint16_t mtu{0};
    std::vector<uint8_t> data;
  };

  void init_nimble_();
  void start_scan_();
  void stop_scan_();
  void flush_pending_advertisements_();
  void send_scanner_state_();
  void queue_event_(OutEvent &&event);
  void drain_events_();
  void send_event_(const OutEvent &event);
  static int disc_event_cb_(void *event, void *arg);

#ifdef USE_BLUETOOTH_PROXY_CONNECTIONS
  ConnectionSlot *find_slot_(uint64_t address);
  ConnectionSlot *free_slot_();
  void connect_(uint64_t address, uint8_t addr_type, bool has_addr_type);
  void disconnect_(uint64_t address);
  void start_discovery_(ConnectionSlot *slot);
  void send_services_(uint64_t address);
  void send_connections_free_();
  static int conn_event_cb_(void *event, void *arg);
  // GATT procedure callbacks; arg is the slot pointer, the owning
  // proxy is global_bluetooth_proxy. Declared here, defined in .cpp
  // with NimBLE types kept out of this header.
  static int mtu_cb_(uint16_t conn_handle, const void *error, uint16_t mtu, void *arg);
  static int disc_svc_cb_(uint16_t conn_handle, const void *error, const void *service, void *arg);
  static int disc_chr_cb_(uint16_t conn_handle, const void *error, const void *chr, void *arg);
  static int disc_dsc_cb_(uint16_t conn_handle, const void *error, uint16_t chr_val_handle, const void *dsc,
                          void *arg);
  static int attr_cb_(uint16_t conn_handle, const void *error, void *attr, void *arg);

  ConnectionSlot slots_[BLUETOOTH_PROXY_MAX_CONNECTIONS];
#endif

  api::APIConnection *api_connection_{nullptr};
  api::BluetoothLERawAdvertisementsResponse response_{};
  std::mutex mutex_;
  std::deque<OutEvent> out_queue_;
  uint32_t scan_interval_ms_{320};
  uint32_t scan_window_ms_{320};
  uint32_t forwarded_{0};
  uint32_t dropped_{0};
  uint32_t events_dropped_{0};
  uint32_t last_flush_ms_{0};
  uint32_t last_scan_retry_ms_{0};
  bool active_{true};
  bool scan_active_{false};
  bool scanning_{false};
  bool subscribed_{false};
  bool proxy_mode_{false};
  bool nimble_ready_{false};
  bool scan_restart_pending_{false};
};

extern BluetoothProxy *global_bluetooth_proxy;  // NOLINT

}  // namespace esphome::bluetooth_proxy

#endif  // USE_BLUETOOTH_PROXY
