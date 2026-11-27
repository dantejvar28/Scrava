"""Configuracion local de la integracion de solo lectura con Mercado Libre.

Credenciales: LoginDB/Meli_Credentials.env
Cache de tokens rotados: Data/meli_tokens.json

Este modulo no hace llamadas de red ni ejecuta nada al ser importado.
"""

# 1) Imports
import os

from dotenv import dotenv_values

from scrava_core.config import load_config
from scrava_core.runtime import resolve_runtime


# 2) Constantes y configuracion local
PROJECT_ROOT = resolve_runtime().app_root
CREDENTIALS_PATH = PROJECT_ROOT / "LoginDB" / "Meli_Credentials.env"
TOKEN_STORE_PATH = PROJECT_ROOT / "Data" / "meli_tokens.json"

# Valores no vacios leidos de LoginDB/Meli_Credentials.env. Se releen con reload_credentials().
_FILE_VALUES = {}


def _configured_accounts(options):
    """Cuenta -> tupla de variables de entorno, leida de scrava.toml."""
    raw = options.get("accounts") or {}
    if not isinstance(raw, dict):
        return {}

    accounts = {}
    for name, variables in raw.items():
        key = str(name).strip().upper()
        if not key or not isinstance(variables, (list, tuple)):
            continue
        names = [str(variable).strip().upper() for variable in variables]
        if len(names) == 3 and all(names):
            accounts[key] = tuple(names)
    return accounts


def _mercadolibre_options():
    integration = load_config().integrations.get("mercadolibre")
    if integration is None:
        return {}
    return dict(integration.options)


def _default_account(options):
    value = options.get("default_account")
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip().upper()


_OPTIONS = _mercadolibre_options()
ACCOUNTS = _configured_accounts(_OPTIONS)
DEFAULT_ACCOUNT = _default_account(_OPTIONS)


def _read_credentials_file():
    """Lee LoginDB/Meli_Credentials.env y se queda solo con los valores no vacios.

    Se usa dotenv_values (no load_dotenv) porque devuelve un diccionario sin tocar
    os.environ: asi el archivo manda sobre el entorno sin contaminar el proceso.
    """
    if not CREDENTIALS_PATH.is_file():
        return {}
    try:
        raw = dotenv_values(CREDENTIALS_PATH) or {}
    except (OSError, UnicodeDecodeError) as exc:
        raise RuntimeError(f"No se pudo leer {CREDENTIALS_PATH}: {exc}") from exc
    values = {}
    for key, value in raw.items():
        if not key:
            continue
        cleaned = _clean(value)
        if cleaned:
            values[str(key).strip().upper()] = cleaned
    return values


def reload_credentials():
    """Vuelve a leer LoginDB/Meli_Credentials.env. Devuelve cuantas variables quedaron completas.

    Se llama solo al importar el paquete, pero sirve si editaste el archivo con la
    sesion abierta: los valores se resuelven en cada llamada, no se congelan.
    """
    global _FILE_VALUES
    _FILE_VALUES = _read_credentials_file()
    return len(_FILE_VALUES)

API_BASE_URL = "https://api.mercadolibre.com"
OAUTH_TOKEN_URL = f"{API_BASE_URL}/oauth/token"
USER_AGENT = "Scrava-MercadoLibreIntegration/1.0 (solo lectura)"

# Cuenta -> (variable de client_id, variable de client_secret, variable de refresh_token).
# Las cuentas vienen de [integrations.mercadolibre].accounts en scrava.toml.
# Se pueden sumar cuentas en caliente con register_account().

DEFAULT_TIMEOUT_SECONDS = 30
DEFAULT_MAX_RETRIES = 4
DEFAULT_BACKOFF_FACTOR = 0.75
DEFAULT_BACKOFF_JITTER = 0.5
MAX_BACKOFF_SECONDS = 30.0

# El access_token vive 6 h (expires_in=10800). Se renueva antes de que caduque.
TOKEN_EXPIRY_SAFETY_MARGIN_SECONDS = 300

# Limites documentados por Mercado Libre.
ITEMS_SEARCH_MAX_LIMIT = 100
ITEMS_SEARCH_DEEP_PAGING_LIMIT = 1000
BULK_ITEMS_MAX_IDS = 20
# limit=100 combinado con search_type=scan puede devolver HTTP 500 segun la documentacion.
SCROLL_PAGE_LIMIT = 50
PRODUCTS_SEARCH_DEFAULT_LIMIT = 50

RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})


# 3) Helpers privados


def _clean(value):
    """Normaliza un valor: '' y espacios se consideran ausente."""
    if value is None:
        return None
    text = str(value).strip().strip('"').strip("'").strip()
    return text or None


def clean_text(value):
    """Limpia un valor que ya viene de la API o del cache (no del entorno)."""
    return _clean(value)


def env_value(name):
    """Devuelve el valor de una credencial, o None si no esta en ningun lado.

    Precedencia:
      1. LoginDB/Meli_Credentials.env (si tiene un valor no vacio)
      2. Variable de entorno del proceso
    Un valor vacio en el .env no pisa nada: el archivo gana, pero solo si esta completo.
    """
    key = str(name).strip().upper()
    from_file = _FILE_VALUES.get(key)
    if from_file:
        return from_file
    return _clean(os.getenv(key))


def credentials_source(name):
    """De donde sale el valor de una credencial: 'archivo', 'entorno' o None."""
    key = str(name).strip().upper()
    if _FILE_VALUES.get(key):
        return "archivo"
    if _clean(os.getenv(key)):
        return "entorno"
    return None


# 4) API publica del modulo


def register_account(name, client_id_var, client_secret_var, refresh_token_var):
    """Registra una cuenta adicional a partir de los nombres de sus variables de entorno.

    Permite sumar una marca nueva sin tocar el codigo. Los nombres se normalizan en mayusculas.
    """
    key = _clean(name)
    if not key:
        raise ValueError("El nombre de la cuenta no puede venir vacio.")
    ACCOUNTS[key.upper()] = (
        str(client_id_var).strip().upper(),
        str(client_secret_var).strip().upper(),
        str(refresh_token_var).strip().upper(),
    )
    return key.upper()


def available_accounts():
    """Lista de cuentas soportadas."""
    return sorted(ACCOUNTS)


def normalize_account(account):
    """Normaliza y valida el nombre de una cuenta ('hp', 'HP', 'DMaker' -> 'HP')."""
    key = _clean(account)
    if not key:
        if not ACCOUNTS:
            raise ValueError(
                "No hay cuentas de Mercado Libre configuradas "
                "([integrations.mercadolibre].accounts en scrava.toml)."
            )
        raise ValueError(f"Debe indicar una cuenta de Mercado Libre. Disponibles: {', '.join(available_accounts())}.")
    key = key.upper().replace("-", "_").replace(" ", "_")
    if key not in ACCOUNTS:
        raise ValueError(f"Cuenta de Mercado Libre desconocida: {account!r}. Disponibles: {', '.join(available_accounts())}.")
    return key


def account_env_vars(account):
    """Devuelve (variable_client_id, variable_client_secret, variable_refresh_token) de la cuenta."""
    return ACCOUNTS[normalize_account(account)]
