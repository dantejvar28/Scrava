"""Autenticacion OAuth 2.0 de Mercado Libre (solo lectura).

Mercado Libre entrega el access_token por POST a /oauth/token usando
`grant_type=refresh_token`. El refresh_token es de UN SOLO USO: cada renovacion
devuelve uno nuevo y solo el ultimo es valido. Por eso el token renovado se
persiste en Data/meli_tokens.json y ese cache tiene prioridad sobre el .env.

No se hacen llamadas de red al importar el modulo.
"""

# 1) Imports
import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import requests

from scrava_core.integrations.mercadolibre import config as meli_config


# 2) Constantes y configuracion local
logger = logging.getLogger(__name__)

TOKEN_SOURCE_CACHE = "cache"
TOKEN_SOURCE_ENV = "env"

_ERROR_HINTS = {
    "invalid_client": "el client_id o el client_secret no son validos para esta cuenta",
    "invalid_grant": (
        "el refresh_token expiro, ya fue usado o fue revocado. Hay que volver a autorizar "
        "la aplicacion y cargar un refresh_token nuevo"
    ),
    "unauthorized_application": "la aplicacion esta bloqueada por Mercado Libre",
    "invalid_request": "faltan parametros o la solicitud esta mal formada",
    "invalid_scope": "el scope solicitado no es valido",
    "unauthorized_client": "la aplicacion no tiene autorizacion sobre este usuario",
}


class MercadoLibreAuthError(RuntimeError):
    """No se pudo obtener o renovar el access token de Mercado Libre."""


@dataclass(frozen=True)
class Credentials:
    """Credenciales de una cuenta, con el origen del refresh_token."""

    account: str
    client_id: str
    client_secret: str
    refresh_token: str
    refresh_token_source: str


# 3) Helpers privados


def _resolve_path(token_store_path):
    if token_store_path is None:
        return Path(meli_config.TOKEN_STORE_PATH)
    return Path(token_store_path)


def _safe_json(response):
    try:
        return response.json()
    except ValueError:
        return {}


def _describe_token_error(status_code, payload, account):
    code = ""
    message = ""
    if isinstance(payload, dict):
        code = str(payload.get("error") or "")
        message = str(payload.get("error_description") or payload.get("message") or "")
    hint = _ERROR_HINTS.get(code)
    detail = " ".join(part for part in (f"[{code}]" if code else "", message, hint or "") if part)
    text = f"Mercado Libre rechazo la renovacion del token de {account} (HTTP {status_code})"
    return f"{text}: {detail}" if detail else f"{text}."


# 4) API publica del modulo


def read_token_store(token_store_path=None):
    """Lee el cache de tokens. Devuelve {} si el archivo no existe o esta danado."""
    path = _resolve_path(token_store_path)
    if not path.is_file():
        return {}
    try:
        content = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        logger.warning("No se pudo leer el cache de tokens (%s): %s", path, exc)
        return {}
    if not content:
        return {}
    try:
        data = json.loads(content)
    except json.JSONDecodeError as exc:
        logger.warning("El cache de tokens (%s) tiene JSON invalido y se ignora: %s", path, exc)
        return {}
    return data if isinstance(data, dict) else {}


