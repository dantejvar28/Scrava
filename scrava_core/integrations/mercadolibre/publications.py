"""Lectura de publicaciones (items / MLA...) de Mercado Libre. Solo GET.

Todas las funciones devuelven DataFrame. El endpoint de busqueda
`/users/{id}/items/search` devuelve solo IDs, asi que aca se resuelve el detalle
completo de cada publicacion con el multiget de /items.

Docs: https://developers.mercadolibre.com.ar/es_ar/guia-para-producto
"""

# 1) Imports
import logging

from scrava_core.integrations.mercadolibre import config as meli_config
from scrava_core.integrations.mercadolibre import frames
from scrava_core.integrations.mercadolibre.client import MercadoLibreHTTPError, get_client


# 2) Constantes y configuracion local
logger = logging.getLogger(__name__)

ITEM_SEARCH_PATH = "/users/{user_id}/items/search"

ITEM_STATUS_VALUES = ("pending", "not_yet_active", "programmed", "active", "paused", "closed")
ITEM_ORDERS = (
    "stop_time_asc",
    "stop_time_desc",
    "start_time_asc",
    "start_time_desc",
    "available_quantity_asc",
    "available_quantity_desc",
    "price_asc",
    "price_desc",
    "last_updated_desc",
    "last_updated_asc",
    "inventory_id_asc",
)

PAGINATION_AUTO = "auto"
PAGINATION_OFFSET = "offset"
PAGINATION_SCROLL = "scroll"

DESCRIPTION_COLUMNS = (
    "ITEM_ID",
    "DESCRIPTION_TEXT",
    "DESCRIPTION_PLAIN_TEXT",
    "DESCRIPTION_LAST_UPDATED",
    "DESCRIPTION_DATE_CREATED",
    "DESCRIPTION_ERROR",
)

STATUS_SUMMARY_COLUMNS = ("STATUS", "STATUS_NAME", "PUBLICATION_COUNT", "PUBLICATION_TOTAL")


# 3) Helpers privados


def _resolve_client(client, account):
    """Usa el cliente que le pasan, o el de la cuenta cacheado."""
    return client if client is not None else get_client(account)


def _as_csv(value):
    """Acepta str, lista o tupla y devuelve 'a,b,c'."""
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        return text or None
    if isinstance(value, (list, tuple, set, frozenset)):
        parts = [str(item).strip() for item in value if str(item).strip()]
        return ",".join(parts) if parts else None
    return str(value)


def _normalize_ids(item_ids):
    """Normaliza a lista de IDs un string, lista o Serie de pandas, sin duplicados."""
    return frames.normalize_id_list(item_ids)


def _chunks(sequence, size):
    for start in range(0, len(sequence), size):
        yield sequence[start : start + size]


def _validate_choice(value, allowed, field_name):
    if value is None:
        return None
    text = str(value).strip().lower()
    if text not in allowed:
        raise ValueError(f"{field_name} invalido: {value!r}. Valores aceptados: {', '.join(allowed)}.")
    return text


def _build_search_params(status=None, tags=None, labels=None, listing_type=None, orders=None, sku=None, seller_sku=None, extra_params=None):
    """Arma los query params de /users/{id}/items/search.

    Solo incluye los parametros documentados por Mercado Libre. `extra_params` es
    la salida para filtros nuevos que todavia no esten verificados.
    """
    params = {}
    if status is not None:
        if isinstance(status, (list, tuple, set, frozenset)):
            invalid = [value for value in status if str(value).strip().lower() not in ITEM_STATUS_VALUES]
            if invalid:
                raise ValueError(f"status invalido: {invalid}. Valores: {', '.join(ITEM_STATUS_VALUES)}.")
            params["status"] = _as_csv(status)
        else:
            params["status"] = _validate_choice(status, ITEM_STATUS_VALUES, "status")
    if tags:
        params["tags"] = _as_csv(tags)
    if labels:
        params["labels"] = _as_csv(labels)
    if listing_type:
        params["listing_type_id"] = _as_csv(listing_type)
    if orders:
        params["orders"] = _validate_choice(orders, ITEM_ORDERS, "orders")
    if sku:
        params["sku"] = _as_csv(sku)
    if seller_sku:
        params["seller_sku"] = _as_csv(seller_sku)
    params.update(extra_params or {})
    return params


