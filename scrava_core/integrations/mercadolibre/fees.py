"""Costos por vender, camps co-fondeadas (aportes) y cotizacion de envio. Solo GET.

Este modulo cubre los endpoints de costo de Mercado Libre:

- GET /sites/{SITE}/listing_prices -> desglose de cargos por tipo de publicacion.
  Trae `sale_fee_details` con meli_percentage_fee, fixed_fee y financing_add_on_fee.
- GET /seller-promotions/users/{USER_ID}?app_version=v2 -> lista las campanas del
  vendedor. Solo header "version: v2" (no X-Client-Id/X-Caller-Id, que producen
  "Invalid caller.id.") y el permiso de promociones de la aplicacion: sin el scope
  urn:ml:mktp:offers:/read-only en el access_token responde HTTP 403. La raiz
  /seller-promotions (sin el user_id en la path) responde HTTP 404.
- GET /seller-promotions/promotions/{ID}/items?app_version=v2 -> items dentro de una
  campana co-fondeada, con meli_percentage (el aporte de Mercado Libre) y price.
  Sin `status` devuelve tambien `candidate` (item elegible que no participa); con
  `status=started` solo los que participan.
- GET /users/{USER_ID}/shipping_options/free -> cotizacion de Mercado Envios.
- GET /items/{ITEM_ID}/shipping_options?zip_code=... -> cotizacion por item
  (necesaria para ME1, donde shipping_options/free responde invalid item's mode).

OJO con los limites de la API publica:
- El cargo REAL por envio gratis no existe por publicacion. Solo esta en
  /shipments/{id}/costs (senders[].cost), que es a nivel de envio ya cobrado.
  estimate_shipping_cost() devuelve una cotizacion estimada, no ese cargo.
- listing_prices calcula el costo segun precio y categoria, asi que hay que
  llamarlo por publicacion con el precio real de esa publicacion.

Docs: https://developers.mercadolibre.com.ar/es_ar/costos-por-vender
      https://developers.mercadolibre.com.ar/es_ar/campanas-co-fondeadas
      https://developers.mercadolibre.com.ar/api-docs/mercado-envios-costos-y-cotizaciones
"""

# 1) Imports
import logging

import pandas as pd

from scrava_core.integrations.mercadolibre import config as meli_config
from scrava_core.integrations.mercadolibre import frames
from scrava_core.integrations.mercadolibre.client import MercadoLibreError, MercadoLibreHTTPError, get_client


# 2) Constantes y configuracion local
logger = logging.getLogger(__name__)

# Tipos de campana que pueden dejar un precio de promocion vigente (apporte de
# Mercado Libre o del vendedor). Un item puede aparecer aqui aunque Mercado
# Libre no aporte (SELLER_CAMPAIGN, DEAL, DOD, ...): el precio rebajado y la
# vigencia siguen siendo utiles, y el aporte de Meli queda en null donde no
# existe.
COFUNDED_PROMOTION_TYPES = (
    "MARKETPLACE_CAMPAIGN",
    "SMART",
    "SMART_LIGHTNING",
    "PRICE_MATCHING",
    "PRICE_MATCHING_MELI_ALL",
    "PRE_NEGOTIATED",
    "VOLUME",
    "SELLER_CAMPAIGN",
    "PRICE_DISCOUNT",
    "DEAL",
    "DOD",
    "LIGHTNING",
    "UNHEALTHY_STOCK",
)

# Tope de paginas del listado de items de una campana. La API pagina con
# `paging.searchAfter` (cursor, max 50 por pagina). Sin `item_id`, si no se
# pagina con el cursor, solo se ven los primeros 50 items y el resto queda
# sin rebate en el reporte.
MAX_PROMOTION_ITEMS_PAGES = 40

LISTING_PRICE_COLUMNS = (
    "LISTING_TYPE_ID",
    "LISTING_TYPE_NAME",
    "CARGO_VENDER_ML_PORCENTAJE",
    "CARGO_VENDER_FIJO",
    "CARGO_FINANCIACION",
)

