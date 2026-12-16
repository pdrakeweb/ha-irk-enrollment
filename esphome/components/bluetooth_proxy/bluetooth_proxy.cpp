#include "bluetooth_proxy.h"

#ifdef USE_BLUETOOTH_PROXY

#include <cstring>

#include "esphome/core/log.h"

#ifdef USE_ESP32
#include <esp_mac.h>
#include <nvs.h>
#include <nvs_flash.h>

#include "host/ble_gap.h"
#include "host/ble_gatt.h"
#include "host/ble_hs.h"
#include "host/ble_store.h"
#include "nimble/nimble_port.h"
#include "nimble/nimble_port_freertos.h"
#include "os/os_mbuf.h"

extern "C" void ble_store_config_init(void);
#endif

namespace esphome::bluetooth_proxy {

static const char *const TAG = "bluetooth_proxy.nimble";

// Mode persistence contract (dual_mode.h): NVS "irk_dual"/"mode",
// 0=proxy, 1=capture. Duplicated here because this override must not
// depend on dual_mode being present to link.
static bool read_proxy_mode() {
#ifdef USE_ESP32
  if (nvs_flash_init() != ESP_OK) {
    return true;
  }
  nvs_handle_t handle;
  if (nvs_open("irk_dual", NVS_READONLY, &handle) != ESP_OK) {
    return true;  // unset: proxy is normal duty
  }
  uint8_t mode = 0;
  esp_err_t err = nvs_get_u8(handle, "mode", &mode);
  nvs_close(handle);
  return err != ESP_OK || mode != 1;
#else
  return true;
#endif
}

BluetoothProxy *global_bluetooth_proxy = nullptr;  // NOLINT

BluetoothProxy::BluetoothProxy() { global_bluetooth_proxy = this; }

void BluetoothProxy::setup() {
  this->proxy_mode_ = read_proxy_mode();
  if (!this->proxy_mode_) {
    ESP_LOGI(TAG, "Capture mode: proxy inert, feature flags 0, irk_capture owns NimBLE");
    return;
  }
  ESP_LOGI(TAG, "Proxy mode: initializing NimBLE central+observer, %d connection slots",
           BLUETOOTH_PROXY_MAX_CONNECTIONS);
  this->init_nimble_();
}

void BluetoothProxy::init_nimble_() {
#ifdef USE_ESP32
  int rc = nimble_port_init();
  if (rc != 0) {
    ESP_LOGE(TAG, "nimble_port_init failed rc=%d", rc);
    this->mark_failed(LOG_STR("NimBLE host initialization failed"));
    return;
  }
  ble_hs_cfg.reset_cb = [](int reason) {
    ESP_LOGW(TAG, "NimBLE reset reason=%d", reason);
    if (global_bluetooth_proxy != nullptr) {
      global_bluetooth_proxy->nimble_ready_ = false;
      global_bluetooth_proxy->scanning_ = false;
    }
  };
  ble_hs_cfg.sync_cb = []() {
    ESP_LOGI(TAG, "NimBLE host synced");
    if (global_bluetooth_proxy != nullptr) {
      global_bluetooth_proxy->nimble_ready_ = true;
      global_bluetooth_proxy->scan_restart_pending_ = true;
    }
  };
  // Same security posture as capture: Just Works, Secure Connections,
  // bonding with identity key distribution. Bonds are RAM-only
  // (CONFIG_BT_NIMBLE_NVS_PERSIST off) and cleared below, so nothing
  // from a capture ceremony can survive into a proxy boot or back.
  ble_hs_cfg.sm_bonding = 1;
  ble_hs_cfg.sm_mitm = 0;
  ble_hs_cfg.sm_sc = 1;
  ble_hs_cfg.sm_io_cap = BLE_HS_IO_NO_INPUT_OUTPUT;
  ble_hs_cfg.sm_our_key_dist = BLE_SM_PAIR_KEY_DIST_ENC | BLE_SM_PAIR_KEY_DIST_ID;
  ble_hs_cfg.sm_their_key_dist = BLE_SM_PAIR_KEY_DIST_ENC | BLE_SM_PAIR_KEY_DIST_ID;
  ble_store_config_init();
  rc = ble_store_clear();
  if (rc != 0) {
    ESP_LOGE(TAG, "ble_store_clear on boot failed rc=%d", rc);
    this->mark_failed(LOG_STR("BLE bond store clear failed"));
    return;
  }
  nimble_port_freertos_init([](void *) {
    nimble_port_run();
    nimble_port_freertos_deinit();
    vTaskDelete(nullptr);
  });
#endif
}

void BluetoothProxy::dump_config() {
  ESP_LOGCONFIG(TAG, "Bluetooth Proxy (custom NimBLE override):");
  ESP_LOGCONFIG(TAG, "  Boot mode: %s", this->proxy_mode_ ? "proxy" : "capture (proxy inert)");
  ESP_LOGCONFIG(TAG, "  Active connections: %s, slots: %d", this->active_ ? "yes" : "no",
                BLUETOOTH_PROXY_MAX_CONNECTIONS);
  ESP_LOGCONFIG(TAG, "  Scan interval/window: %u/%u ms, active scan: %s", (unsigned) this->scan_interval_ms_,
                (unsigned) this->scan_window_ms_, this->scan_active_ ? "yes" : "no");
  ESP_LOGCONFIG(TAG, "  Advertisements forwarded: %u, dropped: %u, events dropped: %u",
                (unsigned) this->forwarded_, (unsigned) this->dropped_, (unsigned) this->events_dropped_);
}

void BluetoothProxy::loop() {
  if (!this->proxy_mode_) {
    return;
  }
#ifdef USE_ESP32
  bool connecting = false;
#ifdef USE_BLUETOOTH_PROXY_CONNECTIONS
  for (auto &slot : this->slots_) {
    connecting = connecting || slot.state == SlotState::CONNECTING;
  }
#endif
  if (this->nimble_ready_ && !this->scanning_ && !connecting && millis() - this->last_scan_retry_ms_ >= 1000) {
    this->last_scan_retry_ms_ = millis();
    this->start_scan_();
  }
#endif
  if (this->response_.advertisements_len > 0 && millis() - this->last_flush_ms_ >= 200) {
    this->flush_pending_advertisements_();
  }
  this->drain_events_();
}

void BluetoothProxy::start_scan_() {
#ifdef USE_ESP32
  if (!this->nimble_ready_ || this->scanning_) {
    return;
  }
  ble_gap_disc_params params{};
  params.itvl = static_cast<uint16_t>(this->scan_interval_ms_ * 1000 / 625);
  params.window = static_cast<uint16_t>(this->scan_window_ms_ * 1000 / 625);
  if (params.window > params.itvl) {
    params.window = params.itvl;
  }
  params.filter_policy = BLE_HCI_SCAN_FILT_NO_WL;
  params.limited = 0;
  params.passive = this->scan_active_ ? 0 : 1;
  params.filter_duplicates = 0;  // Bermuda wants repeated RSSI samples
  // Public identity address: stable scanner/central identity across
  // reboots, which Bermuda area assignment keys off.
  int rc = ble_gap_disc(BLE_OWN_ADDR_PUBLIC, BLE_HS_FOREVER, &params,
                        reinterpret_cast<ble_gap_event_fn *>(&BluetoothProxy::disc_event_cb_), this);
  if (rc == 0 || rc == BLE_HS_EALREADY) {
    if (!this->scanning_) {
      ESP_LOGI(TAG, "Scan started (%s, %u/%u ms)", this->scan_active_ ? "active" : "passive",
               (unsigned) this->scan_interval_ms_, (unsigned) this->scan_window_ms_);
    }
    this->scanning_ = true;
    this->send_scanner_state_();
  } else {
    ESP_LOGW(TAG, "ble_gap_disc rc=%d", rc);
  }
#endif
}

void BluetoothProxy::stop_scan_() {
#ifdef USE_ESP32
  if (this->scanning_) {
    ble_gap_disc_cancel();
    this->scanning_ = false;
  }
#endif
}

// Host task. Bounded copy into the preallocated batch under mutex;
// drop-and-count when full or unsubscribed. No API call, no logging.
int BluetoothProxy::disc_event_cb_(void *event_v, void *arg) {
#ifdef USE_ESP32
  auto *self = static_cast<BluetoothProxy *>(arg);
  auto *event = static_cast<ble_gap_event *>(event_v);
  if (event->type == BLE_GAP_EVENT_DISC_COMPLETE) {
    self->scanning_ = false;
    self->scan_restart_pending_ = true;
    return 0;
  }
  if (event->type != BLE_GAP_EVENT_DISC) {
    return 0;
  }
  std::lock_guard<std::mutex> lock(self->mutex_);
  if (!self->subscribed_ || self->api_connection_ == nullptr) {
    return 0;
  }
  if (self->response_.advertisements_len >= BLUETOOTH_PROXY_ADVERTISEMENT_BATCH_SIZE) {
    self->dropped_++;
    return 0;
  }
  auto &adv = self->response_.advertisements[self->response_.advertisements_len];
  uint64_t address = 0;
  for (int i = 0; i < 6; i++) {
    address = (address << 8) | event->disc.addr.val[5 - i];
  }
  adv.address = address;
  adv.rssi = event->disc.rssi;
  adv.address_type = event->disc.addr.type;
  uint8_t len = event->disc.length_data > sizeof(adv.data) ? static_cast<uint8_t>(sizeof(adv.data))
                                                            : event->disc.length_data;
  adv.data_len = len;
  std::memcpy(adv.data, event->disc.data, len);
  self->response_.advertisements_len++;
  self->forwarded_++;
#endif
  return 0;
}

void BluetoothProxy::flush_pending_advertisements_() {
  api::BluetoothLERawAdvertisementsResponse batch;
  {
    std::lock_guard<std::mutex> lock(this->mutex_);
    if (this->response_.advertisements_len == 0 || this->api_connection_ == nullptr) {
      this->response_.advertisements_len = 0;
      return;
    }
    batch = this->response_;
    this->response_.advertisements_len = 0;
  }
  (void) this->api_connection_->send_message(batch);
  this->last_flush_ms_ = millis();
}

void BluetoothProxy::subscribe_api_connection(api::APIConnection *api_connection, uint32_t flags) {
  // Newest subscriber wins, matching stock behavior.
  {
    std::lock_guard<std::mutex> lock(this->mutex_);
    this->api_connection_ = api_connection;
    this->subscribed_ = true;
  }
  ESP_LOGI(TAG, "API subscribed to advertisements (flags=%u)", (unsigned) flags);
  this->send_scanner_state_();
}

void BluetoothProxy::unsubscribe_api_connection(api::APIConnection *api_connection) {
  std::lock_guard<std::mutex> lock(this->mutex_);
  if (this->api_connection_ == api_connection) {
    this->api_connection_ = nullptr;
    this->subscribed_ = false;
    this->response_.advertisements_len = 0;
  }
}

void BluetoothProxy::bluetooth_scanner_set_mode(bool active) {
  if (!this->proxy_mode_) {
    this->send_scanner_state_();
    return;
  }
  if (active == this->scan_active_) {
    this->send_scanner_state_();
    return;
  }
  this->scan_active_ = active;
  ESP_LOGI(TAG, "Scanner mode -> %s", active ? "active" : "passive");
  this->stop_scan_();
  this->start_scan_();
  this->send_scanner_state_();
}

void BluetoothProxy::send_scanner_state_() {
  if (this->api_connection_ == nullptr) {
    return;
  }
  api::BluetoothScannerStateResponse resp;
  resp.state = !this->proxy_mode_ ? api::enums::BLUETOOTH_SCANNER_STATE_STOPPED
               : this->scanning_  ? api::enums::BLUETOOTH_SCANNER_STATE_RUNNING
                                  : api::enums::BLUETOOTH_SCANNER_STATE_IDLE;
  resp.mode = this->scan_active_ ? api::enums::BLUETOOTH_SCANNER_MODE_ACTIVE
                                 : api::enums::BLUETOOTH_SCANNER_MODE_PASSIVE;
  resp.configured_mode = resp.mode;
  (void) this->api_connection_->send_message(resp);
}

void BluetoothProxy::get_bluetooth_mac_address_pretty(std::span<char, MAC_ADDRESS_PRETTY_BUFFER_SIZE> output) {
  output[0] = '\0';
#ifdef USE_ESP32
  // Stable public Bluetooth MAC in both modes. Bermuda keys scanner
  // identity off this value; capture mode reports the same address
  // with feature flags 0, so identity never rotates between modes.
  uint8_t mac[6] = {};
  if (esp_read_mac(mac, ESP_MAC_BT) != ESP_OK) {
    return;
  }
  format_mac_addr_upper(mac, output.data());
#endif
}

void BluetoothProxy::queue_event_(OutEvent &&event) {
  std::lock_guard<std::mutex> lock(this->mutex_);
  if (this->out_queue_.size() >= 64) {
    this->events_dropped_++;
    return;
  }
  this->out_queue_.push_back(std::move(event));
}

void BluetoothProxy::drain_events_() {
  for (;;) {
    OutEvent event;
    {
      std::lock_guard<std::mutex> lock(this->mutex_);
      if (this->out_queue_.empty()) {
        return;
      }
      event = std::move(this->out_queue_.front());
      this->out_queue_.pop_front();
    }
    this->send_event_(event);
  }
}

#ifdef USE_BLUETOOTH_PROXY_CONNECTIONS

namespace {

uint64_t addr_to_u64(const ble_addr_t &addr) {
  uint64_t out = 0;
  for (int i = 0; i < 6; i++) {
    out = (out << 8) | addr.val[5 - i];
  }
  return out;
}

ble_addr_t u64_to_addr(uint64_t address, uint8_t addr_type) {
  ble_addr_t addr{};
  addr.type = addr_type;
  for (int i = 0; i < 6; i++) {
    addr.val[i] = static_cast<uint8_t>(address >> (8 * i));
  }
  return addr;
}

template<typename T>
void copy_uuid(const ble_uuid_any_t &uuid, T &out) {
  out.uuid_type = uuid.u.type;
  out.uuid_short = 0;
  std::memset(out.uuid128, 0, sizeof(out.uuid128));
  if (uuid.u.type == BLE_UUID_TYPE_16) {
    out.uuid_short = uuid.u16.value;
  } else if (uuid.u.type == BLE_UUID_TYPE_32) {
    out.uuid_short = uuid.u32.value;
  } else if (uuid.u.type == BLE_UUID_TYPE_128) {
    std::memcpy(out.uuid128, uuid.u128.value, 16);
  }
}

// Wire packing matches stock fill_128bit_uuid_array: NimBLE stores
// 128-bit UUIDs little-endian, same as Bluedroid/ESPBTUUID.
void fill_uuid(std::array<uint64_t, 2> &uuid_128, uint32_t &short_uuid, uint8_t uuid_type, uint32_t uuid_short,
               const uint8_t uuid128[16], bool efficient) {
  if (efficient && uuid_type != BLE_UUID_TYPE_128) {
    short_uuid = uuid_short;
    return;
  }
  if (uuid_type == BLE_UUID_TYPE_128) {
    const uint8_t *u = uuid128;
    uuid_128[0] = (static_cast<uint64_t>(u[15]) << 56) | (static_cast<uint64_t>(u[14]) << 48) |
                  (static_cast<uint64_t>(u[13]) << 40) | (static_cast<uint64_t>(u[12]) << 32) |
                  (static_cast<uint64_t>(u[11]) << 24) | (static_cast<uint64_t>(u[10]) << 16) |
                  (static_cast<uint64_t>(u[9]) << 8) | u[8];
    uuid_128[1] = (static_cast<uint64_t>(u[7]) << 56) | (static_cast<uint64_t>(u[6]) << 48) |
                  (static_cast<uint64_t>(u[5]) << 40) | (static_cast<uint64_t>(u[4]) << 32) |
                  (static_cast<uint64_t>(u[3]) << 24) | (static_cast<uint64_t>(u[2]) << 16) |
                  (static_cast<uint64_t>(u[1]) << 8) | u[0];
    return;
  }
  uuid_128[0] = (static_cast<uint64_t>(uuid_short) << 32) | 0x00001000ULL;
  uuid_128[1] = 0x800000805F9B34FBULL;
}

std::vector<uint8_t> mbuf_to_vector(struct os_mbuf *om) {
  std::vector<uint8_t> out;
  if (om == nullptr) {
    return out;
  }
  uint16_t len = OS_MBUF_PKTLEN(om);
  out.resize(len);
  if (len > 0) {
    os_mbuf_copydata(om, 0, len, out.data());
  }
  return out;
}

}  // namespace

ConnectionSlot *BluetoothProxy::find_slot_(uint64_t address) {
  for (auto &slot : this->slots_) {
    if (slot.state != SlotState::FREE && slot.address == address) {
      return &slot;
    }
  }
  return nullptr;
}

ConnectionSlot *BluetoothProxy::free_slot_() {
  for (auto &slot : this->slots_) {
    if (slot.state == SlotState::FREE) {
      return &slot;
    }
  }
  return nullptr;
}

void BluetoothProxy::send_connections_free_() {
  if (this->api_connection_ == nullptr) {
    return;
  }
  api::BluetoothConnectionsFreeResponse resp;
  resp.limit = BLUETOOTH_PROXY_MAX_CONNECTIONS;
  uint32_t used = 0;
  size_t idx = 0;
  for (auto &slot : this->slots_) {
    if (slot.state != SlotState::FREE) {
      used++;
      if (idx < resp.allocated.size()) {
        resp.allocated[idx++] = slot.address;
      }
    }
  }
  resp.free = BLUETOOTH_PROXY_MAX_CONNECTIONS - used;
  (void) this->api_connection_->send_message(resp);
}

void BluetoothProxy::send_connections_free(api::APIConnection *api_connection) {
  // Stock sends to the requesting connection; the subscribed
  // connection is the same HA client in practice.
  if (api_connection != nullptr) {
    this->api_connection_ = api_connection;
  }
  this->send_connections_free_();
}

void BluetoothProxy::connect_(uint64_t address, uint8_t addr_type, bool has_addr_type) {
  if (!this->proxy_mode_ || !this->nimble_ready_) {
    OutEvent ev;
    ev.type = OutEvent::Type::DISCONNECTED;
    ev.address = address;
    ev.error = BLE_HS_ENOTSYNCED;
    this->queue_event_(std::move(ev));
    return;
  }
  ConnectionSlot *slot = this->find_slot_(address);
  if (slot != nullptr) {
    if (slot->state == SlotState::CONNECTED && slot->connected_reported) {
      OutEvent ev;
      ev.type = OutEvent::Type::CONNECTED;
      ev.address = address;
      ev.mtu = slot->mtu;
      this->queue_event_(std::move(ev));
    }
    return;  // already connecting/connected
  }
  slot = this->free_slot_();
  if (slot == nullptr) {
    ESP_LOGW(TAG, "Connect refused: all %d slots in use", BLUETOOTH_PROXY_MAX_CONNECTIONS);
    OutEvent ev;
    ev.type = OutEvent::Type::DISCONNECTED;
    ev.address = address;
    ev.error = BLE_HS_ENOMEM;
    this->queue_event_(std::move(ev));
    this->send_connections_free_();
    return;
  }
  *slot = ConnectionSlot{};
  slot->state = SlotState::CONNECTING;
  slot->address = address;
  // HA sends address_type on current API versions. Without it, public
  // is the only safe guess; a random-address device then fails to
  // connect and HA retries with the type it learned from advertisements.
  slot->addr_type = has_addr_type ? addr_type : BLE_ADDR_PUBLIC;
  ble_addr_t peer = u64_to_addr(address, slot->addr_type);
  // Discovery and connection initiation contend for the controller;
  // pause scanning, loop() restarts it after the attempt resolves.
  this->stop_scan_();
  int rc = ble_gap_connect(BLE_OWN_ADDR_PUBLIC, &peer, 10000, nullptr,
                           reinterpret_cast<ble_gap_event_fn *>(&BluetoothProxy::conn_event_cb_), slot);
  if (rc != 0) {
    ESP_LOGW(TAG, "ble_gap_connect rc=%d", rc);
    slot->state = SlotState::FREE;
    OutEvent ev;
    ev.type = OutEvent::Type::DISCONNECTED;
    ev.address = address;
    ev.error = rc;
    this->queue_event_(std::move(ev));
    this->scan_restart_pending_ = true;
  }
  this->send_connections_free_();
}

void BluetoothProxy::disconnect_(uint64_t address) {
  ConnectionSlot *slot = this->find_slot_(address);
  if (slot == nullptr || slot->state == SlotState::FREE) {
    OutEvent ev;
    ev.type = OutEvent::Type::DISCONNECTED;
    ev.address = address;
    this->queue_event_(std::move(ev));
    return;
  }
  if (slot->state == SlotState::CONNECTING) {
    ble_gap_conn_cancel();
    return;  // connect callback reports the failure
  }
  slot->state = SlotState::DISCONNECTING;
  int rc = ble_gap_terminate(slot->conn_handle, BLE_ERR_REM_USER_CONN_TERM);
  if (rc != 0) {
    ESP_LOGW(TAG, "ble_gap_terminate rc=%d", rc);
  }
}

void BluetoothProxy::bluetooth_device_request(const api::BluetoothDeviceRequest &msg) {
  using api::enums::BluetoothDeviceRequestType;
  switch (msg.request_type) {
    case BluetoothDeviceRequestType::BLUETOOTH_DEVICE_REQUEST_TYPE_CONNECT:
    case BluetoothDeviceRequestType::BLUETOOTH_DEVICE_REQUEST_TYPE_CONNECT_V3_WITH_CACHE:
    case BluetoothDeviceRequestType::BLUETOOTH_DEVICE_REQUEST_TYPE_CONNECT_V3_WITHOUT_CACHE:
      // No remote cache: with-cache and without-cache both connect and
      // rediscover on get-services. Feature flags say so.
      this->connect_(msg.address, static_cast<uint8_t>(msg.address_type), msg.has_address_type);
      break;
    case BluetoothDeviceRequestType::BLUETOOTH_DEVICE_REQUEST_TYPE_DISCONNECT:
      this->disconnect_(msg.address);
      break;
    case BluetoothDeviceRequestType::BLUETOOTH_DEVICE_REQUEST_TYPE_PAIR: {
      ConnectionSlot *slot = this->find_slot_(msg.address);
      if (slot == nullptr || slot->state != SlotState::CONNECTED) {
        OutEvent ev;
        ev.type = OutEvent::Type::PAIRING;
        ev.address = msg.address;
        ev.flag = false;
        ev.error = BLE_HS_ENOTCONN;
        this->queue_event_(std::move(ev));
        break;
      }
      ble_gap_conn_desc desc{};
      if (ble_gap_conn_find(slot->conn_handle, &desc) == 0 && desc.sec_state.encrypted) {
        OutEvent ev;
        ev.type = OutEvent::Type::PAIRING;
        ev.address = msg.address;
        ev.flag = desc.sec_state.bonded;
        ev.error = 0;
        this->queue_event_(std::move(ev));
        break;
      }
      slot->pair_requested = true;
      int rc = ble_gap_security_initiate(slot->conn_handle);
      if (rc != 0) {
        slot->pair_requested = false;
        OutEvent ev;
        ev.type = OutEvent::Type::PAIRING;
        ev.address = msg.address;
        ev.flag = false;
        ev.error = rc;
        this->queue_event_(std::move(ev));
      }
      break;
    }
    case BluetoothDeviceRequestType::BLUETOOTH_DEVICE_REQUEST_TYPE_UNPAIR: {
      ble_addr_t peer = u64_to_addr(msg.address, msg.has_address_type ? static_cast<uint8_t>(msg.address_type)
                                                                       : BLE_ADDR_PUBLIC);
      ConnectionSlot *slot = this->find_slot_(msg.address);
      if (slot != nullptr && slot->state == SlotState::CONNECTED) {
        ble_gap_conn_desc desc{};
        if (ble_gap_conn_find(slot->conn_handle, &desc) == 0) {
          peer = desc.peer_id_addr;
        }
      }
      int rc = ble_store_util_delete_peer(&peer);
      OutEvent ev;
      ev.type = OutEvent::Type::UNPAIRING;
      ev.address = msg.address;
      ev.flag = rc == 0;
      ev.error = rc;
      this->queue_event_(std::move(ev));
      break;
    }
    case BluetoothDeviceRequestType::BLUETOOTH_DEVICE_REQUEST_TYPE_CLEAR_CACHE: {
      ConnectionSlot *slot = this->find_slot_(msg.address);
      if (slot != nullptr) {
        slot->services.clear();
        slot->services_discovered = false;
      }
      OutEvent ev;
      ev.type = OutEvent::Type::CLEAR_CACHE;
      ev.address = msg.address;
      ev.flag = true;
      this->queue_event_(std::move(ev));
      break;
    }
  }
}

int BluetoothProxy::conn_event_cb_(void *event_v, void *arg) {
  auto *self = global_bluetooth_proxy;
  auto *slot = static_cast<ConnectionSlot *>(arg);
  auto *event = static_cast<ble_gap_event *>(event_v);
  if (self == nullptr || slot == nullptr) {
    return 0;
  }
  switch (event->type) {
    case BLE_GAP_EVENT_CONNECT: {
      if (event->connect.status != 0) {
        ESP_LOGW(TAG, "Connect failed status=%d", event->connect.status);
        uint64_t address = slot->address;
        *slot = ConnectionSlot{};
        OutEvent ev;
        ev.type = OutEvent::Type::DISCONNECTED;
        ev.address = address;
        ev.error = event->connect.status;
        self->queue_event_(std::move(ev));
        OutEvent free_ev;
        free_ev.type = OutEvent::Type::CONNECTIONS_FREE;
        self->queue_event_(std::move(free_ev));
        self->scan_restart_pending_ = true;
        return 0;
      }
      slot->conn_handle = event->connect.conn_handle;
      slot->state = SlotState::CONNECTED;
      slot->pending = PendingOp::MTU;
      int rc = ble_gattc_exchange_mtu(slot->conn_handle,
                                      reinterpret_cast<ble_gatt_mtu_fn *>(&BluetoothProxy::mtu_cb_), slot);
      if (rc != 0) {
        slot->pending = PendingOp::NONE;
        slot->connected_reported = true;
        OutEvent ev;
        ev.type = OutEvent::Type::CONNECTED;
        ev.address = slot->address;
        ev.mtu = slot->mtu;
        self->queue_event_(std::move(ev));
      }
      self->scan_restart_pending_ = true;
      return 0;
    }
    case BLE_GAP_EVENT_DISCONNECT: {
      uint64_t address = slot->address;
      bool was_reported = slot->connected_reported;
      *slot = ConnectionSlot{};
      OutEvent ev;
      ev.type = OutEvent::Type::DISCONNECTED;
      ev.address = address;
      ev.error = was_reported ? 0 : event->disconnect.reason;
      self->queue_event_(std::move(ev));
      OutEvent free_ev;
      free_ev.type = OutEvent::Type::CONNECTIONS_FREE;
      self->queue_event_(std::move(free_ev));
      self->scan_restart_pending_ = true;
      return 0;
    }
    case BLE_GAP_EVENT_ENC_CHANGE: {
      if (slot->pair_requested) {
        slot->pair_requested = false;
        ble_gap_conn_desc desc{};
        bool paired = false;
        if (ble_gap_conn_find(slot->conn_handle, &desc) == 0) {
          paired = desc.sec_state.encrypted && desc.sec_state.bonded;
        }
        OutEvent ev;
        ev.type = OutEvent::Type::PAIRING;
        ev.address = slot->address;
        ev.flag = paired && event->enc_change.status == 0;
        ev.error = event->enc_change.status;
        self->queue_event_(std::move(ev));
      }
      return 0;
    }
    case BLE_GAP_EVENT_NOTIFY_RX: {
      OutEvent ev;
      ev.type = OutEvent::Type::GATT_NOTIFY_DATA;
      ev.address = slot->address;
      ev.handle = event->notify_rx.attr_handle;
      ev.data = mbuf_to_vector(event->notify_rx.om);
      self->queue_event_(std::move(ev));
      return 0;
    }
    case BLE_GAP_EVENT_REPEAT_PAIRING: {
      // Stale bond for this peer: delete it and let pairing proceed,
      // the standard NimBLE central recovery.
      ble_gap_conn_desc desc{};
      if (ble_gap_conn_find(event->repeat_pairing.conn_handle, &desc) == 0) {
        ble_store_util_delete_peer(&desc.peer_id_addr);
      }
      return BLE_GAP_REPEAT_PAIRING_RETRY;
    }
    case BLE_GAP_EVENT_MTU: {
      slot->mtu = event->mtu.value;
      return 0;
    }
    default:
      return 0;
  }
}

int BluetoothProxy::mtu_cb_(uint16_t conn_handle, const void *error_v, uint16_t mtu, void *arg) {
  auto *self = global_bluetooth_proxy;
  auto *slot = static_cast<ConnectionSlot *>(arg);
  const auto *error = static_cast<const ble_gatt_error *>(error_v);
  if (self == nullptr || slot == nullptr) {
    return 0;
  }
  if (error->status == 0 && mtu > 0) {
    slot->mtu = mtu;
  }
  slot->pending = PendingOp::NONE;
  if (!slot->connected_reported) {
    slot->connected_reported = true;
    OutEvent ev;
    ev.type = OutEvent::Type::CONNECTED;
    ev.address = slot->address;
    ev.mtu = slot->mtu;
    self->queue_event_(std::move(ev));
    OutEvent free_ev;
    free_ev.type = OutEvent::Type::CONNECTIONS_FREE;
    self->queue_event_(std::move(free_ev));
  }
  return 0;
}

// --- Service discovery: services -> characteristics -> descriptors ---
// One GATT procedure at a time per slot; callbacks chain the next.

void BluetoothProxy::start_discovery_(ConnectionSlot *slot) {
  slot->services.clear();
  slot->services_discovered = false;
  slot->discover_service_idx = 0;
  slot->discover_char_idx = 0;
  slot->pending = PendingOp::DISCOVER_SERVICES;
  int rc = ble_gattc_disc_all_svcs(slot->conn_handle,
                                   reinterpret_cast<ble_gatt_disc_svc_fn *>(&BluetoothProxy::disc_svc_cb_), slot);
  if (rc != 0) {
    slot->pending = PendingOp::NONE;
    OutEvent ev;
    ev.type = OutEvent::Type::GATT_ERROR;
    ev.address = slot->address;
    ev.handle = 0;
    ev.error = rc;
    this->queue_event_(std::move(ev));
  }
}

int BluetoothProxy::disc_svc_cb_(uint16_t conn_handle, const void *error_v, const void *service_v, void *arg) {
  auto *self = global_bluetooth_proxy;
  auto *slot = static_cast<ConnectionSlot *>(arg);
  const auto *error = static_cast<const ble_gatt_error *>(error_v);
  const auto *service = static_cast<const ble_gatt_svc *>(service_v);
  if (self == nullptr || slot == nullptr) {
    return 0;
  }
  if (error->status == 0 && service != nullptr) {
    GattService svc;
    svc.start_handle = service->start_handle;
    svc.end_handle = service->end_handle;
    copy_uuid(service->uuid, svc);
    slot->services.push_back(std::move(svc));
    return 0;
  }
  if (error->status != BLE_HS_EDONE) {
    slot->pending = PendingOp::NONE;
    OutEvent ev;
    ev.type = OutEvent::Type::GATT_ERROR;
    ev.address = slot->address;
    ev.error = error->status;
    self->queue_event_(std::move(ev));
    return 0;
  }
  // Services done: discover characteristics service by service.
  slot->discover_service_idx = 0;
  if (slot->services.empty()) {
    slot->pending = PendingOp::NONE;
    slot->services_discovered = true;
    OutEvent ev;
    ev.type = OutEvent::Type::SERVICES_READY;
    ev.address = slot->address;
    self->queue_event_(std::move(ev));
    return 0;
  }
  slot->pending = PendingOp::DISCOVER_CHARS;
  const auto &svc = slot->services[0];
  int rc = ble_gattc_disc_all_chrs(conn_handle, svc.start_handle, svc.end_handle,
                                   reinterpret_cast<ble_gatt_chr_fn *>(&BluetoothProxy::disc_chr_cb_), slot);
  if (rc != 0) {
    slot->pending = PendingOp::NONE;
    OutEvent ev;
    ev.type = OutEvent::Type::GATT_ERROR;
    ev.address = slot->address;
    ev.error = rc;
    self->queue_event_(std::move(ev));
  }
  return 0;
}

int BluetoothProxy::disc_chr_cb_(uint16_t conn_handle, const void *error_v, const void *chr_v, void *arg) {
  auto *self = global_bluetooth_proxy;
  auto *slot = static_cast<ConnectionSlot *>(arg);
  const auto *error = static_cast<const ble_gatt_error *>(error_v);
  const auto *chr = static_cast<const ble_gatt_chr *>(chr_v);
  if (self == nullptr || slot == nullptr || slot->discover_service_idx >= slot->services.size()) {
    return 0;
  }
  if (error->status == 0 && chr != nullptr) {
    GattCharacteristic out;
    out.def_handle = chr->def_handle;
    out.val_handle = chr->val_handle;
    out.properties = chr->properties;
    copy_uuid(chr->uuid, out);
    slot->services[slot->discover_service_idx].characteristics.push_back(std::move(out));
    return 0;
  }
  if (error->status != BLE_HS_EDONE) {
    slot->pending = PendingOp::NONE;
    OutEvent ev;
    ev.type = OutEvent::Type::GATT_ERROR;
    ev.address = slot->address;
    ev.error = error->status;
    self->queue_event_(std::move(ev));
    return 0;
  }
  slot->discover_service_idx++;
  if (slot->discover_service_idx < slot->services.size()) {
    const auto &svc = slot->services[slot->discover_service_idx];
    int rc = ble_gattc_disc_all_chrs(conn_handle, svc.start_handle, svc.end_handle,
                                     reinterpret_cast<ble_gatt_chr_fn *>(&BluetoothProxy::disc_chr_cb_), slot);
    if (rc != 0) {
      slot->pending = PendingOp::NONE;
      OutEvent ev;
      ev.type = OutEvent::Type::GATT_ERROR;
      ev.address = slot->address;
      ev.error = rc;
      self->queue_event_(std::move(ev));
    }
    return 0;
  }
  // Characteristics done: descriptors, one characteristic at a time.
  // Descriptor range is val_handle+1 .. next def_handle-1 (or service
  // end). Skip characteristics with no room for descriptors.
  slot->discover_service_idx = 0;
  slot->discover_char_idx = 0;
  slot->pending = PendingOp::DISCOVER_DESCS;
  // Advance to the first characteristic needing descriptor discovery
  // by re-entering the descriptor callback with a synthetic EDONE.
  ble_gatt_error done{};
  done.status = BLE_HS_EDONE;
  // disc_dsc_cb_ advances discover_char_idx before searching, so
  // start one step back.
  slot->discover_char_idx = static_cast<size_t>(-1);
  return BluetoothProxy::disc_dsc_cb_(conn_handle, &done, 0, nullptr, slot);
}

int BluetoothProxy::disc_dsc_cb_(uint16_t conn_handle, const void *error_v, uint16_t chr_val_handle,
                                 const void *dsc_v, void *arg) {
  auto *self = global_bluetooth_proxy;
  auto *slot = static_cast<ConnectionSlot *>(arg);
  const auto *error = static_cast<const ble_gatt_error *>(error_v);
  const auto *dsc = static_cast<const ble_gatt_dsc *>(dsc_v);
  if (self == nullptr || slot == nullptr) {
    return 0;
  }
  if (error->status == 0 && dsc != nullptr) {
    // Attach to the characteristic currently being walked.
    if (slot->discover_service_idx < slot->services.size()) {
      auto &chars = slot->services[slot->discover_service_idx].characteristics;
      if (slot->discover_char_idx < chars.size()) {
        GattDescriptor out;
        out.handle = dsc->handle;
        copy_uuid(dsc->uuid, out);
        chars[slot->discover_char_idx].descriptors.push_back(std::move(out));
      }
    }
    return 0;
  }
  if (error->status != BLE_HS_EDONE) {
    slot->pending = PendingOp::NONE;
    OutEvent ev;
    ev.type = OutEvent::Type::GATT_ERROR;
    ev.address = slot->address;
    ev.error = error->status;
    self->queue_event_(std::move(ev));
    return 0;
  }
  // Advance to the next characteristic with descriptor room.
  for (;;) {
    slot->discover_char_idx++;
    if (slot->discover_service_idx >= slot->services.size()) {
      break;
    }
    auto &svc = slot->services[slot->discover_service_idx];
    if (slot->discover_char_idx >= svc.characteristics.size()) {
      slot->discover_service_idx++;
      slot->discover_char_idx = static_cast<size_t>(-1);
      continue;
    }
    const auto &chr = svc.characteristics[slot->discover_char_idx];
    uint16_t range_end = svc.end_handle;
    if (slot->discover_char_idx + 1 < svc.characteristics.size()) {
      uint16_t next_def = svc.characteristics[slot->discover_char_idx + 1].def_handle;
      if (next_def > 0) {
        range_end = next_def - 1;
      }
    }
    if (chr.val_handle >= range_end) {
      continue;  // no descriptors possible
    }
    int rc = ble_gattc_disc_all_dscs(conn_handle, chr.val_handle, range_end,
                                     reinterpret_cast<ble_gatt_dsc_fn *>(&BluetoothProxy::disc_dsc_cb_), slot);
    if (rc != 0) {
      slot->pending = PendingOp::NONE;
      OutEvent ev;
      ev.type = OutEvent::Type::GATT_ERROR;
      ev.address = slot->address;
      ev.error = rc;
      self->queue_event_(std::move(ev));
    }
    return 0;
  }
  slot->pending = PendingOp::NONE;
  slot->services_discovered = true;
  OutEvent ev;
  ev.type = OutEvent::Type::SERVICES_READY;
  ev.address = slot->address;
  self->queue_event_(std::move(ev));
  return 0;
}

void BluetoothProxy::bluetooth_gatt_send_services(const api::BluetoothGATTGetServicesRequest &msg) {
  ConnectionSlot *slot = this->find_slot_(msg.address);
  if (slot == nullptr || slot->state != SlotState::CONNECTED) {
    OutEvent ev;
    ev.type = OutEvent::Type::GATT_ERROR;
    ev.address = msg.address;
    ev.error = BLE_HS_ENOTCONN;
    this->queue_event_(std::move(ev));
    return;
  }
  if (slot->services_discovered) {
    this->send_services_(msg.address);
    return;
  }
  if (slot->pending != PendingOp::NONE) {
    return;  // discovery already running; SERVICES_READY will send
  }
  this->start_discovery_(slot);
}

void BluetoothProxy::send_services_(uint64_t address) {
  if (this->api_connection_ == nullptr) {
    return;
  }
  ConnectionSlot *slot = this->find_slot_(address);
  if (slot == nullptr) {
    return;
  }
  bool efficient = this->api_connection_->client_supports_api_version(1, 12);
  // One service per message: simple, bounded, HA accumulates until
  // the done response. Stock batches for packet economy; correctness
  // first on this stack.
  for (const auto &svc : slot->services) {
    api::BluetoothGATTGetServicesResponse resp;
    resp.address = address;
    resp.services.resize(1);
    auto &out_svc = resp.services[0];
    out_svc.handle = svc.start_handle;
    fill_uuid(out_svc.uuid, out_svc.short_uuid, svc.uuid_type, svc.uuid_short, svc.uuid128, efficient);
    out_svc.characteristics.init(svc.characteristics.size());
    for (size_t i = 0; i < svc.characteristics.size(); i++) {
      const auto &chr = svc.characteristics[i];
      auto &out_chr = out_svc.characteristics[i];
      out_chr.handle = chr.val_handle;
      out_chr.properties = chr.properties;
      fill_uuid(out_chr.uuid, out_chr.short_uuid, chr.uuid_type, chr.uuid_short, chr.uuid128, efficient);
      out_chr.descriptors.init(chr.descriptors.size());
      for (size_t j = 0; j < chr.descriptors.size(); j++) {
        const auto &dsc = chr.descriptors[j];
        auto &out_dsc = out_chr.descriptors[j];
        out_dsc.handle = dsc.handle;
        fill_uuid(out_dsc.uuid, out_dsc.short_uuid, dsc.uuid_type, dsc.uuid_short, dsc.uuid128, efficient);
      }
    }
    (void) this->api_connection_->send_message(resp);
  }
  api::BluetoothGATTGetServicesDoneResponse done;
  done.address = address;
  (void) this->api_connection_->send_message(done);
}

// --- GATT operations ---

namespace {
bool slot_ready(BluetoothProxy *proxy, ConnectionSlot *slot, uint64_t address, uint16_t handle) {
  (void) proxy;
  return slot != nullptr && slot->state == SlotState::CONNECTED && handle != 0;
}
}  // namespace

int BluetoothProxy::attr_cb_(uint16_t conn_handle, const void *error_v, void *attr_v, void *arg) {
  auto *self = global_bluetooth_proxy;
  auto *slot = static_cast<ConnectionSlot *>(arg);
  const auto *error = static_cast<const ble_gatt_error *>(error_v);
  auto *attr = static_cast<ble_gatt_attr *>(attr_v);
  if (self == nullptr || slot == nullptr) {
    return 0;
  }
  PendingOp op = slot->pending;
  uint16_t handle = slot->pending_handle;
  if (error->status != 0) {
    slot->pending = PendingOp::NONE;
    OutEvent ev;
    ev.type = OutEvent::Type::GATT_ERROR;
    ev.address = slot->address;
    ev.handle = handle;
    ev.error = error->status;
    self->queue_event_(std::move(ev));
    return 0;
  }
  slot->pending = PendingOp::NONE;
  OutEvent ev;
  ev.address = slot->address;
  ev.handle = handle;
  switch (op) {
    case PendingOp::READ:
      ev.type = OutEvent::Type::GATT_READ;
      ev.data = attr != nullptr ? mbuf_to_vector(attr->om) : std::vector<uint8_t>{};
      break;
    case PendingOp::READ_DESC:
      ev.type = OutEvent::Type::GATT_READ_DESC;
      ev.data = attr != nullptr ? mbuf_to_vector(attr->om) : std::vector<uint8_t>{};
      break;
    case PendingOp::WRITE:
      ev.type = OutEvent::Type::GATT_WRITE_DONE;
      break;
    case PendingOp::WRITE_DESC:
      ev.type = OutEvent::Type::GATT_WRITE_DESC_DONE;
      break;
    case PendingOp::NOTIFY_WRITE:
      ev.type = OutEvent::Type::GATT_NOTIFY_ACK;
      break;
    default:
      return 0;
  }
  self->queue_event_(std::move(ev));
  return 0;
}

void BluetoothProxy::bluetooth_gatt_read(const api::BluetoothGATTReadRequest &msg) {
  ConnectionSlot *slot = this->find_slot_(msg.address);
  if (!slot_ready(this, slot, msg.address, msg.handle) || slot->pending != PendingOp::NONE) {
    OutEvent ev;
    ev.type = OutEvent::Type::GATT_ERROR;
    ev.address = msg.address;
    ev.handle = static_cast<uint16_t>(msg.handle);
    ev.error = slot == nullptr ? BLE_HS_ENOTCONN : BLE_HS_EBUSY;
    this->queue_event_(std::move(ev));
    return;
  }
  slot->pending = PendingOp::READ;
  slot->pending_handle = static_cast<uint16_t>(msg.handle);
  int rc = ble_gattc_read(slot->conn_handle, slot->pending_handle,
                          reinterpret_cast<ble_gatt_attr_fn *>(&BluetoothProxy::attr_cb_), slot);
  if (rc != 0) {
    slot->pending = PendingOp::NONE;
    OutEvent ev;
    ev.type = OutEvent::Type::GATT_ERROR;
    ev.address = msg.address;
    ev.handle = slot->pending_handle;
    ev.error = rc;
    this->queue_event_(std::move(ev));
  }
}

void BluetoothProxy::bluetooth_gatt_write(const api::BluetoothGATTWriteRequest &msg) {
  ConnectionSlot *slot = this->find_slot_(msg.address);
  if (!slot_ready(this, slot, msg.address, msg.handle)) {
    OutEvent ev;
    ev.type = OutEvent::Type::GATT_ERROR;
    ev.address = msg.address;
    ev.handle = static_cast<uint16_t>(msg.handle);
    ev.error = BLE_HS_ENOTCONN;
    this->queue_event_(std::move(ev));
    return;
  }
  if (!msg.response) {
    int rc = ble_gattc_write_no_rsp_flat(slot->conn_handle, static_cast<uint16_t>(msg.handle), msg.data, msg.data_len);
    if (rc != 0) {
      OutEvent ev;
      ev.type = OutEvent::Type::GATT_ERROR;
      ev.address = msg.address;
      ev.handle = static_cast<uint16_t>(msg.handle);
      ev.error = rc;
      this->queue_event_(std::move(ev));
    }
    return;
  }
  if (slot->pending != PendingOp::NONE) {
    OutEvent ev;
    ev.type = OutEvent::Type::GATT_ERROR;
    ev.address = msg.address;
    ev.handle = static_cast<uint16_t>(msg.handle);
    ev.error = BLE_HS_EBUSY;
    this->queue_event_(std::move(ev));
    return;
  }
  slot->pending = PendingOp::WRITE;
  slot->pending_handle = static_cast<uint16_t>(msg.handle);
  int rc = ble_gattc_write_flat(slot->conn_handle, slot->pending_handle, msg.data, msg.data_len,
                                reinterpret_cast<ble_gatt_attr_fn *>(&BluetoothProxy::attr_cb_), slot);
  if (rc != 0) {
    slot->pending = PendingOp::NONE;
    OutEvent ev;
    ev.type = OutEvent::Type::GATT_ERROR;
    ev.address = msg.address;
    ev.handle = slot->pending_handle;
    ev.error = rc;
    this->queue_event_(std::move(ev));
  }
}

void BluetoothProxy::bluetooth_gatt_read_descriptor(const api::BluetoothGATTReadDescriptorRequest &msg) {
  ConnectionSlot *slot = this->find_slot_(msg.address);
  if (!slot_ready(this, slot, msg.address, msg.handle) || slot->pending != PendingOp::NONE) {
    OutEvent ev;
    ev.type = OutEvent::Type::GATT_ERROR;
    ev.address = msg.address;
    ev.handle = static_cast<uint16_t>(msg.handle);
    ev.error = slot == nullptr ? BLE_HS_ENOTCONN : BLE_HS_EBUSY;
    this->queue_event_(std::move(ev));
    return;
  }
  slot->pending = PendingOp::READ_DESC;
  slot->pending_handle = static_cast<uint16_t>(msg.handle);
  int rc = ble_gattc_read(slot->conn_handle, slot->pending_handle,
                          reinterpret_cast<ble_gatt_attr_fn *>(&BluetoothProxy::attr_cb_), slot);
  if (rc != 0) {
    slot->pending = PendingOp::NONE;
    OutEvent ev;
    ev.type = OutEvent::Type::GATT_ERROR;
    ev.address = msg.address;
    ev.handle = slot->pending_handle;
    ev.error = rc;
    this->queue_event_(std::move(ev));
  }
}

void BluetoothProxy::bluetooth_gatt_write_descriptor(const api::BluetoothGATTWriteDescriptorRequest &msg) {
  ConnectionSlot *slot = this->find_slot_(msg.address);
  if (!slot_ready(this, slot, msg.address, msg.handle) || slot->pending != PendingOp::NONE) {
    OutEvent ev;
    ev.type = OutEvent::Type::GATT_ERROR;
    ev.address = msg.address;
    ev.handle = static_cast<uint16_t>(msg.handle);
    ev.error = slot == nullptr ? BLE_HS_ENOTCONN : BLE_HS_EBUSY;
    this->queue_event_(std::move(ev));
    return;
  }
  slot->pending = PendingOp::WRITE_DESC;
  slot->pending_handle = static_cast<uint16_t>(msg.handle);
  int rc = ble_gattc_write_flat(slot->conn_handle, slot->pending_handle, msg.data, msg.data_len,
                                reinterpret_cast<ble_gatt_attr_fn *>(&BluetoothProxy::attr_cb_), slot);
  if (rc != 0) {
    slot->pending = PendingOp::NONE;
    OutEvent ev;
    ev.type = OutEvent::Type::GATT_ERROR;
    ev.address = msg.address;
    ev.handle = slot->pending_handle;
    ev.error = rc;
    this->queue_event_(std::move(ev));
  }
}

void BluetoothProxy::bluetooth_gatt_notify(const api::BluetoothGATTNotifyRequest &msg) {
  ConnectionSlot *slot = this->find_slot_(msg.address);
  if (!slot_ready(this, slot, msg.address, msg.handle) || slot->pending != PendingOp::NONE) {
    OutEvent ev;
    ev.type = OutEvent::Type::GATT_ERROR;
    ev.address = msg.address;
    ev.handle = static_cast<uint16_t>(msg.handle);
    ev.error = slot == nullptr ? BLE_HS_ENOTCONN : BLE_HS_EBUSY;
    this->queue_event_(std::move(ev));
    return;
  }
  // Find the CCCD (0x2902) for this characteristic value handle and
  // write notify (0x0001) or indicate (0x0002) per its properties.
  uint16_t cccd_handle = 0;
  uint8_t properties = 0;
  for (const auto &svc : slot->services) {
    for (const auto &chr : svc.characteristics) {
      if (chr.val_handle == msg.handle) {
        properties = chr.properties;
        for (const auto &dsc : chr.descriptors) {
          if (dsc.uuid_type == BLE_UUID_TYPE_16 && dsc.uuid_short == 0x2902) {
            cccd_handle = dsc.handle;
          }
        }
      }
    }
  }
  if (cccd_handle == 0) {
    OutEvent ev;
    ev.type = OutEvent::Type::GATT_ERROR;
    ev.address = msg.address;
    ev.handle = static_cast<uint16_t>(msg.handle);
    ev.error = BLE_HS_ENOENT;
    this->queue_event_(std::move(ev));
    return;
  }
  uint16_t value = 0;
  if (msg.enable) {
    // BLE_GATT_CHR_PROP_NOTIFY 0x10, INDICATE 0x20.
    value = (properties & 0x10) ? 0x0001 : 0x0002;
  }
  uint8_t buf[2] = {static_cast<uint8_t>(value & 0xFF), static_cast<uint8_t>(value >> 8)};
  slot->pending = PendingOp::NOTIFY_WRITE;
  slot->pending_handle = static_cast<uint16_t>(msg.handle);
  int rc = ble_gattc_write_flat(slot->conn_handle, cccd_handle, buf, sizeof(buf),
                                reinterpret_cast<ble_gatt_attr_fn *>(&BluetoothProxy::attr_cb_), slot);
  if (rc != 0) {
    slot->pending = PendingOp::NONE;
    OutEvent ev;
    ev.type = OutEvent::Type::GATT_ERROR;
    ev.address = msg.address;
    ev.handle = slot->pending_handle;
    ev.error = rc;
    this->queue_event_(std::move(ev));
  }
}

void BluetoothProxy::bluetooth_set_connection_params(const api::BluetoothSetConnectionParamsRequest &msg) {
  ConnectionSlot *slot = this->find_slot_(msg.address);
  OutEvent ev;
  ev.type = OutEvent::Type::SET_CONN_PARAMS;
  ev.address = msg.address;
  if (slot == nullptr || slot->state != SlotState::CONNECTED) {
    ev.error = BLE_HS_ENOTCONN;
    this->queue_event_(std::move(ev));
    return;
  }
  ble_gap_upd_params params{};
  params.itvl_min = static_cast<uint16_t>(msg.min_interval);
  params.itvl_max = static_cast<uint16_t>(msg.max_interval);
  params.latency = static_cast<uint16_t>(msg.latency);
  params.supervision_timeout = static_cast<uint16_t>(msg.timeout);
  params.min_ce_len = 0;
  params.max_ce_len = 0;
  ev.error = ble_gap_update_params(slot->conn_handle, &params);
  this->queue_event_(std::move(ev));
}

#endif  // USE_BLUETOOTH_PROXY_CONNECTIONS

void BluetoothProxy::send_event_(const OutEvent &event) {
  if (this->api_connection_ == nullptr) {
    return;
  }
  switch (event.type) {
#ifdef USE_BLUETOOTH_PROXY_CONNECTIONS
    case OutEvent::Type::CONNECTED: {
      api::BluetoothDeviceConnectionResponse resp;
      resp.address = event.address;
      resp.connected = true;
      resp.mtu = event.mtu;
      resp.error = 0;
      (void) this->api_connection_->send_message(resp);
      break;
    }
    case OutEvent::Type::DISCONNECTED: {
      api::BluetoothDeviceConnectionResponse resp;
      resp.address = event.address;
      resp.connected = false;
      resp.mtu = 0;
      resp.error = event.error;
      (void) this->api_connection_->send_message(resp);
      break;
    }
    case OutEvent::Type::PAIRING: {
      api::BluetoothDevicePairingResponse resp;
      resp.address = event.address;
      resp.paired = event.flag;
      resp.error = event.error;
      (void) this->api_connection_->send_message(resp);
      break;
    }
    case OutEvent::Type::UNPAIRING: {
      api::BluetoothDeviceUnpairingResponse resp;
      resp.address = event.address;
      resp.success = event.flag;
      resp.error = event.error;
      (void) this->api_connection_->send_message(resp);
      break;
    }
    case OutEvent::Type::CLEAR_CACHE: {
      api::BluetoothDeviceClearCacheResponse resp;
      resp.address = event.address;
      resp.success = event.flag;
      resp.error = event.error;
      (void) this->api_connection_->send_message(resp);
      break;
    }
    case OutEvent::Type::SERVICES_READY:
      this->send_services_(event.address);
      break;
    case OutEvent::Type::GATT_READ: {
      api::BluetoothGATTReadResponse resp;
      resp.address = event.address;
      resp.handle = event.handle;
      resp.set_data(event.data.data(), event.data.size());
      (void) this->api_connection_->send_message(resp);
      break;
    }
    case OutEvent::Type::GATT_WRITE_DONE: {
      api::BluetoothGATTWriteResponse resp;
      resp.address = event.address;
      resp.handle = event.handle;
      (void) this->api_connection_->send_message(resp);
      break;
    }
    case OutEvent::Type::GATT_READ_DESC: {
      // Descriptor reads share the GATT read response shape in the
      // ESPHome API (no separate descriptor-read response message).
      api::BluetoothGATTReadResponse resp;
      resp.address = event.address;
      resp.handle = event.handle;
      resp.set_data(event.data.data(), event.data.size());
      (void) this->api_connection_->send_message(resp);
      break;
    }
    case OutEvent::Type::GATT_WRITE_DESC_DONE: {
      api::BluetoothGATTWriteResponse resp;
      resp.address = event.address;
      resp.handle = event.handle;
      (void) this->api_connection_->send_message(resp);
      break;
    }
    case OutEvent::Type::GATT_NOTIFY_ACK: {
      api::BluetoothGATTNotifyResponse resp;
      resp.address = event.address;
      resp.handle = event.handle;
      (void) this->api_connection_->send_message(resp);
      break;
    }
    case OutEvent::Type::GATT_NOTIFY_DATA: {
      api::BluetoothGATTNotifyDataResponse resp;
      resp.address = event.address;
      resp.handle = event.handle;
      resp.set_data(event.data.data(), event.data.size());
      (void) this->api_connection_->send_message(resp);
      break;
    }
    case OutEvent::Type::GATT_ERROR: {
      api::BluetoothGATTErrorResponse resp;
      resp.address = event.address;
      resp.handle = event.handle;
      resp.error = event.error;
      (void) this->api_connection_->send_message(resp);
      break;
    }
    case OutEvent::Type::CONNECTIONS_FREE:
      this->send_connections_free_();
      break;
    case OutEvent::Type::SET_CONN_PARAMS: {
      api::BluetoothSetConnectionParamsResponse resp;
      resp.address = event.address;
      resp.error = event.error;
      (void) this->api_connection_->send_message(resp);
      break;
    }
#endif
    default:
      break;
  }
}

}  // namespace esphome::bluetooth_proxy

#endif  // USE_BLUETOOTH_PROXY
