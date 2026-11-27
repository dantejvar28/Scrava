"""Cliente HTTP de solo lectura contra la API de Mercado Libre.

Solo se permite GET. Maneja renovacion del access_token, reintentos con backoff
exponencial y jitter ante 429/5xx, y paginacion por offset y por scroll_id.

No hace llamadas de red al importar el modulo ni al construir el cliente.
"""

# 1) Imports
import logging
import random
import time

import requests

from scrava_core.integrations.mercadolibre import auth as meli_auth
from scrava_core.integrations.mercadolibre import config as meli_config


# 2) Constantes y configuracion local
logger = logging.getLogger(__name__)

_CLIENTS = {}


class MercadoLibreError(RuntimeError):
    """Error general de la integracion con Mercado Libre."""


class MercadoLibreHTTPError(MercadoLibreError):
    """Mercado Libre devolvio un status code de error."""

    def __init__(self, status_code, path, payload=None):
        self.status_code = status_code
        self.path = path
        self.payload = payload if isinstance(payload, dict) else {}
        super().__init__(f"Mercado Libre respondio HTTP {status_code} en GET {path}. {self._describe()}".strip())

    def _describe(self):
        parts = []
        for key in ("error", "code", "message"):
            value = self.payload.get(key)
            if value and str(value) not in {str(part) for part in parts}:
                parts.append(str(value))
        return f"Detalle: {' | '.join(parts)}." if parts else ""


class MercadoLibreRateLimitError(MercadoLibreHTTPError):
    """Se agoto el rate limit (429) y no se pudo reintentar dentro del limite dado."""


# 3) Helpers privados


def _payload_of(response):
    try:
        return response.json()
    except ValueError:
        return {}


def _is_missing(value):
    """True para None, texto vacio y colecciones vacias."""
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, tuple, set, frozenset, dict)):
        return not value
    return False


def _safe_int(value, default=None):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# 4) API publica del modulo