PROMOTION_COLUMNS = (
    "ITEM_ID",
    "PROMOTION_TYPE",
    "PROMOTION_STATUS",
    "REBATE_ML_PORCENTAJE",
    "REBATE_VENDEDOR_PORCENTAJE",
    "DESCUENTO_TOTAL_PORCENTAJE",
    "PRECIO_CON_REBAJA",
    "BOOSTED_OFFER",
    "DISCOUNT_MELI_BOOSTED_PERCENTAGE",
    "DISCOUNT_MELI_BOOST_AMOUNT",
    "TOTAL_PRICE_FOR_BOOSTED_OFFER",
)

SHIPPING_QUOTE_COLUMNS = (
    "ENVIO_LIST_COST",
    "ENVIO_COST",
    "ENVIO_LOGISTIC_TYPE",
    "ENVIO_CURRENCY_ID",
)

ITEM_SHIPPING_COLUMNS = (
    "ENVIO_ITEM_ID",
    "ENVIO_OPTION_ID",
    "ENVIO_OPTION_HASH",
    "ENVIO_METHOD_ID",
    "ENVIO_METHOD_NAME",
    "ENVIO_COST",
    "ENVIO_LIST_COST",
    "ENVIO_BASE_COST",
    "ENVIO_CURRENCY_ID",
    "ENVIO_SHIPPING_METHOD_TYPE",
    "ENVIO_SHIPPING_OPTION_TYPE",
    "ENVIO_DISPLAY",
    "ENVIO_ESTIMATED_DATE",
)


# 3) Helpers privados


def _resolve_client(client, account):
    return client if client is not None else get_client(account)


def _resolve_item(client, publication):
    """Acepta un dict de item o un id de publicacion y devuelve el dict del item."""
    if isinstance(publication, dict):
        return publication
    if not publication:
        return None
    return client.get(f"/items/{publication}")



def _promotion_headers():
    """Headers de /seller-promotions clasico (NO marketplace): solo version v2.

    OJO: no mandar X-Client-Id ni X-Caller-Id aca. En la API clasica de
    seller-promotions esos headers provocan "Invalid caller.id." (HTTP 403) aunque
    la app tenga el permiso. La version va como query app_version=v2 y el permiso
    se valida contra el scope del access_token (urn:ml:mktp:offers:/read-only).
    """
    return {"version": "v2"}


def _shipping_params(item, dimensions=None, quantity=None, free_shipping=None, item_price=None):
    """Arma los query params de shipping_options/free.

    La documentacion pide mas contexto que solo dimensions: sin item_price,
    logistic_type o listing_type_id el endpoint puede devolver list_cost=0.
    """
    params = {}
    if item is not None:
        item_id = item.get("id") if isinstance(item, dict) else item
        if item_id:
            params["item_id"] = item_id
    if dimensions:
        if isinstance(dimensions, dict):
            params.update(dimensions)
        else:
            params["dimensions"] = dimensions
    if quantity:
        params["quantity"] = quantity
    if item_price is None and isinstance(item, dict):
        item_price = item.get("price")
    if item_price is not None:
        params["item_price"] = item_price
    if isinstance(item, dict):
        if item.get("listing_type_id"):
            params["listing_type_id"] = item["listing_type_id"]
        shipping = item.get("shipping") if isinstance(item.get("shipping"), dict) else {}
        logistic_type = shipping.get("logistic_type") or item.get("logistic_type")
        if logistic_type and logistic_type != "not_specified":
            params["logistic_type"] = logistic_type
        mode = shipping.get("mode")
        if mode and mode != "not_specified":
            params["mode"] = mode
        if free_shipping is None and shipping.get("free_shipping") is not None:
            free_shipping = shipping["free_shipping"]
    if free_shipping is not None:
        params["free_shipping"] = "true" if free_shipping else "false"
    return params


# 4) API publica del modulo