def _probe_total(client, path, params):
    """Lee paging.total con una pagina minima, para decidir como paginar."""
    payload = client.get(path, dict(params, limit=1, offset=0))
    if not isinstance(payload, dict):
        return None
    try:
        return int((payload.get("paging") or {}).get("total"))
    except (TypeError, ValueError):
        return None


def _collect_item_ids(client, path, params, pagination, max_results, limit, progress=None):
    """Devuelve (item_ids, total) recorriendo la paginacion elegida."""
    if pagination == PAGINATION_SCROLL:
        pages = client.iter_pages_by_scroll(path, params, limit=meli_config.SCROLL_PAGE_LIMIT, max_results=max_results)
    elif pagination == PAGINATION_OFFSET:
        pages = client.iter_pages_by_offset(path, params, limit=limit)
    else:
        total = _probe_total(client, path, params)
        if total is not None and total > meli_config.ITEMS_SEARCH_DEEP_PAGING_LIMIT:
            logger.info(
                "El vendedor tiene %s publicaciones: se usa scroll_id porque el paginado por offset "
                "solo es confiable hasta %s.",
                total,
                meli_config.ITEMS_SEARCH_DEEP_PAGING_LIMIT,
            )
            pages = client.iter_pages_by_scroll(path, params, limit=meli_config.SCROLL_PAGE_LIMIT, max_results=max_results)
        else:
            pages = client.iter_pages_by_offset(path, params, limit=limit)

    item_ids = []
    total = None
    for rows, _cursor, page_total in pages:
        if page_total is not None:
            total = page_total
        item_ids.extend(str(row) for row in rows or [])
        if progress is not None:
            progress(len(item_ids), total)
        if max_results is not None and len(item_ids) >= max_results:
            break

    if max_results is not None:
        item_ids = item_ids[:max_results]
    return item_ids, total


def _bulk_get_items(client, item_ids):
    """Lee varios items con el multiget. Max 20 IDs por llamada.

    Usa /items/bulk (endpoint nuevo) y cae a /items?ids= (legacy, en deprecacion)
    si el server todavia no expone el nuevo.
    """
    try:
        payload = client.get("/items/bulk", {"ids": ",".join(item_ids)})
    except MercadoLibreHTTPError as exc:
        if exc.status_code not in (400, 404):
            raise
        logger.info("El endpoint /items/bulk no respondio (%s); se usa /items?ids=.", exc.status_code)
        payload = client.get("/items", {"ids": ",".join(item_ids)})
    return payload if isinstance(payload, list) else []


def _fetch_items(client, item_ids, progress=None):
    """Devuelve la lista de items crudos, en trozos de 20, tolerando errores por item."""
    items = []
    for chunk in _chunks(item_ids, meli_config.BULK_ITEMS_MAX_IDS):
        for entry in _bulk_get_items(client, chunk):
            item = frames.normalize_bulk_entry(entry)
            if item:
                items.append(item)
        if progress is not None:
            progress(len(items), None)
    return items


def _filter_attribute_ids(frame, attribute_ids):
    wanted = {str(value).strip().upper() for value in _normalize_ids(attribute_ids) if str(value).strip()}
    if not wanted or frame.empty or "ATTRIBUTE_ID" not in frame.columns:
        return frame
    return frame[frame["ATTRIBUTE_ID"].astype(str).str.upper().isin(wanted)]


# 4) API publica del modulo


def get_account_info(client=None, account=meli_config.DEFAULT_ACCOUNT, columns=None, exclude=None):
    """Datos de la cuenta conectada (GET /users/me).

    Returns:
        DataFrame de una fila con USER_ID, NICKNAME, SITE_ID, USER_TYPE, estados, etc.
    """
    client = _resolve_client(client, account)
    frame = frames.build_frame([frames.flatten_account(client.me())])
    return frames.select_columns(frame, columns, exclude)


