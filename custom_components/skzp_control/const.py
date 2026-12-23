"""Stałe używane przez integrację."""

DOMAIN = "skzp_control"
WATCHDOG_INTERVAL_SECONDS = 1
MAX_FRAME_BYTES = 64 * 1024
COMMAND_WRITE_TIMEOUT_SECONDS = 10
CONNECTION_CLOSE_TIMEOUT_SECONDS = 3

CONF_NUMBER_SEND_DELAY = "number_send_delay"
CONF_BOILER_TEMP_MAX = "boiler_temp_max"
DEFAULT_BOILER_TEMP_MAX = 80
MIN_BOILER_TEMP_MAX = 60
MAX_BOILER_TEMP_MAX = 90
CONF_COMMAND_RETRY_COUNT = "command_retry_count"
CONF_COMMAND_RETRY_DELAY = "command_retry_delay"
CONF_COMMAND_CONFIRM_TIMEOUT = "command_confirm_timeout"
CONF_NO_DATA_TIMEOUT = "no_data_timeout"
CONF_RECONNECT_DELAY = "reconnect_delay"
CONF_NOTIFY_CONNECTION_LOST = "notify_connection_lost"
CONF_NOTIFY_CONNECTION_RESTORED = "notify_connection_restored"
CONF_CLOCK_ISSUE = "clock_issue"
CONF_PANEL_PING = "panel_connection_indicator"
CONF_DISABLED_ENTITIES = "disabled_entities"
CONF_KNOWN_ENTITIES = "known_entities"
CONF_DEVICE_MODEL = "device_model"

PROFILE_STORAGE_VERSION = 1
PROFILE_STORES = f"{DOMAIN}_profiles"

DEFAULT_NUMBER_SEND_DELAY = 1.0
MIN_NUMBER_SEND_DELAY = 0.0
MAX_NUMBER_SEND_DELAY = 10.0

DEFAULT_COMMAND_RETRY_COUNT = 1
MIN_COMMAND_RETRY_COUNT = 0
MAX_COMMAND_RETRY_COUNT = 5

DEFAULT_COMMAND_RETRY_DELAY = 1.0
MIN_COMMAND_RETRY_DELAY = 0.0
MAX_COMMAND_RETRY_DELAY = 10.0

# Sterownik potwierdza zmianę w ramce co 3 s, zwykle po 3–6 s od wysłania.
DEFAULT_COMMAND_CONFIRM_TIMEOUT = 8.0
MIN_COMMAND_CONFIRM_TIMEOUT = 5.0
MAX_COMMAND_CONFIRM_TIMEOUT = 30.0

DEFAULT_NO_DATA_TIMEOUT = 30.0
MIN_NO_DATA_TIMEOUT = 10.0
MAX_NO_DATA_TIMEOUT = 300.0

DEFAULT_RECONNECT_DELAY = 5.0
MIN_RECONNECT_DELAY = 1.0
MAX_RECONNECT_DELAY = 30.0

DEFAULT_NOTIFY_CONNECTION_LOST = True
DEFAULT_NOTIFY_CONNECTION_RESTORED = False
DEFAULT_CLOCK_ISSUE = False
DEFAULT_PANEL_PING = False

# Baza gasi kontrolkę I001 po 10 cyklach (ok. 10 s) bez polecenia Ping.
PING_INTERVAL_SECONDS = 5
PING_RETRY_SECONDS = 0.2

# Hassfest nie dopuszcza adresów w tłumaczeniach.
MODULE_GUIDE_URL = "https://github.com/adoibels/ha-skzp-control#konfiguracja-modu%C5%82u"

# Frontend formatuje tłumaczenia kroków jako komunikaty ICU, które odrzucają
# znaczniki z atrybutami (INVALID_TAG). Ramki trafiają więc do tłumaczeń
# przez symbole zastępcze, których wartości nie są parsowane. Hassfest odrzuca
# HTML także w sekcji „common”, dlatego translate() dodaje je tam sam.
ALERT_MARKUP = {
    "alert_error": '<ha-alert alert-type="error">',
    "alert_warning": '<ha-alert alert-type="warning">',
    "alert_success": '<ha-alert alert-type="success">',
    "alert_info": '<ha-alert alert-type="info">',
    "alert_end": "</ha-alert>",
    "br": "<br>",
}