def get_listing_prices(
    price,
    site_id=None,
    listing_type_id=None,
    category_id=None,
    currency_id="ARS",
    logistic_type=None,
    quantity=None,
    tags=None,
    client=None,
    account=meli_config.DEFAULT_ACCOUNT,
    columns=None,
    exclude=None,
):
    """Costos por tipo de publicacion para un precio dado.

    `listing_prices` es el unico endpoint publico que desglosa los cargos. Devuelve
    el tipo de publicacion (con nombre legible, p.ej. "Clasica") y el desglose:
    cargo por vender en %, cargo fijo, cargo por financiacion y total.

    Args:
        price: precio de la publicacion. Cambia el resultado: hay que pasar el precio real.
        listing_type_id: si se pasa, la API devuelve solo ese tipo.
        category_id: la categoria puede cambiar el porcentaje (ver ejemplo en la doc).
        tags: tag de campana, p.ej. "ahora-3" (solo MLA).

    Returns:
        DataFrame con LISTING_TYPE_ID, LISTING_TYPE_NAME, CARGO_VENDER_ML_PORCENTAJE,
        CARGO_VENDER_FIJO, CARGO_FINANCIACION, CARGO_VENDER_TOTAL y otros.
    """
    client = _resolve_client(client, account)
    site = site_id or client.site_id
    if not site:
        raise ValueError("No se pudo resolver el site_id de la cuenta.")
    if price is None:
        raise ValueError("El precio es obligatorio para consultar los costos por publicar.")

    params = {"price": price, "currency_id": currency_id}
    if listing_type_id:
        params["listing_type_id"] = listing_type_id
    if category_id:
        params["category_id"] = category_id
    if logistic_type:
        params["logistic_type"] = logistic_type
    if quantity:
        params["quantity"] = quantity
    if tags:
        params["tags"] = tags

    payload = client.get(f"/sites/{site}/listing_prices", params)
    entries = payload if isinstance(payload, list) else [payload]
    rows = [frames.flatten_listing_price(entry) for entry in entries]
    rows = [row for row in rows if row]
    return frames.select_columns(frames.build_frame(rows), columns, exclude)


def get_publication_costs(
    publication,
    site_id=None,
    client=None,
    account=meli_config.DEFAULT_ACCOUNT,
    quantity=None,
    columns=None,
    exclude=None,
):
    """Atajo de get_listing_prices para una publicacion: usa su precio y categoria.

    Args:
        publication: dict de un item (de /items/{ID}) o un id de publicacion.
            Si es un id, se resuelve con una llamada extra.
    """
    client = _resolve_client(client, account)
    item = _resolve_item(client, publication)
    if not item:
        raise ValueError("No se pudo resolver la publicacion para consultar sus costos.")
    return get_listing_prices(
        price=item.get("price"),
        site_id=site_id,
        listing_type_id=item.get("listing_type_id"),
        category_id=item.get("category_id"),
        quantity=quantity,
        client=client,
        columns=columns,
        exclude=exclude,
    )


