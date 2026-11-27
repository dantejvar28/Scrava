"""Ventas de Mercado Libre agrupadas por SKU. Solo GET.

- GET /orders/search?seller=...&order.status=paid&order.date_created.from=...
  devuelve las ordenes del vendedor con `order_items[].item.seller_sku` y
  `quantity`. Se agrega por SKU para obtener el total vendido del SKU en el
  periodo, sumando todas las publicaciones que lo comparten.

La API guarda ordenes de los ultimos 12 meses. Para ventanas mas largas hay que
usar los reportes de facturacion.

Docs: https://developers.mercadolibre.com.ar/es_ar/gestiona-ventas
"""

# 1) Imports
import datetime
import logging

import pandas as pd

from scrava_core.integrations.mercadolibre import config as meli_config
from scrava_core.integrations.mercadolibre import frames
from scrava_core.integrations.mercadolibre.client import get_client


# 2) Constantes y configuracion local
logger = logging.getLogger(__name__)

ORDER_SEARCH_PATH = "/orders/search"
ORDERS_PAGE_SIZE = 50
ORDERS_MAX_OFFSET = 10000
SITE_TIMEZONE_OFFSET = "-03:00"

SALES_BY_SKU_COLUMNS = ("SKU", "UNITS_SOLD", "ORDERS_COUNT", "SALES_AMOUNT")
ORDER_ITEM_COLUMNS = (
    "ORDER_ID",
    "ORDER_STATUS",
    "ORDER_DATE",
    "ITEM_ID",
    "VARIATION_ID",
    "SKU",
    "QUANTITY",
    "UNIT_PRICE",
    "TOTAL_AMOUNT",
)


# 3) Helpers privados


def _resolve_client(client, account):
    return client if client is not None else get_client(account)


def _clean(value):
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    text = str(value).strip()
    return text or None


def _as_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_order_datetime(value, end_of_day=False):
    """Convierte date/datetime/texto al formato que espera /orders/search.

    La API descarta minutos, segundos y milisegundos; se manda la hora igual
    porque es el formato documentado.
    """
    if value is None:
        return None
    if isinstance(value, datetime.datetime):
        moment = value
    elif isinstance(value, datetime.date):
        moment = datetime.datetime.combine(
            value,
            datetime.time.max if end_of_day else datetime.time.min,
        )
    else:
        text = str(value).strip()
        if not text:
            return None
        if "T" in text:
            return text
        try:
            moment = datetime.datetime.fromisoformat(text)
        except ValueError:
            return text
    return moment.strftime("%Y-%m-%dT%H:%M:%S.000") + SITE_TIMEZONE_OFFSET


def _as_csv(value):
    if value is None:
        return None
    if isinstance(value, (list, tuple, set, frozenset)):
        parts = [str(item).strip() for item in value if str(item).strip()]
        return ",".join(parts) or None
    text = str(value).strip()
    return text or None


def _flatten_order_items(orders):
    rows = []
    for order in orders or []:
        if not isinstance(order, dict):
            continue
        order_id = order.get("id")
        order_status = order.get("status")
        order_date = order.get("date_closed") or order.get("date_created")
        for order_item in order.get("order_items") or []:
            if not isinstance(order_item, dict):
                continue
            item = order_item.get("item") if isinstance(order_item.get("item"), dict) else {}
            quantity = _as_float(order_item.get("quantity"))
            unit_price = _as_float(order_item.get("unit_price"))
            rows.append(
                {
                    "ORDER_ID": order_id,
                    "ORDER_STATUS": order_status,
                    "ORDER_DATE": order_date,
                    "ITEM_ID": item.get("id"),
                    "VARIATION_ID": item.get("variation_id"),
                    "SKU": _clean(item.get("seller_sku")) or _clean(item.get("seller_custom_field")),
                    "QUANTITY": quantity if quantity is not None else 0,
                    "UNIT_PRICE": unit_price,
                    "TOTAL_AMOUNT": (quantity or 0) * (unit_price or 0),
                }
            )
    return frames.build_frame(rows, column_order=ORDER_ITEM_COLUMNS)


# 4) API publica del modulo