def search_publication_ids(
    client=None,
    account=meli_config.DEFAULT_ACCOUNT,
    user_id=None,
    status=None,
    tags=None,
    labels=None,
    listing_type=None,
    orders=None,
    sku=None,
    seller_sku=None,
    extra_params=None,
    pagination=PAGINATION_AUTO,
    limit=meli_config.ITEMS_SEARCH_MAX_LIMIT,
    max_results=None,
    progress=None,
):
    """Lista los IDs de las publicaciones del vendedor, sin traer el detalle.

    Util para inventario rapido o para alimentar otros procesos.

    Args:
        status: uno o varios de active, paused, closed, pending, programmed, not_yet_active.
        pagination: "auto" (offset hasta 1000, scroll despues), "offset" o "scroll".
        max_results: corta la extraccion en esa cantidad.
        progress: callback opcional `progress(fetched, total)`.

    Returns:
        DataFrame con ITEM_ID y PUBLICATION_TOTAL.
    """
    client = _resolve_client(client, account)
    seller = user_id if user_id is not None else client.user_id
    path = ITEM_SEARCH_PATH.format(user_id=seller)
    params = _build_search_params(
        status=status,
        tags=tags,
        labels=labels,
        listing_type=listing_type,
        orders=orders,
        sku=sku,
        seller_sku=seller_sku,
        extra_params=extra_params,
    )
    item_ids, total = _collect_item_ids(client, path, params, pagination, max_results, limit, progress)

    rows = [{"ITEM_ID": item_id, "PUBLICATION_TOTAL": total} for item_id in item_ids]
    return frames.build_frame(rows, column_order=("ITEM_ID", "PUBLICATION_TOTAL"))


def get_publication(
    item_id,
    client=None,
    account=meli_config.DEFAULT_ACCOUNT,
    include_attributes=True,
    parse_dates=True,
    columns=None,
    exclude=None,
):
    """Detalle de una publicacion (GET /items/{ITEM_ID}).

    Args:
        include_attributes: agrega `include_attributes=all`, que trae `attributes[]`
            del item y de cada variacion.

    Returns:
        DataFrame de una fila (mismas columnas que get_publications).
    """
    client = _resolve_client(client, account)
    item_id = _normalize_ids(item_id)
    if not item_id:
        raise ValueError("Hay que indicar al menos un item_id.")
    params = {"include_attributes": "all"} if include_attributes else None
    item = client.get(f"/items/{item_id[0]}", params)
    frame = frames.build_frame([frames.flatten_item(item, parse_dates=parse_dates)])
    return frames.select_columns(frame, columns, exclude)


def get_publications(
    item_ids,
    client=None,
    account=meli_config.DEFAULT_ACCOUNT,
    parse_dates=True,
    columns=None,
    exclude=None,
    progress=None,
):
    """Detalle de varias publicaciones (multiget de /items, de a 20 por llamada).

    Acepta un ID, "MLA1,MLA2", una lista o una Serie de pandas.

    Returns:
        DataFrame con una fila por publicacion y todas las columnas aplanadas.
    """
    client = _resolve_client(client, account)
    ids = _normalize_ids(item_ids)
    if not ids:
        return frames.build_frame([])
    items = _fetch_items(client, ids, progress)
    rows = [frames.flatten_item(item, parse_dates=parse_dates) for item in items]
    frame = frames.build_frame(rows)
    return frames.select_columns(frame, columns, exclude)


def search_publications(
    client=None,
    account=meli_config.DEFAULT_ACCOUNT,
    user_id=None,
    status=None,
    tags=None,
    labels=None,
    listing_type=None,
    orders=None,
    sku=None,
    seller_sku=None,
    extra_params=None,
    pagination=PAGINATION_AUTO,
    limit=meli_config.ITEMS_SEARCH_MAX_LIMIT,
    max_results=None,
    include_attributes=True,
    parse_dates=True,
    columns=None,
    exclude=None,
    progress=None,
):
    """Busca publicaciones del vendedor y devuelve el detalle en un solo DataFrame.

    Es la funcion de entrada para la mayoria de los casos: pagina con
    /users/{id}/items/search, trae el detalle de cada item y lo aplana.

    Args:
        status: uno o varios de active, paused, closed, pending, programmed, not_yet_active.
        columns: que columnas queres en el DataFrame final. None trae todas.
        pagination: "auto" (offset hasta 1000 publicaciones, scroll_id despues),
            "offset" o "scroll".
        max_results: corta la extraccion en esa cantidad.
        progress: callback opcional `progress(fetched, total)`.

    Returns:
        DataFrame con una fila por publicacion.
    """
    client = _resolve_client(client, account)
    seller = user_id if user_id is not None else client.user_id
    path = ITEM_SEARCH_PATH.format(user_id=seller)
    params = _build_search_params(
        status=status,
        tags=tags,
        labels=labels,
        listing_type=listing_type,
        orders=orders,
        sku=sku,
        seller_sku=seller_sku,
        extra_params=extra_params,
    )
    item_ids, total = _collect_item_ids(client, path, params, pagination, max_results, limit, progress)
    if not item_ids:
        logger.warning("La busqueda de publicaciones no devolvio resultados (filtros: %s).", params)
        return frames.build_frame([])

    if total is not None and len(item_ids) < total:
        logger.info(
            "Se-trajeron %s de %s publicaciones declaradas por el paginado: revisa max_results o la pagina.",
            len(item_ids),
            total,
        )

    items = _fetch_items(client, item_ids, progress)
    if include_attributes:
        items, _completed = _attach_attributes(client, items)
    rows = [frames.flatten_item(item, parse_dates=parse_dates) for item in items]
    frame = frames.build_frame(rows)
    return frames.select_columns(frame, columns, exclude)