def get_seller_promotions(
    user_id=None,
    types=None,
    status=None,
    limit=meli_config.ITEMS_SEARCH_MAX_LIMIT,
    client=None,
    account=meli_config.DEFAULT_ACCOUNT,
    columns=None,
    exclude=None,
    progress=None,
):
    """Lista las ofertas de campana del vendedor.

    Una oferta es (item, campana). Sirve para saber que items estan co-fondeados y
    despues pedir el detalle de cada campana con get_promotion_items.

    Este endpoint usa la API clasica /seller-promotions: solo header "version: v2"
    y query app_version=v2. No mandar X-Client-Id ni X-Caller-Id (provocan
    "Invalid caller.id." 403). El permiso se valida contra el scope del
    access_token: la renovacion del token tras habilitar el permiso en el panel
    agrega urn:ml:mktp:offers:/read-only.

    Args:
        types: filtra por tipo de campana (MARKETPLACE_CAMPAIGN, SMART, ...).
        status: filtra por estado de la oferta.

    Returns:
        DataFrame con ITEM_ID, PROMOTION_ID, PROMOTION_TYPE, PROMOTION_STATUS.
    """
    client = _resolve_client(client, account)
    seller_id = user_id if user_id is not None else client.user_id
    # El usuario va en la PATH, no en query: la documentacion de MLA pide
    # GET /seller-promotions/users/$USER_ID?app_version=v2. La raiz
    # /seller-promotions responde HTTP 404 (resource not found).
    path = f"/seller-promotions/users/{seller_id}"
    params = {"app_version": "v2"}

    try:
        payload = client.get(path, params, headers=_promotion_headers())
    except MercadoLibreHTTPError as exc:
        if exc.status_code in (403, 404):
            logger.error("%s: %s -> %s", exc.status_code, path, _promotions_hint(exc.status_code, client))
        else:
            logger.warning("No se pudieron leer las campanas del vendedor %s: %s", seller_id, exc)
        return frames.build_frame([], column_order=PROMOTION_COLUMNS)
    except MercadoLibreError as exc:
        logger.warning("No se pudieron leer las campanas del vendedor %s: %s", seller_id, exc)
        return frames.build_frame([], column_order=PROMOTION_COLUMNS)

    entries = payload if isinstance(payload, list) else payload.get("results") or payload.get("offers") or []
    rows = [frames.flatten_promotion_offer(entry) for entry in entries]
    rows = [row for row in rows if row]

    # Los filtros se aplican aca y no como query params: la documentacion no lista
    # `type` ni `status` para este recurso, y un parametro no documentado puede
    # tirar HTTP 400 y hacer que perdamos todas las campanas.
    if types:
        wanted = {str(value).upper() for value in ([types] if isinstance(types, str) else types)}
        rows = [row for row in rows if str(row.get("PROMOTION_TYPE") or "").upper() in wanted]
    if status:
        rows = [row for row in rows if str(row.get("PROMOTION_STATUS") or "") == str(status)]

    # El recurso no documenta paginacion y devuelve todo en `results`; `limit` se
    # aplica aca, avisando, para no perder campanas sin ruido.
    if limit and len(rows) > limit:
        logger.warning(
            "El vendedor %s tiene %s campanas y se pedio limit=%s: se ignoran %s. "
            "Si faltan rebates, subi `limit`.",
            seller_id, len(rows), limit, len(rows) - limit,
        )
        rows = rows[:limit]

    return frames.select_columns(frames.build_frame(rows), columns, exclude)


def _promotions_hint(status_code, client):
    """Que le dice al usuario cuando seller-promotions no responde."""
    if status_code == 403:
        return (
            f"No se pudo leer seller-promotions de {client.account} "
            "(HTTP 403). Causas habituales: (1) el access_token en uso es anterior "
            "al permiso habilitado en el panel: hay que renovar el token para que "
            "incorpore el scope urn:ml:mktp:offers:/read-only; (2) se mando "
            "X-Caller-Id/X-Client-Id en este recurso, que producen \"Invalid caller.id\"; "
            "(3) el permiso de promociones sigue apagado en el panel de desarrolladores. "
            "Sin las campanas, % Rebate ML y Precio c/Rebaja compartida ML quedan en null."
        )
    if status_code == 404:
        return (
            "Recurso no encontrado. Revisar que la ruta sea /seller-promotions/users/$USER_ID "
            "y que el user_id exista en MLA."
        )
    return "Error inesperado leyendo las campanas del vendedor."