class MercadoLibreClient:
    """Cliente de solo lectura para una cuenta de Mercado Libre.

    Args:
        account: "HP" o "DMAKER" (o el nombre de una cuenta registrada).
        timeout: segundos de espera por request.
        max_retries: reintentos ante 429/5xx y errores de red.
        backoff_factor: base del backoff exponencial en segundos.
        backoff_jitter: fraccion aleatoria que se suma al backoff.
        token_store_path: ruta alterna del cache de tokens (util para tests).
        session: objeto con `.get` compatible con requests (util para tests).
        user_id: si se pasa, evita el GET /users/me para resolver el seller.
        site_id: site del seller (ej. "MLA"). Si no se pasa se resuelve junto con user_id.
    """

    def __init__(
        self,
        account=meli_config.DEFAULT_ACCOUNT,
        timeout=meli_config.DEFAULT_TIMEOUT_SECONDS,
        max_retries=meli_config.DEFAULT_MAX_RETRIES,
        backoff_factor=meli_config.DEFAULT_BACKOFF_FACTOR,
        backoff_jitter=meli_config.DEFAULT_BACKOFF_JITTER,
        token_store_path=None,
        session=None,
        user_id=None,
        site_id=None,
        base_url=meli_config.API_BASE_URL,
    ):
        self.account = meli_config.normalize_account(account)
        self.timeout = timeout
        self.max_retries = max(0, int(max_retries))
        self.backoff_factor = _safe_float(backoff_factor, meli_config.DEFAULT_BACKOFF_FACTOR)
        self.backoff_jitter = _safe_float(backoff_jitter, meli_config.DEFAULT_BACKOFF_JITTER)
        self.token_store_path = token_store_path
        self.base_url = base_url.rstrip("/")
        self.session = session or requests.Session()
        self._user_id = _safe_int(user_id)
        self._site_id = site_id
        self._access_token = None
        self._access_token_expires_at = 0.0

    def __repr__(self):
        return f"<MercadoLibreClient account={self.account!r} site_id={self._site_id!r}>"

    @property
    def credentials(self):
        """Credenciales vigentes de la cuenta, leidas del cache o del entorno."""
        return meli_auth.resolve_credentials(self.account, self.token_store_path)

    def access_token(self, force_refresh=False):
        """Devuelve un access_token valido, renovandolo si hace falta."""
        if not force_refresh and self._token_is_valid():
            return self._access_token

        cached_token, expires_at = meli_auth.read_cached_access_token(self.account, self.token_store_path)
        if not force_refresh and cached_token:
            self._access_token = cached_token
            self._access_token_expires_at = expires_at
            if self._token_is_valid():
                return self._access_token

        credentials = self.credentials
        token_data = meli_auth.request_new_token(credentials, timeout=self.timeout, session=self.session)
        self._access_token = token_data.get("access_token")
        self._access_token_expires_at = time.time() + _safe_float(token_data.get("expires_in"))
        meli_auth.save_token(credentials, token_data, self.token_store_path)
        return self._access_token

    def me(self):
        """Datos de la cuenta conectada (GET /users/me)."""
        return self.get("/users/me")

    @property
    def user_id(self):
        """ID del vendedor de la cuenta."""
        if self._user_id is None:
            self._user_id = _safe_int(self.me().get("id"))
        return self._user_id

    @property
    def site_id(self):
        """Site del vendedor (MLA, MLB, MLM, ...)."""
        if not self._site_id:
            self._site_id = self.me().get("site_id")
        return self._site_id

    def get(self, path, params=None, headers=None):
        """GET contra la API y devuelve el JSON ya parseado.

        Args:
            path: ruta relativa, con o sin barra inicial (ej. "/items/MLA123").
            params: query params; los valores None se descartan.
            headers: headers extra por request. Los usa /seller-promotions, que exige
                "version: v2" (NO X-Client-Id/X-Caller-Id: producen "Invalid caller.id.").
                No pueden pisar Authorization.

        Raises:
            MercadoLibreError, MercadoLibreHTTPError, MercadoLibreRateLimitError,
            meli_auth.MercadoLibreAuthError
        """
        if not isinstance(path, str) or not path.strip():
            raise ValueError("La ruta a consultar no puede venir vacia.")
        normalized = path if path.startswith("/") else f"/{path}"
        clean_params = {key: value for key, value in (params or {}).items() if not _is_missing(value)}
        return self._get(normalized, clean_params, extra_headers=headers)

    def iter_pages_by_offset(self, path, params=None, limit=meli_config.ITEMS_SEARCH_MAX_LIMIT, results_key="results", max_results=None):
        """Itera paginas usando offset/limit. Yield (rows, offset, total)."""
        page_limit = max(1, min(int(limit), meli_config.ITEMS_SEARCH_MAX_LIMIT))
        base_params = dict(params or {})
        base_params.pop("scroll_id", None)
        base_params.pop("search_type", None)
        base_params["limit"] = page_limit

        offset = int(base_params.get("offset") or 0)
        total = None
        fetched = 0
        while True:
            payload = self.get(path, dict(base_params, offset=offset))
            if not isinstance(payload, dict):
                break
            rows = payload.get(results_key) or []
            if total is None:
                total = _safe_int((payload.get("paging") or {}).get("total"))
            yield rows, offset, total
            if not rows:
                return
            fetched += len(rows)
            offset += len(rows)
            if max_results is not None and fetched >= max_results:
                return
            if total is not None and offset >= total:
                return

    def iter_pages_by_scroll(self, path, params=None, limit=meli_config.SCROLL_PAGE_LIMIT, results_key="results", max_results=None):
        """Itera paginas usando search_type=scan + scroll_id (>1000 resultados).

        El scroll_id dura 5 minutos y se agota cuando la API lo devuelve en null.
        Yield (rows, scroll_id, fetched).
        """
        page_limit = max(1, min(int(limit), meli_config.ITEMS_SEARCH_MAX_LIMIT))
        base_params = dict(params or {})
        base_params.pop("offset", None)
        base_params["limit"] = page_limit
        base_params["search_type"] = "scan"

        current_cursor = base_params.pop("scroll_id", None)
        fetched = 0
        while True:
            call_params = dict(base_params)
            if current_cursor:
                call_params["scroll_id"] = current_cursor
            payload = self.get(path, call_params)
            if not isinstance(payload, dict):
                return
            rows = payload.get(results_key) or []
            next_cursor = payload.get("scroll_id")
            if rows:
                fetched += len(rows)
            yield rows, next_cursor, fetched
            if max_results is not None and fetched >= max_results:
                return
            # El scroll se agota cuando la API devuelve el scroll_id en null.
            if not rows or not next_cursor:
                return
            # Si devuelve el mismo cursor que se le acaba de mandar, la API no avanza:
            # se corta para no quedar en un bucle infinito.
            if next_cursor == current_cursor:
                logger.warning("El scroll_id %s se repitio: la API no avanza, se corta el paginado.", next_cursor)
                return
            current_cursor = next_cursor

    def _token_is_valid(self):
        if not self._access_token:
            return False
        margin = meli_config.TOKEN_EXPIRY_SAFETY_MARGIN_SECONDS
        return time.time() < (self._access_token_expires_at - margin)

    def _headers(self, token, extra=None):
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": meli_config.USER_AGENT,
        }
        for key, value in (extra or {}).items():
            if key and key.lower() == "authorization":
                continue
            headers[str(key)] = str(value)
        return headers

    def _get(self, path, params, extra_headers=None):
        if not path.startswith("/"):
            raise ValueError(f"Ruta invalida para Mercado Libre: {path!r}")
        if "://" in path:
            raise ValueError("Solo se permiten rutas relativas de la API de Mercado Libre.")

        attempt = 0
        refreshed_once = False
        while True:
            token = self.access_token()
            url = f"{self.base_url}{path}"
            request_headers = self._headers(token, extra_headers)
            try:
                response = self.session.get(url, headers=request_headers, params=params, timeout=self.timeout)
            except requests.RequestException as exc:
                if attempt >= self.max_retries:
                    raise MercadoLibreError(f"Fallo de red en GET {path} tras {attempt + 1} intentos: {exc}") from exc
                self._wait_before_retry(attempt, None, path)
                attempt += 1
                continue

            status = response.status_code
            if status == 401 and not refreshed_once:
                refreshed_once = True
                logger.info("Access token vencido para %s, se renueva y se reintenta GET %s.", self.account, path)
                self.access_token(force_refresh=True)
                continue

            if status in meli_config.RETRYABLE_STATUS_CODES and attempt < self.max_retries:
                self._wait_before_retry(attempt, response, path)
                attempt += 1
                continue

            if status >= 400:
                payload = _payload_of(response)
                error_class = MercadoLibreRateLimitError if status == 429 else MercadoLibreHTTPError
                raise error_class(status, path, payload)
            return _payload_of(response)

    def _wait_before_retry(self, attempt, response, path):
        delay = None
        if response is not None:
            retry_after = response.headers.get("Retry-After") if response.headers else None
            try:
                delay = float(retry_after)
            except (TypeError, ValueError):
                delay = None
        if delay is None:
            delay = self.backoff_factor * (2**attempt)
            delay += random.uniform(0.0, self.backoff_jitter * delay)
        delay = min(max(delay, 0.0), meli_config.MAX_BACKOFF_SECONDS)
        logger.warning(
            "HTTP %s en GET %s. Reintento %d/%d en %.1fs.",
            getattr(response, "status_code", "red"),
            path,
            attempt + 1,
            self.max_retries,
            delay,
        )
        time.sleep(delay)


def get_client(account=meli_config.DEFAULT_ACCOUNT, **kwargs):
    """Devuelve el cliente cacheado de una cuenta, reutilizando el token en memoria.

    Si se pasan kwargs (timeout, session, user_id...) devuelve una instancia nueva
    y sin cachear.
    """
    name = meli_config.normalize_account(account)
    if kwargs:
        return MercadoLibreClient(name, **kwargs)
    if name not in _CLIENTS:
        _CLIENTS[name] = MercadoLibreClient(name)
    return _CLIENTS[name]