def search_orders(
    user_id=None,
    date_from=None,
    date_to=None,
    status="paid",
    client=None,
    account=meli_config.DEFAULT_ACCOUNT,
    limit=ORDERS_PAGE_SIZE,
    max_orders=None,
    progress=None,
):
    """Lista las ordenes del vendedor en un rango de fechas.

    Args:
        user_id: vendedor. Si se omite, el de la cuenta.
        date_from/date_to: date, datetime o ISO 8601. Se arma en hora de MLA.
        status: estado de la orden (default `paid`). Acepta lista o texto CSV.
        max_orders: tope de ordenes a traer (None = todas).

    Returns:
        (lista de ordenes crudas, total informado por la API)
    """
    client = _resolve_client(client, account)
    seller_id = user_id if user_id is not None else client.user_id
    page_size = max(1, min(int(limit), ORDERS_PAGE_SIZE))
    params = {
        "seller": seller_id,
        "order.status": _as_csv(status),
        "order.date_created.from": _to_order_datetime(date_from),
        "order.date_created.to": _to_order_datetime(date_to, end_of_day=True),
    }

    orders = []
    total = None
    offset = 0
    while True:
        payload = client.get(ORDER_SEARCH_PATH, dict(params, limit=page_size, offset=offset))
        if not isinstance(payload, dict):
            break
        results = payload.get("results") or []
        if total is None:
            try:
                total = int((payload.get("paging") or {}).get("total"))
            except (TypeError, ValueError):
                total = None
        orders.extend(results)
        if progress is not None:
            progress(len(orders), total)
        if not results:
            break
        offset += len(results)
        if max_orders is not None and len(orders) >= max_orders:
            orders = orders[:max_orders]
            break
        if total is not None and offset >= total:
            break
        if offset >= ORDERS_MAX_OFFSET:
            logger.warning(
                "Se alcanzo el tope de %s ordenes de /orders/search: el total puede quedar incompleto.",
                ORDERS_MAX_OFFSET,
            )
            break

    return orders, total


def get_sales_by_sku(
    user_id=None,
    date_from=None,
    date_to=None,
    status="paid",
    client=None,
    account=meli_config.DEFAULT_ACCOUNT,
    limit=ORDERS_PAGE_SIZE,
    max_orders=None,
    progress=None,
    columns=None,
    exclude=None,
):
    """Unidades vendidas por SKU en el periodo, sumando todas las publicaciones.

    Returns:
        DataFrame con SKU, UNITS_SOLD, ORDERS_COUNT y SALES_AMOUNT.
        Las ordenes sin seller_sku se omiten del agregado por SKU.
    """
    client = _resolve_client(client, account)
    orders, _total = search_orders(
        user_id=user_id,
        date_from=date_from,
        date_to=date_to,
        status=status,
        client=client,
        account=account,
        limit=limit,
        max_orders=max_orders,
        progress=progress,
    )
    items = _flatten_order_items(orders)
    if items.empty:
        return frames.build_frame([], column_order=SALES_BY_SKU_COLUMNS)

    with_sku = items[items["SKU"].notna()]
    if with_sku.empty:
        logger.warning("Las ordenes del periodo no traen seller_sku: no se puede agrupar por SKU.")
        return frames.build_frame([], column_order=SALES_BY_SKU_COLUMNS)

    sales = (
        with_sku.groupby("SKU", as_index=False)
        .agg(
            UNITS_SOLD=("QUANTITY", "sum"),
            ORDERS_COUNT=("ORDER_ID", "nunique"),
            SALES_AMOUNT=("TOTAL_AMOUNT", "sum"),
        )
        .sort_values("UNITS_SOLD", ascending=False)
    )
    return frames.select_columns(
        frames.build_frame(sales.to_dict("records"), column_order=SALES_BY_SKU_COLUMNS),
        columns,
        exclude,
    )


def get_order_items(
    user_id=None,
    date_from=None,
    date_to=None,
    status="paid",
    client=None,
    account=meli_config.DEFAULT_ACCOUNT,
    limit=ORDERS_PAGE_SIZE,
    max_orders=None,
    progress=None,
    columns=None,
    exclude=None,
):
    """Detalle de items vendidos (una fila por item de orden) en el periodo."""
    client = _resolve_client(client, account)
    orders, _total = search_orders(
        user_id=user_id,
        date_from=date_from,
        date_to=date_to,
        status=status,
        client=client,
        account=account,
        limit=limit,
        max_orders=max_orders,
        progress=progress,
    )
    return frames.select_columns(_flatten_order_items(orders), columns, exclude)