def get_promotion_items(
    promotion_id,
    promotion_type=None,
    status="started",
    user_id=None,
    client=None,
    account=meli_config.DEFAULT_ACCOUNT,
    columns=None,
    exclude=None,
    progress=None,
):
    """Items dentro de una campana, con el reparto del descuento entre Meli y el vendedor.

    Es la fuente del "% Rebate ML" (aporte de Mercado Libre, `meli_percentage`) y del
    "Precio con Rebaja compartida" (`price`, precio ya descontado en campana).

    Args:
        promotion_id: id de la campana, p.ej. "P-MLA1806015".
        promotion_type: MARKETPLACE_CAMPAIGN, SMART, PRICE_MATCHING, ...
            Se envia como query param solo si se pasa (la documentacion lo lista).
        status: estado de la oferta. Default "started" (solo items participando).
            Con None se traen todos los estados, incluido "candidate" (items que
            podrian participar pero todavia no lo hacen).

    Returns:
        DataFrame con ITEM_ID, PROMOTION_STATUS, REBATE_ML_PORCENTAJE,
        REBATE_VENDEDOR_PORCENTAJE, DESCUENTO_TOTAL_PORCENTAJE y PRECIO_CON_REBAJA.
    """
    client = _resolve_client(client, account)
    seller_id = user_id if user_id is not None else client.user_id
    params = {"app_version": "v2"}
    if status:
        params["status"] = status
    if promotion_type:
        params["promotion_type"] = promotion_type
    # API clasica /seller-promotions, igual que get_seller_promotions: NO el
    # prefijo /marketplace (da "Invalid caller.id."). Mismo criterio de headers.
    path = f"/seller-promotions/promotions/{promotion_id}/items"

    # El listado se pagina con el cursor `paging.searchAfter` (formula de
    # paginacion `search_after`), no con `offset` (que la API ignora). Sin
    # recorrer el cursor solo se ven los primeros 50 items de la campana y los
    # demas quedarian sin rebate en el reporte.
    entries = []
    search_after = None
    for _page in range(MAX_PROMOTION_ITEMS_PAGES):
        page_params = dict(params)
        if search_after:
            page_params["search_after"] = search_after
        payload = client.get(path, page_params, headers=_promotion_headers())
        page_entries = payload if isinstance(payload, list) else payload.get("results") or []
        entries.extend(page_entries)
        if isinstance(payload, dict):
            search_after = payload.get("paging", {}).get("searchAfter")
        if not search_after:
            break

    rows = [frames.flatten_promotion_item(entry, seller_id) for entry in entries]
    rows = [row for row in rows if row]
    for row in rows:
        row["PROMOTION_ID"] = promotion_id
        row["PROMOTION_TYPE"] = promotion_type
    return frames.select_columns(frames.build_frame(rows), columns, exclude)