def write_token_store(data, token_store_path=None):
    """Escribe el cache de tokens de forma atomica."""
    path = _resolve_path(token_store_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    tmp_path.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    tmp_path.replace(path)


def resolve_credentials(account, token_store_path=None):
    """Arma las credenciales de la cuenta priorizando el cache sobre el .env.

    Raises:
        MercadoLibreAuthError: si falta client_id, client_secret o no hay ningun refresh_token.
    """
    name = meli_config.normalize_account(account)
    client_id_var, client_secret_var, refresh_token_var = meli_config.account_env_vars(name)

    client_id = meli_config.env_value(client_id_var)
    client_secret = meli_config.env_value(client_secret_var)
    missing = [
        variable
        for variable, value in ((client_id_var, client_id), (client_secret_var, client_secret))
        if not value
    ]
    if missing:
        raise MercadoLibreAuthError(
            f"Faltan credenciales de Mercado Libre para {name}: {', '.join(missing)}. "
            f"Completarlas en {meli_config.CREDENTIALS_PATH} o exportarlas como variables de entorno."
        )

    cached = read_token_store(token_store_path).get(name)
    if isinstance(cached, dict):
        cached_refresh = meli_config.clean_text(cached.get("refresh_token"))
        if cached_refresh:
            return Credentials(name, client_id, client_secret, cached_refresh, TOKEN_SOURCE_CACHE)

    env_refresh = meli_config.env_value(refresh_token_var)
    if not env_refresh:
        raise MercadoLibreAuthError(
            f"No hay refresh_token para {name}. Cargar {refresh_token_var} en "
            f"{meli_config.CREDENTIALS_PATH} (o como variable de entorno) para autorizar la aplicacion."
        )
    return Credentials(name, client_id, client_secret, env_refresh, TOKEN_SOURCE_ENV)


def request_new_token(credentials, timeout=None, session=None):
    """Renueva el access_token usando el refresh_token. No persiste nada.

    Returns:
        dict: respuesta cruda de /oauth/token (access_token, expires_in, refresh_token, ...).
    """
    http = session or requests
    payload = {
        "grant_type": "refresh_token",
        "client_id": credentials.client_id,
        "client_secret": credentials.client_secret,
        "refresh_token": credentials.refresh_token,
    }
    headers = {
        "accept": "application/json",
        "content-type": "application/x-www-form-urlencoded",
        "user-agent": meli_config.USER_AGENT,
    }
    timeout = meli_config.DEFAULT_TIMEOUT_SECONDS if timeout is None else timeout
    try:
        response = http.post(meli_config.OAUTH_TOKEN_URL, data=payload, headers=headers, timeout=timeout)
    except requests.RequestException as exc:
        raise MercadoLibreAuthError(f"No se pudo contactar a Mercado Libre para renovar el token: {exc}") from exc

    body = _safe_json(response)
    if response.status_code != 200:
        raise MercadoLibreAuthError(_describe_token_error(response.status_code, body, credentials.account))
    if not isinstance(body, dict) or not body.get("access_token"):
        raise MercadoLibreAuthError(
            f"Mercado Libre respondio {response.status_code} sin access_token para {credentials.account}."
        )
    return body


def save_token(credentials, token_data, token_store_path=None):
    """Guarda access_token y el refresh_token rotado en el cache.

    Si el refresh_token venia del .env, avisa que hay que actualizarlo a mano porque
    el valor anterior ya quedo invalidado por Mercado Libre.
    """
    account = credentials.account
    expires_in = token_data.get("expires_in")
    try:
        expires_in = float(expires_in)
    except (TypeError, ValueError):
        expires_in = 0.0

    refresh_token = meli_config.clean_text(token_data.get("refresh_token")) or credentials.refresh_token

    store = read_token_store(token_store_path)
    store[account] = {
        "refresh_token": refresh_token,
        "access_token": token_data.get("access_token"),
        "expires_at": time.time() + expires_in,
        "expires_in": expires_in,
        "user_id": token_data.get("user_id"),
        "scope": token_data.get("scope"),
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    write_token_store(store, token_store_path)

    if credentials.refresh_token_source == TOKEN_SOURCE_ENV:
        _, _, refresh_token_var = meli_config.account_env_vars(account)
        logger.warning(
            "Se renovo el token de %s. El refresh_token de %s ya no sirve: el nuevo quedo en %s. "
            "Actualizar %s en %s para no depender del cache.",
            account,
            account,
            _resolve_path(token_store_path),
            refresh_token_var,
            meli_config.CREDENTIALS_PATH,
        )
    else:
        logger.debug("Token de %s renovado y guardado en el cache.", account)
    return store[account]


def read_cached_access_token(account, token_store_path=None):
    """Devuelve (access_token, expires_at) del cache, o (None, 0.0) si no hay."""
    name = meli_config.normalize_account(account)
    cached = read_token_store(token_store_path).get(name)
    if not isinstance(cached, dict):
        return None, 0.0
    token = meli_config.clean_text(cached.get("access_token"))
    try:
        expires_at = float(cached.get("expires_at") or 0.0)
    except (TypeError, ValueError):
        expires_at = 0.0
    return token, expires_at


def invalidate_access_token(account, token_store_path=None):
    """Olvida el access_token cacheado, pero conserva el refresh_token rotado."""
    name = meli_config.normalize_account(account)
    store = read_token_store(token_store_path)
    cached = store.get(name)
    if isinstance(cached, dict) and "access_token" in cached:
        cached.pop("access_token", None)
        cached.pop("expires_at", None)
        store[name] = cached
        write_token_store(store, token_store_path)
