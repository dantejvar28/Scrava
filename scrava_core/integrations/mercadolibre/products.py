"""Lectura de productos de catalogo y de definiciones de categoria. Solo GET.

Mercado Libre no tiene multiget para /products: para N productos hay que hacer N
llamadas. El endpoint /products/search exige site_id y ademas q o product_identifier.

Docs: https://developers.mercadolibre.com.ar/es_ar/que-es-catalogo
      https://developers.mercadolibre.com.ar/es_ar/atributos
"""

# 1) Imports
import logging

from scrava_core.integrations.mercadolibre import config as meli_config
from scrava_core.integrations.mercadolibre import frames
from scrava_core.integrations.mercadolibre import publications
from scrava_core.integrations.mercadolibre.client import MercadoLibreError, get_client


# 2) Constantes y configuracion local
logger = logging.getLogger(__name__)

PRODUCT_STATUS_VALUES = ("active", "inactive")
PRODUCT_SEARCH_LIMIT_DEFAULT = meli_config.PRODUCTS_SEARCH_DEFAULT_LIMIT

SITE_COLUMNS = ("SITE_ID", "SITE_NAME", "DEFAULT_CURRENCY_ID")
CATEGORY_COLUMNS = ("CATEGORY_ID", "CATEGORY_NAME")


# 3) Helpers privados


def _resolve_client(client, account):
    """Usa el cliente que le pasan, o el de la cuenta cacheado."""
    return client if client is not None else get_client(account)


def _product_frame(products, parse_dates):
    rows = [frames.flatten_product(product, parse_dates=parse_dates) for product in products]
    return frames.build_frame([row for row in rows if row])


# 4) API publica del modulo


def get_sites(client=None, account=meli_config.DEFAULT_ACCOUNT, columns=None, exclude=None):
    """Sites disponibles de Mercado Libre (GET /sites).

    El endpoint es publico (no necesita token), pero el cliente resuelve las credenciales
    igual: hace falta una cuenta configurada. Sirve para resolver el SITE_ID del vendedor.
    """
    client = _resolve_client(client, account)
    payload = client.get("/sites")
    rows = []
    for site in payload if isinstance(payload, list) else []:
        if isinstance(site, dict):
            rows.append(
                {
                    "SITE_ID": site.get("id"),
                    "SITE_NAME": site.get("name"),
                    "DEFAULT_CURRENCY_ID": site.get("default_currency_id"),
                }
            )
    frame = frames.build_frame(rows, column_order=SITE_COLUMNS)
    return frames.select_columns(frame, columns, exclude)


def get_categories(site_id=None, client=None, account=meli_config.DEFAULT_ACCOUNT, columns=None, exclude=None):
    """Categorias de un site (GET /sites/{SITE_ID}/categories).

    Args:
        site_id: si no se pasa, se usa el del vendedor conectado.
    """
    client = _resolve_client(client, account)
    site = site_id or client.site_id
    payload = client.get(f"/sites/{site}/categories")
    rows = []
    for category in payload if isinstance(payload, list) else []:
        if isinstance(category, dict):
            rows.append({"CATEGORY_ID": category.get("id"), "CATEGORY_NAME": category.get("name")})
    frame = frames.build_frame(rows, column_order=CATEGORY_COLUMNS)
    return frames.select_columns(frame, columns, exclude)


def get_catalog_product(
    product_id,
    client=None,
    account=meli_config.DEFAULT_ACCOUNT,
    parse_dates=True,
    columns=None,
    exclude=None,
):
    """Detalle de un producto de catalogo (GET /products/{PRODUCT_ID}).

    Requiere token. El producto trae attributes, pictures, buy_box_winner, pickers
    y main_features, que quedan aplanados en columnas.

    Returns:
        DataFrame de una fila.
    """
    client = _resolve_client(client, account)
    ids = frames.normalize_id_list(product_id)
    if not ids:
        raise ValueError("Hay que indicar al menos un product_id.")
    product = client.get(f"/products/{ids[0]}")
    frame = _product_frame([product], parse_dates)
    return frames.select_columns(frame, columns, exclude)