def get_rebates_by_publication(
    user_id=None,
    client=None,
    account=meli_config.DEFAULT_ACCOUNT,
    columns=None,
    exclude=None,
    progress=None,
    include_types=COFUNDED_PROMOTION_TYPES,
    include_candidates=False,
):
    """Rebate (aporte) de Mercado Libre por publicacion, resolviendo todas las campanas.

    Recorre las ofertas del vendedor y, para cada campana co-fondeada que todavia
    aporta, trae el reparto meli/vendedor. Es N+1 llamadas: primero 1 listado y
    despues 1 por campana distinta, no por item.

    Args:
        include_candidates: si es True, tambien devuelve items con estado
            "candidate" (elegibles para la campana pero que no estan participando).
            El consumidor debe filtrar por PROMOTION_STATUS para calcular rebates.

    Returns:
        DataFrame con ITEM_ID, REBATE_ML_PORCENTAJE, REBATE_VENDEDOR_PORCENTAJE,
        DESCUENTO_TOTAL_PORCENTAJE, PRECIO_CON_REBAJA, PROMOTION_ID y PROMOTION_TYPE.
        Si un item esta en varias campanas, aparece una fila por campana.
    """
    client = _resolve_client(client, account)
    offers = get_seller_promotions(user_id=user_id, client=client, account=account)
    if offers.empty:
        logger.info("El vendedor no tiene ofertas de campana: no hay rebates para reportar.")
        return frames.build_frame([], column_order=PROMOTION_COLUMNS)

    wanted = {str(value).upper() for value in include_types} if include_types else None
    by_promotion = {}
    for _index, row in offers.iterrows():
        promotion_id = row.get("PROMOTION_ID")
        promotion_type = row.get("PROMOTION_TYPE")
        if not promotion_id:
            continue
        if wanted and str(promotion_type).upper() not in wanted:
            continue
        by_promotion.setdefault((promotion_id, promotion_type), 0)
        by_promotion[(promotion_id, promotion_type)] += 1

    frames_out = []
    total = len(by_promotion)
    for index, ((promotion_id, promotion_type), _count) in enumerate(by_promotion.items(), start=1):
        try:
            items = get_promotion_items(
                promotion_id,
                promotion_type=promotion_type,
                status=None if include_candidates else "started",
                user_id=user_id,
                client=client,
                account=account,
            )
        except MercadoLibreError as exc:
            logger.warning("No se pudieron leer los items de la campana %s (%s): %s", promotion_id, promotion_type, exc)
            continue
        if not items.empty:
            frames_out.append(items)
        if progress is not None:
            progress(index, total)

    if not frames_out:
        return frames.build_frame([], column_order=PROMOTION_COLUMNS)

    # pandas 2.1+ marco como deprecado que `concat` decida los dtypes ignorando
    # columnas vacias o totalmente nulas. Se excluyen esas columnas antes de
    # concatenar y se restauran despues, para que el resultado no dependa del
    # downcasting automatico (previsto para eliminarse).
    result_columns = list(dict.fromkeys(column for frame in frames_out for column in frame.columns))
    result = pd.concat(
        [frame.dropna(axis=1, how="all") for frame in frames_out],
        ignore_index=True,
    ).reindex(columns=result_columns)
    # El endpoint de items no devuelve el nombre de la campana; se hereda del
    # listado /seller-promotions/users (offers) para que el consumidor pueda
    # identificar la campana por nombre, no solo por PROMOTION_ID.
    name_by_promotion = {
        row.get("PROMOTION_ID"): row.get("PROMOTION_NAME")
        for _i, row in offers.iterrows()
        if row.get("PROMOTION_ID")
    }
    if name_by_promotion and "PROMOTION_NAME" in result.columns:
        result["PROMOTION_NAME"] = result["PROMOTION_ID"].map(name_by_promotion).fillna(result["PROMOTION_NAME"])

    # Los items de DEAL / DOD / LIGHTNING no informan start_date ni finish_date
    # por item (solo precio y estado), asi que la vigencia se hereda de la
    # campana. Sin esto el JSON de promociones quedaba con la vigencia vacia y
    # no se podia saber a que fechas corresponde cada campana.
    if "PROMOTION_ID" in result.columns:
        for column, offer_column in (
            ("PROMOTION_START_DATE", "PROMOTION_START_DATE"),
            ("PROMOTION_END_DATE", "PROMOTION_END_DATE"),
        ):
            if column not in result.columns:
                continue
            campaign_dates = {
                row.get("PROMOTION_ID"): row.get(offer_column)
                for _i, row in offers.iterrows()
                if row.get("PROMOTION_ID")
            }
            inherited = result["PROMOTION_ID"].map(campaign_dates)
            result[column] = result[column].where(result[column].notna(), inherited)

    # Algunas campanas (p.ej. MARKETPLACE_CAMPAIGN) informan el reparto a nivel
    # de campana en `benefits` y no siempre en cada item. Se usa ese valor como
    # fallback para que el aporte de Meli no quede nulo.
    benefit_ml = {
        row.get("PROMOTION_ID"): row.get("PROMOTION_BENEFIT_ML")
        for _i, row in offers.iterrows()
        if row.get("PROMOTION_ID")
    }
    benefit_seller = {
        row.get("PROMOTION_ID"): row.get("PROMOTION_BENEFIT_VENDEDOR")
        for _i, row in offers.iterrows()
        if row.get("PROMOTION_ID")
    }
    if "PROMOTION_ID" in result.columns:
        # Se fuerza el dtype numerico con `to_numeric` antes del `fillna` en vez
        # de dejar que pandas haga downcasting silencioso de object (deprecado
        # desde pandas 2.1). Si el valor no fuese numerico queda NaN.
        missing_before = result["REBATE_ML_PORCENTAJE"].isna().sum()
        result["REBATE_ML_PORCENTAJE"] = pd.to_numeric(
            result["REBATE_ML_PORCENTAJE"], errors="coerce"
        ).fillna(pd.to_numeric(result["PROMOTION_ID"].map(benefit_ml), errors="coerce"))
        result["REBATE_VENDEDOR_PORCENTAJE"] = pd.to_numeric(
            result["REBATE_VENDEDOR_PORCENTAJE"], errors="coerce"
        ).fillna(pd.to_numeric(result["PROMOTION_ID"].map(benefit_seller), errors="coerce"))
        missing_after = result["REBATE_ML_PORCENTAJE"].isna().sum()
        if missing_after < missing_before:
            logger.info(
                "Aporte Meli completado desde benefits de campana en %s items.",
                missing_before - missing_after,
            )

    result = result.drop_duplicates(subset=["ITEM_ID", "PROMOTION_ID"], keep="first")
    return frames.select_columns(result, columns, exclude)


