"""Product Ads (Mercado Ads) de Mercado Libre. Solo GET.

Flujo vigente (los endpoints legacy de ads fueron descontinuados en 2026):

1. GET /advertising/advertisers?product_id=PADS  -> advertiser_id de la cuenta.
2. GET /advertising/{SITE}/advertisers/{ADV}/product_ads/ad_groups/search
   ?filters[item_ids]=MLA1,MLA2                   -> ad_group_id de cada item.
3. GET /advertising/{SITE}/product_ads/ad_groups/{AD_GROUP_ID}/ads
   ?date_from=...&date_to=...&metrics=...          -> metricas por item.

`metrics.advertising_items_quantity` es la cantidad de ventas atribuidas a
publicidad (lo que el reporte llama "Ventas por PADs").

Docs: https://developers.mercadolibre.com.ar/es_ar/product-ads-para-catalogo-y-user-products-lectura
"""

# 1) Imports
import datetime
import logging

import pandas as pd

from scrava_core.integrations.mercadolibre import config as meli_config
from scrava_core.integrations.mercadolibre import frames
from scrava_core.integrations.mercadolibre.client import MercadoLibreError, MercadoLibreHTTPError, get_client


# 2) Constantes y configuracion local
logger = logging.getLogger(__name__)

ADVERTISERS_PATH = "/advertising/advertisers"
AD_GROUP_SEARCH_PATH = (
    "/advertising/{site_id}/advertisers/{advertiser_id}/product_ads/ad_groups/search"
)
AD_GROUP_ADS_PATH = "/advertising/{site_id}/product_ads/ad_groups/{ad_group_id}/ads"

ADVERTISERS_HEADERS = {"Api-Version": "1"}
ADS_HEADERS = {"api-version": "2"}

ADS_PAGE_SIZE = 50
ADS_MAX_OFFSET = 10000
ADS_ITEM_BATCH = 50

ADS_METRICS = (
    "clicks,prints,cost,units_quantity,direct_units_quantity,"
    "indirect_units_quantity,advertising_items_quantity,organic_units_quantity"
)

ADVERTISER_COLUMNS = (
    "ADVERTISER_ID",
    "ADVERTISER_SITE_ID",
    "ADVERTISER_NAME",
    "ADVERTISER_ACCOUNT_NAME",
)

ADS_ITEM_COLUMNS = (
    "ITEM_ID",
    "ADS_AD_GROUP_ID",
    "ADS_CAMPAIGN_ID",
    "ADS_STATUS",
    "ADS_CATALOG_LISTING",
    "ADS_UNITS",
    "ADS_DIRECT_UNITS",
    "ADS_INDIRECT_UNITS",
    "ADS_SALES_ITEMS",
    "ADS_ORGANIC_UNITS",
    "ADS_COST",
    "ADS_CLICKS",
    "ADS_PRINTS",
)


# 3) Helpers privados


def _resolve_client(client, account):
    return client if client is not None else get_client(account)


def _as_date_text(value):
    """Normaliza date/datetime/texto a YYYY-MM-DD, que es lo que pide Mercado Ads."""
    if value is None:
        return None
    if isinstance(value, datetime.datetime):
        return value.date().isoformat()
    if isinstance(value, datetime.date):
        return value.isoformat()
    text = str(value).strip()
    if not text:
        return None
    if "T" in text:
        text = text.split("T", 1)[0]
    return text[:10]


def _chunks(sequence, size):
    for start in range(0, len(sequence), size):
        yield sequence[start : start + size]