def get_catalog_products(
    product_ids,
    client=None,
    account=meli_config.DEFAULT_ACCOUNT,
    parse_dates=True,
    columns=None,
    exclude=None,
    progress=None,
    raise_on_error=False,
):
    """Detalle de varios productos de catalogo.

    No hay multiget para /products, asi que se resuelve de a uno (N llamadas).
    Los IDs que fallan se avisan y se omiten, salvo que raise_on_error=True.

    Returns:
        DataFrame con una fila por producto.
    """
    client = _resolve_client(client, account)
    ids = frames.normalize_id_list(product_ids)
    if not ids:
        return frames.build_frame([])

    products = []
    for index, product_id in enumerate(ids, start=1):
        try:
            product = client.get(f"/products/{product_id}")
        except MercadoLibreError as exc:
            if raise_on_error:
                raise
            logger.warning("No se pudo leer el producto %s: %s", product_id, exc)
            continue
        if isinstance(product, dict):
            products.append(product)
        if progress is not None:
            progress(index, len(ids))

    frame = _product_frame(products, parse_dates)
    return frames.select_columns(frame, columns, exclude)


def search_catalog_products(
    q=None,
    product_identifier=None,
    site_id=None,
    client=None,
    account=meli_config.DEFAULT_ACCOUNT,
    domain_id=None,
    status=None,
    limit=PRODUCT_SEARCH_LIMIT_DEFAULT,
    max_results=None,
    parse_dates=True,
    columns=None,
    exclude=None,
):
    """Busca productos de catalogo (GET /products/search).

    Mercado Libre exige site_id y ademas q o product_identifier: sin ninguno de los
    dos la API responde error.

    Args:
        q: texto libre. Tambien sirve para buscar por Part Number.
        product_identifier: GTIN / codigo universal de producto.
        domain_id: dominio de catalogo, ej. "MLA-CELLPHONES".
        status: "active", "inactive" o ambos (default de la API).
        max_results: corta la extraccion. El paginado es por offset.

    Returns:
        DataFrame con una fila por producto encontrado.
    """
    client = _resolve_client(client, account)
    site = site_id or client.site_id
    if not q and not product_identifier:
        raise ValueError("Hay que pasar q (texto libre) o product_identifier (GTIN) a search_catalog_products.")

    if status is not None:
        status = str(status).strip().lower()
        if status not in PRODUCT_STATUS_VALUES:
            raise ValueError(f"status invalido: {status!r}. Valores: {', '.join(PRODUCT_STATUS_VALUES)}.")

    page_limit = max(1, int(limit))
    base_params = {"site_id": site, "limit": page_limit}
    if q:
        base_params["q"] = q
    if product_identifier:
        base_params["product_identifier"] = product_identifier
    if domain_id:
        base_params["domain_id"] = domain_id
    if status:
        base_params["status"] = status

    offset = 0
    total = None
    products = []
    while True:
        payload = client.get("/products/search", dict(base_params, offset=offset))
        if not isinstance(payload, dict):
            break
        if total is None:
            try:
                total = int((payload.get("paging") or {}).get("total"))
            except (TypeError, ValueError):
                total = None
        rows = [row for row in payload.get("results") or [] if isinstance(row, dict)]
        products.extend(rows)
        if not rows:
            break
        offset += len(rows)
        if max_results is not None and len(products) >= max_results:
            break
        if total is not None and offset >= total:
            break

    if max_results is not None:
        products = products[:max_results]
    frame = _product_frame(products, parse_dates)
    return frames.select_columns(frame, columns, exclude)


def get_catalog_products_from_publications(
    item_ids,
    client=None,
    account=meli_config.DEFAULT_ACCOUNT,
    parse_dates=True,
    columns=None,
    exclude=None,
    progress=None,
    raise_on_error=False,
):
    """Puente publicaciones -> productos: toma los catalog_product_id de los items y trae esos productos.

    Returns:
        DataFrame con una fila por producto de catalogo referenciado.
    """
    client = _resolve_client(client, account)
    items = publications.get_publications(
        item_ids, client=client, account=account, parse_dates=False, progress=progress
    )
    if items.empty or "catalog_product_id" not in items.columns:
        logger.info("Ninguna de las publicaciones tiene catalog_product_id: no hay productos de catalogo.")
        return frames.build_frame([])

    product_ids = [
        str(value).strip() for value in items["catalog_product_id"].dropna().tolist() if str(value).strip()
    ]
    unique_ids = list(dict.fromkeys(product_ids))
    logger.info("Publicaciones publicadas en catalogo: %s de %s.", len(unique_ids), len(items))
    return get_catalog_products(
        unique_ids,
        client=client,
        account=account,
        parse_dates=parse_dates,
        columns=columns,
        exclude=exclude,
        raise_on_error=raise_on_error,
    )