def get_publication_attributes(
    item_ids,
    client=None,
    account=meli_config.DEFAULT_ACCOUNT,
    include_item_attributes=True,
    include_variation_attributes=True,
    include_combinations=True,
    attribute_ids=None,
    parse_dates=True,
    columns=None,
    exclude=None,
    progress=None,
):
    """Atributos de las publicaciones en formato largo (una fila por atributo).

    Args:
        attribute_ids: filtra por id de atributo ("BRAND", "GTIN", ...). Lista o texto.
        include_item_attributes: atributos del item (`attributes[]`).
        include_variation_attributes: atributos propios de cada variacion.
        include_combinations: combinaciones que definen la variacion (color, talle, ...).

    Returns:
        DataFrame largo con ITEM_ID, VARIATION_ID, ATTRIBUTE_SCOPE, ATTRIBUTE_ID,
        ATTRIBUTE_NAME, VALUE_ID, VALUE_NAME, VALUE_STRUCT, VALUE_TYPE.
    """
    client = _resolve_client(client, account)
    ids = _normalize_ids(item_ids)
    if not ids:
        return frames.build_frame([])

    rows = []
    for item in _fetch_items(client, ids, progress):
        item_id = item.get("id")
        if include_item_attributes:
            rows.extend(frames.flatten_item_attributes(item.get("attributes"), item_id, scope="item"))
        if include_variation_attributes or include_combinations:
            for variation in item.get("variations") or []:
                variation_id = variation.get("id") if isinstance(variation, dict) else None
                if include_variation_attributes:
                    rows.extend(
                        frames.flatten_item_attributes(
                            variation.get("attributes"), item_id, scope="variation", variation_id=variation_id
                        )
                    )
                if include_combinations:
                    rows.extend(
                        frames.flatten_attribute_combinations(
                            variation.get("attribute_combinations"), item_id, variation_id
                        )
                    )

    frame = frames.build_frame(rows)
    frame = _filter_attribute_ids(frame, attribute_ids)
    return frames.select_columns(frame, columns, exclude)


def get_publication_variations(
    item_ids,
    client=None,
    account=meli_config.DEFAULT_ACCOUNT,
    parse_dates=True,
    columns=None,
    exclude=None,
    progress=None,
):
    """Variaciones de las publicaciones: una fila por variacion.

    Returns:
        DataFrame con ITEM_ID, VARIATION_ID, precio, stock, combinaciones y
        VARIATION_COMBINATIONS en texto ("Negro x M").
    """
    client = _resolve_client(client, account)
    ids = _normalize_ids(item_ids)
    if not ids:
        return frames.build_frame([])

    rows = []
    for item in _fetch_items(client, ids, progress):
        item_id = item.get("id")
        for variation in item.get("variations") or []:
            row = frames.flatten_variation(variation, item_id=item_id)
            if row:
                rows.append(row)

    frame = frames.build_frame(rows)
    return frames.select_columns(frame, columns, exclude)


