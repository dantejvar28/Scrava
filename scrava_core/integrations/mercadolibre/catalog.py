"""Competencia en catalogo de Mercado Libre: precio para ganar. Solo GET.

- GET /items/{ITEM_ID}/price_to_win?version=v2 -> precio sugerido para ganar la
  pagina de producto, estado de la competencia y datos del ganador.

Solo tiene sentido para publicaciones de catalogo (`catalog_listing = true`).
Una publicacion que no compite responde status `listed` con price_to_win null.

El link publico de la pagina de producto (`/p/{catalog_product_id}`) se construye
a partir del permalink del item y del `catalog_product_id`: la API expone
`permalink` en /products/{id}, pero en las pruebas reales vino vacio para los
productos consultados.

Docs: https://developers.mercadolibre.com.ar/es_ar/competencia-en-catalogo
"""

# 1) Imports
import logging
from urllib.parse import urlparse

from scrava_core.integrations.mercadolibre import config as meli_config
from scrava_core.integrations.mercadolibre import frames
from scrava_core.integrations.mercadolibre.client import MercadoLibreError, get_client


# 2) Constantes y configuracion local
logger = logging.getLogger(__name__)

PRICE_TO_WIN_COLUMNS = (
    "ITEM_ID",
    "PRICE_TO_WIN",
    "CURRENT_PRICE",
    "CURRENCY_ID",
    "CATALOG_STATUS",
    "VISIT_SHARE",
    "CATALOG_PRODUCT_ID",
    "WINNER_ITEM_ID",
    "WINNER_PRICE",
    "REASON",
    "CONSISTENT",
    "COMPETITORS_SHARING_FIRST_PLACE",
)

# Hosts de item que no son el host publico del sitio. El permalink del item
# (articulo.mercadolibre.com.ar, produto.mercadolivre.com.br, ...) se transforma
# al host de la pagina de producto (www.mercadolibre.com.ar/p/MLA...).
ITEM_HOST_PREFIXES = ("articulo.", "produto.", "artigo.", "producto.")

# Fallback cuando no hay permalink de item. Solo sitios con dominio conocido.
SITE_CATALOG_HOSTS = {
    "MLA": "www.mercadolibre.com.ar",
    "MLB": "www.mercadolivre.com.br",
    "MLM": "www.mercadolibre.com.mx",
    "MLC": "www.mercadolibre.cl",
    "MCO": "www.mercadolibre.com.co",
    "MPE": "www.mercadolibre.com.pe",
    "MLU": "www.mercadolibre.com.uy",
    "MEC": "www.mercadolibre.com.ec",
}


# 3) Helpers privados


def _resolve_client(client, account):
    return client if client is not None else get_client(account)


# 4) API publica del modulo


def catalog_product_url(catalog_product_id, item_permalink=None, site_id=None):
    """Devuelve el link publico de la pagina de producto de catalogo.

    Args:
        catalog_product_id: id del producto de catalogo (MLA14075573).
        item_permalink: permalink de la publicacion (item.permalink). Se usa para
            derivar el dominio del sitio sin mantener una tabla por pais.
        site_id: fallback (MLA, MLB, ...) si no hay permalink.

    Returns:
        URL `https://<host>/p/<catalog_product_id>` o None si no se puede armar.
    """
    if catalog_product_id is None:
        return None
    product_text = str(catalog_product_id).strip()
    if not product_text or product_text.lower() in {"none", "nan", "<na>", "nat"}:
        return None

    ids = frames.normalize_id_list(product_text)
    if not ids:
        return None
    product_id = ids[0]

    host = None
    if item_permalink:
        parsed = urlparse(str(item_permalink).strip())
        if parsed.netloc:
            host = parsed.netloc
            lower_host = host.lower()
            for prefix in ITEM_HOST_PREFIXES:
                if lower_host.startswith(prefix):
                    host = "www." + host[len(prefix):]
                    break

    if not host and site_id:
        host = SITE_CATALOG_HOSTS.get(str(site_id).strip().upper())

    if not host:
        return None
    return f"https://{host}/p/{product_id}"


def get_price_to_win(
    item_id,
    site_id=None,
    version="v2",
    client=None,
    account=meli_config.DEFAULT_ACCOUNT,
    columns=None,
    exclude=None,
):
    """Precio para ganar la pagina de producto y estado de competencia.

    Args:
        item_id: id de la publicacion (MLA...).
        site_id: opcional; la API lo infiere del item.
        version: version del recurso. La documentacion usa v2.

    Returns:
        DataFrame de una fila con ITEM_ID, PRICE_TO_WIN, CATALOG_STATUS,
        WINNER_ITEM_ID, WINNER_PRICE, REASON, etc.
    """
    client = _resolve_client(client, account)
    ids = frames.normalize_id_list(item_id)
    if not ids:
        raise ValueError("Hay que indicar un item_id para consultar price_to_win.")
    params = {"version": version}
    if site_id:
        params["siteId"] = site_id
    payload = client.get(f"/items/{ids[0]}/price_to_win", params)
    row = frames.flatten_price_to_win(payload)
    if not row:
        return frames.build_frame([], column_order=PRICE_TO_WIN_COLUMNS)
    if not row.get("ITEM_ID"):
        row["ITEM_ID"] = ids[0]
    return frames.select_columns(
        frames.build_frame([row], column_order=PRICE_TO_WIN_COLUMNS), columns, exclude
    )


def get_catalog_competition(
    item_ids,
    client=None,
    account=meli_config.DEFAULT_ACCOUNT,
    progress=None,
    columns=None,
    exclude=None,
):
    """Consulta price_to_win para varias publicaciones (una llamada por item).

    Los errores por item se registran y se omiten: una publicacion sin catalogo
    no debe cortar el reporte completo. Devuelve una fila por item consultado.

    Args:
        item_ids: lista, Serie o texto separado por comas.
        progress: callback opcional `progress(consultados, total)`.
    """
    client = _resolve_client(client, account)
    ids = frames.normalize_id_list(item_ids)
    if not ids:
        return frames.build_frame([], column_order=PRICE_TO_WIN_COLUMNS)

    rows = []
    total = len(ids)
    for position, item_id in enumerate(ids, start=1):
        try:
            frame = get_price_to_win(item_id, client=client, account=account)
        except MercadoLibreError as exc:
            logger.warning("No se pudo leer price_to_win de %s: %s", item_id, exc)
        else:
            if not frame.empty:
                rows.append(frame.iloc[0].to_dict())
        if progress is not None:
            progress(position, total)

    return frames.select_columns(
        frames.build_frame(rows, column_order=PRICE_TO_WIN_COLUMNS), columns, exclude
    )