def estimate_shipping_cost(
    item=None,
    dimensions=None,
    quantity=None,
    free_shipping=None,
    item_price=None,
    user_id=None,
    client=None,
    account=meli_config.DEFAULT_ACCOUNT,
    columns=None,
    exclude=None,
):
    """Cotiza el costo de Mercado Envios de una publicacion.

    ADVERTENCIA: esto es una cotizacion estimada segun dimensiones y contexto, no el
    cargo que ML le debitio al vendedor. El cargo real por envio gratis solo existe en
    /shipments/{id}/costs (senders[].cost), que requiere ordenes ya realizadas.

    La documentacion pide enviar item_id o, en su defecto, dimensions + item_price +
    listing_type_id + logistic_type. Con solo dimensions puede devolver list_cost=0.

    Returns:
        DataFrame de una fila con ENVIO_LIST_COST, ENVIO_COST, ENVIO_LOGISTIC_TYPE y
        ENVIO_CURRENCY_ID.
    """
    client = _resolve_client(client, account)
    seller_id = user_id if user_id is not None else client.user_id
    params = _shipping_params(
        item,
        dimensions=dimensions,
        quantity=quantity,
        free_shipping=free_shipping,
        item_price=item_price,
    )
    if "item_id" not in params and len(params) < 2:
        raise ValueError(
            "Para cotizar el envio hay que pasar item (o item_id), o bien dimensions "
            "junto con item_price y logistic_type."
        )

    payload = client.get(f"/users/{seller_id}/shipping_options/free", params)
    row = frames.flatten_shipping_quote(payload)
    frame = frames.build_frame([row] if row else [])
    return frames.select_columns(frame, columns, exclude)


def get_item_shipping_options(
    item_id,
    zip_code,
    client=None,
    account=meli_config.DEFAULT_ACCOUNT,
    columns=None,
    exclude=None,
):
    """Opciones de envio de un item para un codigo postal (sirve para ME1).

    `/users/{id}/shipping_options/free` no acepta items en modo ME1 (responde
    `invalid item's mode`). Para ME1 hay que cotizar por item y destino con
    `GET /items/{ITEM_ID}/shipping_options?zip_code=...`.

    El costo depende del destino: para un reporte por publicacion se usa un CP
    de referencia (por ejemplo, el del vendedor). No es el cargo real debitado
    al vendedor, que solo existe en /shipments/{id}/costs.

    Returns:
        DataFrame con una fila por opcion: ENVIO_COST, ENVIO_LIST_COST,
        ENVIO_METHOD_NAME, ENVIO_CURRENCY_ID, etc.
    """
    client = _resolve_client(client, account)
    ids = frames.normalize_id_list(item_id)
    if not ids:
        raise ValueError("Hay que indicar un item_id para cotizar el envio.")
    zip_text = str(zip_code or "").strip()
    if not zip_text:
        raise ValueError("Hay que indicar zip_code para cotizar el envio del item.")

    payload = client.get(f"/items/{ids[0]}/shipping_options", {"zip_code": zip_text})
    options = payload.get("options") if isinstance(payload, dict) else []
    rows = [frames.flatten_shipping_option(option, item_id=ids[0]) for option in options or []]
    rows = [row for row in rows if row]
    return frames.select_columns(
        frames.build_frame(rows, column_order=ITEM_SHIPPING_COLUMNS), columns, exclude
    )