def get_publication_descriptions(
    item_ids,
    client=None,
    account=meli_config.DEFAULT_ACCOUNT,
    parse_dates=True,
    columns=None,
    exclude=None,
):
    """Descripciones de las publicaciones (GET /items/{id}/description).

    Las publicaciones sin descripcion cargada devuelven 404: en ese caso la fila
    queda con DESCRIPTION_TEXT vacio y el motivo en DESCRIPTION_ERROR.

    Returns:
        DataFrame con ITEM_ID, DESCRIPTION_TEXT, DESCRIPTION_PLAIN_TEXT, fechas.
    """
    client = _resolve_client(client, account)
    ids = _normalize_ids(item_ids)
    if not ids:
        return frames.build_frame([], column_order=DESCRIPTION_COLUMNS)

    rows = []
    for item_id in ids:
        row = {
            "ITEM_ID": item_id,
            "DESCRIPTION_TEXT": None,
            "DESCRIPTION_PLAIN_TEXT": None,
            "DESCRIPTION_LAST_UPDATED": None,
            "DESCRIPTION_DATE_CREATED": None,
            "DESCRIPTION_ERROR": None,
        }
        try:
            payload = client.get(f"/items/{item_id}/description")
        except MercadoLibreHTTPError as exc:
            row["DESCRIPTION_ERROR"] = str(exc)
            logger.info("Sin descripcion para %s (%s).", item_id, exc.status_code)
        else:
            if isinstance(payload, dict):
                row["DESCRIPTION_TEXT"] = payload.get("text")
                row["DESCRIPTION_PLAIN_TEXT"] = payload.get("plain_text")
                row["DESCRIPTION_LAST_UPDATED"] = _to_datetime(payload.get("last_updated"), parse_dates)
                row["DESCRIPTION_DATE_CREATED"] = _to_datetime(payload.get("date_created"), parse_dates)
        rows.append(row)

    frame = frames.build_frame(rows, column_order=DESCRIPTION_COLUMNS)
    return frames.select_columns(frame, columns, exclude)


def get_publication_status_summary(client=None, account=meli_config.DEFAULT_ACCOUNT, user_id=None, columns=None, exclude=None):
    """Cantidad de publicaciones por estado, segun los filtros de la API.

    Returns:
        DataFrame con STATUS, STATUS_NAME, PUBLICATION_COUNT y PUBLICATION_TOTAL.
    """
    client = _resolve_client(client, account)
    seller = user_id if user_id is not None else client.user_id
    path = ITEM_SEARCH_PATH.format(user_id=seller)

    payload = client.get(path, {"include_filters": "true", "limit": 1})
    total = None
    counts = []
    for group in payload.get("available_filters") or []:
        if not isinstance(group, dict) or group.get("id") != "status":
            continue
        for value in group.get("values") or []:
            if not isinstance(value, dict):
                continue
            count = value.get("results")
            if count is None:
                count = value.get("count")
            counts.append({"STATUS": value.get("id"), "STATUS_NAME": value.get("name"), "PUBLICATION_COUNT": count})
    if isinstance(payload.get("paging"), dict):
        try:
            total = int(payload["paging"].get("total"))
        except (TypeError, ValueError):
            total = None

    for row in counts:
        row["PUBLICATION_TOTAL"] = total
    frame = frames.build_frame(counts, column_order=STATUS_SUMMARY_COLUMNS)
    return frames.select_columns(frame, columns, exclude)


def get_catalog_product_ids_from_publications(
    item_ids,
    client=None,
    account=meli_config.DEFAULT_ACCOUNT,
    columns=None,
    exclude=None,
    progress=None,
):
    """Saca los catalog_product_id de las publicaciones publicadas en catalogo.

    Returns:
        DataFrame con ITEM_ID, catalog_product_id y catalog_listing.
    """
    frame = get_publications(
        item_ids,
        client=client,
        account=account,
        parse_dates=False,
        columns=["ITEM_ID", "catalog_product_id", "catalog_listing"],
        progress=progress,
    )
    return frames.select_columns(frame, columns, exclude)


def _attach_attributes(client, items):
    """Completa los items que volvieron sin `attributes` con una llamada por item.

    El multiget de /items no siempre incluye la lista de atributos: cuando falta, se
    pide el detalle de esa publicacion. Devuelve (items, cuantos_se_completaron).
    """
    completed = 0
    for index, item in enumerate(items):
        if not isinstance(item, dict) or item.get("attributes") is not None:
            continue
        item_id = item.get("id")
        if not item_id:
            continue
        logger.debug("El item %s vino sin attributes; se pide el detalle.", item_id)
        try:
            detail = client.get(f"/items/{item_id}", {"include_attributes": "all"})
        except MercadoLibreHTTPError as exc:
            logger.debug("No se pudo completar los atributos de %s: %s", item_id, exc)
            continue
        if isinstance(detail, dict):
            items[index] = detail
            completed += 1
    if completed:
        logger.info(
            "Se pidieron los atributos de %s publicaciones de forma individual: el multiget no los trae.",
            completed,
        )
    return items, completed


def _to_datetime(value, parse_dates=True):
    if not parse_dates or value in (None, ""):
        return value
    return frames.to_datetime_scalar(value)