def get_catalog_product_attributes(
    product_ids,
    client=None,
    account=meli_config.DEFAULT_ACCOUNT,
    attribute_ids=None,
    columns=None,
    exclude=None,
    progress=None,
):
    """Atributos de los productos de catalogo en formato largo (una fila por atributo).

    Args:
        attribute_ids: filtra por id de atributo ("BRAND", "GTIN", ...). Lista o texto.

    Returns:
        DataFrame con PRODUCT_ID, ATTRIBUTE_ID, ATTRIBUTE_NAME, VALUE_ID, VALUE_NAME, VALUE_TYPE.
    """
    client = _resolve_client(client, account)
    ids = frames.normalize_id_list(product_ids)
    if not ids:
        return frames.build_frame([])

    rows = []
    for index, product_id in enumerate(ids, start=1):
        try:
            product = client.get(f"/products/{product_id}")
        except MercadoLibreError as exc:
            logger.warning("No se pudo leer el producto %s: %s", product_id, exc)
            continue
        if isinstance(product, dict):
            rows.extend(frames.flatten_product_attributes(product.get("attributes"), product_id))
        if progress is not None:
            progress(index, len(ids))

    frame = frames.build_frame(rows)
    wanted = {value.upper() for value in frames.normalize_id_list(attribute_ids)}
    if wanted and "ATTRIBUTE_ID" in frame.columns:
        frame = frame[frame["ATTRIBUTE_ID"].astype(str).str.upper().isin(wanted)]
    return frames.select_columns(frame, columns, exclude)


def get_category_attributes(
    category_id,
    client=None,
    account=meli_config.DEFAULT_ACCOUNT,
    include_values=False,
    columns=None,
    exclude=None,
):
    """Atributos disponibles de una categoria (GET /categories/{CATEGORY_ID}/attributes).

    El endpoint no pagina y devuelve el array completo, con los valores permitidos.

    Args:
        include_values: agrega VALUES_TEXT con los valores permitidos del atributo.

    Returns:
        DataFrame con una fila por atributo: IS_REQUIRED, IS_NEW_REQUIRED,
        IS_CONDITIONAL_REQUIRED, VALUE_TYPE, VALUE_COUNT, VALUES_TEXT, etc.
    """
    client = _resolve_client(client, account)
    payload = client.get(f"/categories/{category_id}/attributes")
    rows = []
    for attribute in payload if isinstance(payload, list) else []:
        row = frames.flatten_category_attribute(attribute)
        if not row:
            continue
        if not include_values:
            row.pop("VALUES_TEXT", None)
        rows.append(row)
    frame = frames.build_frame(rows)
    return frames.select_columns(frame, columns, exclude)


def get_attribute_values(
    category_id,
    attribute_ids=None,
    client=None,
    account=meli_config.DEFAULT_ACCOUNT,
    columns=None,
    exclude=None,
):
    """Valores permitidos de los atributos de una categoria, en formato largo.

    Args:
        attribute_ids: filtra por id de atributo ("BRAND", "GTIN", ...). Lista o texto.

    Returns:
        DataFrame con ATTRIBUTE_ID, VALUE_ID, VALUE_NAME, VALUE_METADATA_VALUE, VALUE_METADATA_RGB.
    """
    client = _resolve_client(client, account)
    payload = client.get(f"/categories/{category_id}/attributes")
    rows = []
    for attribute in payload if isinstance(payload, list) else []:
        if not isinstance(attribute, dict):
            continue
        for value in attribute.get("values") or []:
            row = frames.flatten_attribute_value(attribute, value)
            if row:
                rows.append(row)

    frame = frames.build_frame(rows)
    wanted = {value.upper() for value in frames.normalize_id_list(attribute_ids)}
    if wanted and "ATTRIBUTE_ID" in frame.columns:
        frame = frame[frame["ATTRIBUTE_ID"].astype(str).str.upper().isin(wanted)]
    return frames.select_columns(frame, columns, exclude)