def _search_ad_groups(client, site_id, advertiser_id, item_ids, progress=None):
    """Devuelve los Ad Groups que contienen alguno de los items pedidos."""
    path = AD_GROUP_SEARCH_PATH.format(site_id=site_id, advertiser_id=advertiser_id)
    rows = []
    seen = set()
    total_chunks = max(1, (len(item_ids) + ADS_ITEM_BATCH - 1) // ADS_ITEM_BATCH)
    for chunk_number, chunk in enumerate(_chunks(item_ids, ADS_ITEM_BATCH), start=1):
        offset = 0
        while True:
            try:
                payload = client.get(
                    path,
                    {
                        "filters[item_ids]": ",".join(chunk),
                        "limit": ADS_PAGE_SIZE,
                        "offset": offset,
                    },
                    headers=ADS_HEADERS,
                )
            except MercadoLibreError as exc:
                logger.warning(
                    "No se pudieron leer los Ad Groups de %s items: %s",
                    len(chunk),
                    exc,
                )
                break
            if not isinstance(payload, dict):
                break
            results = payload.get("results") or []
            for entry in results:
                row = frames.flatten_ad_group(entry)
                if not row:
                    continue
                group_id = row.get("ADS_AD_GROUP_ID")
                if group_id in seen:
                    continue
                seen.add(group_id)
                rows.append(row)
            if progress is not None:
                progress(chunk_number, total_chunks)
            if not results:
                break
            offset += len(results)
            try:
                total = int((payload.get("paging") or {}).get("total"))
            except (TypeError, ValueError):
                total = None
            if total is not None and offset >= total:
                break
            if offset >= ADS_MAX_OFFSET:
                logger.warning("Se alcanzo el tope de Ad Groups (%s): puede faltar informacion.", ADS_MAX_OFFSET)
                break
    return frames.build_frame(rows)


def _get_ad_group_ads(client, site_id, ad_group_id, date_from, date_to):
    """Metricas por item de un Ad Group en el periodo."""
    path = AD_GROUP_ADS_PATH.format(site_id=site_id, ad_group_id=ad_group_id)
    rows = []
    offset = 0
    while True:
        try:
            payload = client.get(
                path,
                {
                    "date_from": date_from,
                    "date_to": date_to,
                    "metrics": ADS_METRICS,
                    "limit": ADS_PAGE_SIZE,
                    "offset": offset,
                },
                headers=ADS_HEADERS,
            )
        except MercadoLibreError as exc:
            logger.warning("No se pudieron leer las metricas del Ad Group %s: %s", ad_group_id, exc)
            break
        if isinstance(payload, list):
            results = payload
            total = len(results)
        elif isinstance(payload, dict):
            results = payload.get("results") or []
            try:
                total = int((payload.get("paging") or {}).get("total"))
            except (TypeError, ValueError):
                total = None
        else:
            break
        for entry in results:
            row = frames.flatten_ad_item(entry)
            if row:
                rows.append(row)
        if not results:
            break
        offset += len(results)
        if total is not None and offset >= total:
            break
        if offset >= ADS_MAX_OFFSET:
            logger.warning("Se alcanzo el tope de anuncios del Ad Group %s.", ad_group_id)
            break
    return frames.build_frame(rows, column_order=ADS_ITEM_COLUMNS)


# 4) API publica del modulo


def get_advertisers(
    product_id="PADS",
    site_id=None,
    client=None,
    account=meli_config.DEFAULT_ACCOUNT,
    columns=None,
    exclude=None,
):
    """Anunciantes (advertiser_id) habilitados para la cuenta.

    Si la cuenta no tiene Mercado Ads habilitado, Mercado Libre responde 404 y
    se devuelve un DataFrame vacio: no es un error del reporte. Otros errores
    de la API se propagan para no confundirlos con "sin anuncios".
    """
    client = _resolve_client(client, account)
    try:
        payload = client.get(
            ADVERTISERS_PATH,
            {"product_id": product_id},
            headers=ADVERTISERS_HEADERS,
        )
    except MercadoLibreHTTPError as exc:
        if exc.status_code in (403, 404):
            logger.info("La cuenta %s no tiene %s habilitado (%s).", client.account, product_id, exc.status_code)
            return frames.build_frame([], column_order=ADVERTISER_COLUMNS)
        raise

    entries = payload.get("advertisers") if isinstance(payload, dict) else payload
    rows = [frames.flatten_advertiser(entry) for entry in entries or []]
    rows = [row for row in rows if row]
    frame = frames.build_frame(rows, column_order=ADVERTISER_COLUMNS)
    if site_id and not frame.empty:
        frame = frame[frame["ADVERTISER_SITE_ID"] == site_id]
    return frames.select_columns(frame, columns, exclude)


def get_product_ads_metrics(
    item_ids,
    date_from,
    date_to,
    site_id=None,
    product_id="PADS",
    client=None,
    account=meli_config.DEFAULT_ACCOUNT,
    progress=None,
    columns=None,
    exclude=None,
):
    """Ventas y metricas de Product Ads por publicacion en el periodo.

    Args:
        item_ids: publicaciones a consultar.
        date_from/date_to: fechas (date, datetime o YYYY-MM-DD). Mercado Ads
            acepta hasta 90 dias hacia atras.
        product_id: tipo de producto de Mercado Ads. Por defecto PADS.

    Returns:
        DataFrame con una fila por publicacion: ADS_SALES_ITEMS (ventas
        atribuidas a publicidad), ADS_UNITS, ADS_DIRECT_UNITS, ADS_COST, etc.
        Las publicaciones sin anuncios no aparecen.
    """
    client = _resolve_client(client, account)
    ids = frames.normalize_id_list(item_ids)
    start = _as_date_text(date_from)
    end = _as_date_text(date_to)
    if not ids:
        return frames.build_frame([], column_order=ADS_ITEM_COLUMNS)
    if not start or not end:
        raise ValueError("date_from y date_to son obligatorios para leer Product Ads.")

    advertisers = get_advertisers(
        product_id=product_id,
        site_id=site_id or client.site_id,
        client=client,
        account=account,
    )
    if advertisers.empty:
        logger.info("La cuenta %s no tiene advertiser de %s.", client.account, product_id)
        return frames.build_frame([], column_order=ADS_ITEM_COLUMNS)

    advertiser = advertisers.iloc[0]
    advertiser_id = advertiser.get("ADVERTISER_ID")
    advertiser_site = advertiser.get("ADVERTISER_SITE_ID") or site_id or client.site_id
    if advertiser_id is None or not advertiser_site:
        return frames.build_frame([], column_order=ADS_ITEM_COLUMNS)

    groups = _search_ad_groups(client, advertiser_site, advertiser_id, ids)
    if groups.empty:
        logger.info("Las publicaciones consultadas no tienen Ad Groups de Product Ads.")
        return frames.build_frame([], column_order=ADS_ITEM_COLUMNS)

    frames_out = []
    total = len(groups)
    for position, (_index, group) in enumerate(groups.iterrows(), start=1):
        group_id = group.get("ADS_AD_GROUP_ID")
        if group_id is None:
            continue
        ads = _get_ad_group_ads(client, advertiser_site, group_id, start, end)
        if not ads.empty:
            frames_out.append(ads)
        if progress is not None:
            progress(position, total)

    if not frames_out:
        return frames.build_frame([], column_order=ADS_ITEM_COLUMNS)

    all_ads = pd.concat(frames_out, ignore_index=True)
    all_ads = all_ads[all_ads["ITEM_ID"].astype(str).isin(set(ids))]
    if all_ads.empty:
        return frames.build_frame([], column_order=ADS_ITEM_COLUMNS)

    grouped = (
        all_ads.groupby("ITEM_ID", as_index=False)
        .agg(
            ADS_AD_GROUP_ID=("ADS_AD_GROUP_ID", "first"),
            ADS_CAMPAIGN_ID=("ADS_CAMPAIGN_ID", "first"),
            ADS_STATUS=("ADS_STATUS", "first"),
            ADS_CATALOG_LISTING=("ADS_CATALOG_LISTING", "first"),
            ADS_UNITS=("ADS_UNITS", "sum"),
            ADS_DIRECT_UNITS=("ADS_DIRECT_UNITS", "sum"),
            ADS_INDIRECT_UNITS=("ADS_INDIRECT_UNITS", "sum"),
            ADS_SALES_ITEMS=("ADS_SALES_ITEMS", "sum"),
            ADS_ORGANIC_UNITS=("ADS_ORGANIC_UNITS", "sum"),
            ADS_COST=("ADS_COST", "sum"),
            ADS_CLICKS=("ADS_CLICKS", "sum"),
            ADS_PRINTS=("ADS_PRINTS", "sum"),
        )
        .sort_values("ADS_SALES_ITEMS", ascending=False)
    )
    return frames.select_columns(
        frames.build_frame(grouped.to_dict("records"), column_order=ADS_ITEM_COLUMNS),
        columns,
        exclude,
    )
