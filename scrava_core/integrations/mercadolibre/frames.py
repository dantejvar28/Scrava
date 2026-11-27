"""Construccion de DataFrames a partir de las respuestas de Mercado Libre.

Convencion de nombres de columna:
  - Campos que vienen de la API con ese nombre: se conservan en minuscula (id, title, price...).
  - Campos derivados o aplanados: en MAYUSCULAS (PICTURE_URLS, SHIPPING_FREE_SHIPPING, ATTR_BRAND...).

Cada funcion devuelve un DataFrame listo para analizar o cargar. La seleccion de
columnas es case-insensitive y se hace con `select_columns`.

No hace llamadas de red.
"""

# 1) Imports
import logging

import pandas as pd


# 2) Constantes y configuracion local
logger = logging.getLogger(__name__)

# Campos escalares del item que se copian tal cual. Se excluyen a proposito los que
# vuelven como dict o lista (attributes, variations, pictures, shipping, seller_address,
# geolocation, sale_terms, health, sub_status, deal_ids, item_relations, warnings...)
ITEM_NATIVE_FIELDS = (
    "id",
    "site_id",
    "title",
    "subtitle",
    "seller_id",
    "category_id",
    "official_store_id",
    "price",
    "base_price",
    "original_price",
    "inventory_id",
    "currency_id",
    "initial_quantity",
    "available_quantity",
    "sold_quantity",
    "buying_mode",
    "listing_type_id",
    "listing_source",
    "condition",
    "status",
    "permalink",
    "permalink_timestamp",
    "domain_id",
    "catalog_product_id",
    "catalog_listing",
    "user_product_id",
    "product_id",
    "seller_sku",
    "parent_item_id",
    "seller_custom_field",
    "international_delivery_mode",
    "accepts_mercadopago",
    "video_id",
    "thumbnail",
    "thumbnail_id",
    "secure_thumbnail",
    "automatic_relist",
    "warranty",
    "start_time",
    "stop_time",
    "end_time",
    "expiration_time",
    "date_created",
    "last_updated",
)

PRODUCT_NATIVE_FIELDS = (
    "id",
    "name",
    "family_name",
    "status",
    "domain_id",
    "permalink",
    "parent_id",
    "date_created",
)

# Fechas ISO 8601 que se convierten a datetime.
ITEM_DATE_FIELDS = (
    "start_time",
    "stop_time",
    "end_time",
    "expiration_time",
    "permalink_timestamp",
    "date_created",
    "last_updated",
)

# Atributos muy usados que se promoted a columnas propias para no tener que pivotar.
# Valor: tupla de ids de atributo candidatos, en orden de prioridad.
COMMON_ITEM_ATTRIBUTES = {
    "ATTR_BRAND": ("BRAND",),
    "ATTR_MODEL": ("MODEL",),
    "ATTR_GTIN": ("GTIN",),
    "ATTR_SELLER_SKU": ("SELLER_SKU",),
    "ATTR_COLOR": ("MAIN_COLOR", "COLOR"),
    "ATTR_SIZE": ("SIZE",),
    "ATTR_CONDITION": ("ITEM_CONDITION",),
}

COMMON_PRODUCT_ATTRIBUTES = {
    "ATTR_BRAND": ("BRAND",),
    "ATTR_MODEL": ("MODEL",),
    "ATTR_GTIN": ("GTIN",),
}

FRAME_COLUMN_ORDER = (
    "ITEM_ID",
    "ITEM_TITLE",
    "VARIATION_ID",
    "ATTRIBUTE_SCOPE",
    "ATTRIBUTE_ID",
    "ATTRIBUTE_NAME",
    "VALUE_NAME",
)


# 3) Helpers privados


def _join(values, separator=" | "):
    parts = []
    for value in values or []:
        if value is None:
            continue
        text = str(value).strip()
        if text:
            parts.append(text)
    return separator.join(parts) if parts else None


def _name_of(container):
    """`city` puede venir como dict o como texto plano."""
    if isinstance(container, dict):
        return container.get("name")
    return container


def _first_attribute_value(attributes, candidate_ids):
    wanted = {str(candidate).upper() for candidate in candidate_ids}
    for attribute in attributes or []:
        if isinstance(attribute, dict) and str(attribute.get("id") or "").upper() in wanted:
            return attribute.get("value_name")
    return None


def _format_struct(struct):
    if not isinstance(struct, dict):
        return None
    number = struct.get("number")
    unit = struct.get("unit")
    if number is None and unit is None:
        return None
    text = "" if number is None else str(number)
    if unit:
        text = f"{text} {unit}".strip()
    return text or None


def _format_sale_terms(sale_terms):
    parts = []
    for term in sale_terms or []:
        if not isinstance(term, dict):
            continue
        value = term.get("value_name")
        if value is None:
            value = _format_struct(term.get("value_struct"))
        if value:
            parts.append(f"{term.get('id')}={value}")
    return _join(parts, " | ")


def _common_attributes(attributes, mapping):
    return {column: _first_attribute_value(attributes, candidates) for column, candidates in mapping.items()}


def _apply_column_order(frame):
    leading = [column for column in FRAME_COLUMN_ORDER if column in frame.columns]
    remaining = [column for column in frame.columns if column not in leading]
    return frame[leading + remaining]


# 4) API publica del modulo


def normalize_id_list(values):
    """Normaliza un id, texto separado por comas, lista o Serie de pandas a lista de strings sin duplicados."""
    if values is None:
        return []
    if isinstance(values, pd.Series):
        raw = values.tolist()
    elif isinstance(values, str):
        raw = values.split(",")
    elif isinstance(values, (list, tuple, set, frozenset)):
        raw = list(values)
    else:
        raw = [values]

    ordered = []
    seen = set()
    for value in raw:
        text = str(value).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        ordered.append(text)
    return ordered


def select_columns(frame, columns=None, exclude=None):
    """Devuelve el DataFrame con solo las columnas pedidas (case-insensitive).

    Args:
        frame: DataFrame de origen.
        columns: None, "all" o lista de columnas. Acepta "TITLE, PRICE" como texto.
        exclude: columnas a quitar, misma sintaxis que `columns`.

    Raises:
        ValueError: si se pide una columna que no existe. El mensaje lista las disponibles.
    """
    if frame is None:
        return pd.DataFrame()

    lookup = {str(column).lower(): column for column in frame.columns}
    result = frame

    if columns is not None:
        wanted = _parse_column_spec(columns)
        if wanted is not None:
            missing = [column for column in wanted if column.lower() not in lookup]
            if missing:
                raise ValueError(
                    f"Columnas inexistentes: {', '.join(missing)}. Disponibles: {_preview_columns(frame)}."
                )
            result = frame[[lookup[column.lower()] for column in wanted]]

    if exclude is not None:
        unwanted = _parse_column_spec(exclude) or []
        lookup = {str(column).lower(): column for column in result.columns}
        to_drop = {lookup[column.lower()] for column in unwanted if column.lower() in lookup}
        result = result.drop(columns=list(to_drop))

    return result.copy()


def available_columns(frame):
    """Lista de columnas disponibles del DataFrame."""
    return list(frame.columns) if frame is not None else []


def to_datetime_columns(frame, columns=ITEM_DATE_FIELDS):
    """Convierte a datetime las columnas de fecha presentes en el DataFrame."""
    if frame is None or frame.empty:
        return frame
    for column in columns:
        if column in frame.columns:
            frame[column] = pd.to_datetime(frame[column], format="ISO8601", errors="coerce", utc=True)
    return frame


def to_datetime_scalar(value):
    """Convierte un valor ISO 8601 a datetime. Si no se puede, lo deja como esta."""
    if value is None or value == "":
        return value
    try:
        return pd.to_datetime(value, format="ISO8601", errors="coerce", utc=True)
    except (TypeError, ValueError):
        return value


def _convert_dates(row, fields):
    for field in fields:
        if field in row:
            row[field] = to_datetime_scalar(row[field])
    return row



def flatten_account(user, parse_dates=True):
    """Aplana la respuesta de /users/me a un dict de una fila."""
    if not isinstance(user, dict):
        return {}
    status = user.get("status") or {}
    if not isinstance(status, dict):
        status = {}
    reputation = user.get("seller_reputation") or {}
    if not isinstance(reputation, dict):
        reputation = {}
    address = user.get("address") or {}
    if not isinstance(address, dict):
        address = {}
    row = {
        "USER_ID": user.get("id"),
        "NICKNAME": user.get("nickname"),
        "SITE_ID": user.get("site_id"),
        "COUNTRY_ID": user.get("country_id"),
        "USER_TYPE": user.get("user_type"),
        "FIRST_NAME": user.get("first_name"),
        "LAST_NAME": user.get("last_name"),
        "PERMALINK": user.get("permalink"),
        "SELLER_EXPERIENCE": user.get("seller_experience"),
        "USER_CITY": _name_of(address.get("city")),
        "USER_STATE": _name_of(address.get("state")),
        "TAG_LIST": _join(user.get("tags"), "|"),
        "SITE_STATUS": status.get("site_status"),
        "SELL_STATUS": status.get("sell"),
        "BUY_STATUS": status.get("buy"),
        "LIST_STATUS": status.get("list"),
        "REPUTATION_LEVEL_ID": reputation.get("level_id"),
        "REPUTATION_POINTS": reputation.get("points"),
        "REPUTATION_PERCENTAGE_POSITIVE": reputation.get("percentage_positive"),
    }
    if parse_dates:
        row["REGISTRATION_DATE"] = to_datetime_scalar(user.get("registration_date"))
    return row


def flatten_item(item, parse_dates=True):
    """Aplana un item de /items a un dict de una fila.

    Devuelve ademas las columnas derivadas: PICTURE_URLS, SHIPPING_*, SELLER_*,
    GEO_*, ATTR_*, VARIATION_COUNT, ATTRIBUTE_COUNT, SALE_TERMS_TEXT, etc.
    """
    if not isinstance(item, dict):
        return {}

    row = {field: item.get(field) for field in ITEM_NATIVE_FIELDS if field in item}
    row["ITEM_ID"] = row.get("id")
    row["ITEM_TITLE"] = row.get("title")

    pictures = [pic for pic in item.get("pictures") or [] if isinstance(pic, dict)]
    picture_urls = [(pic.get("secure_url") or pic.get("url")) for pic in pictures]
    row["PICTURE_COUNT"] = len(pictures)
    row["PICTURE_URLS"] = _join(picture_urls)
    row["MAIN_PICTURE_URL"] = (picture_urls[0] if picture_urls else None) or item.get("secure_thumbnail")

    variations = item.get("variations") or []
    row["VARIATION_COUNT"] = len(variations)
    row["HAS_VARIATIONS"] = bool(variations)

    attributes = item.get("attributes") or []
    row["ATTRIBUTE_COUNT"] = len(attributes)
    row.update(_common_attributes(attributes, COMMON_ITEM_ATTRIBUTES))

    row["SALE_TERMS_TEXT"] = _format_sale_terms(item.get("sale_terms"))
    row["CHANNEL_LIST"] = _join(item.get("channels"), "|")
    row["TAG_LIST"] = _join(item.get("tags"), "|")
    row["SUB_STATUS_LIST"] = _join(item.get("sub_status"), "|")
    row["DEAL_COUNT"] = len(item.get("deal_ids") or [])

    row.update(flatten_shipping(item.get("shipping")))
    row.update(flatten_address(item.get("seller_address")))

    geolocation = item.get("geolocation") or item.get("location") or {}
    if isinstance(geolocation, dict):
        row["GEO_LATITUDE"] = geolocation.get("latitude")
        row["GEO_LONGITUDE"] = geolocation.get("longitude")

    if parse_dates:
        row = _convert_dates(row, ITEM_DATE_FIELDS)
    return row


def flatten_shipping(shipping):
    """Aplana el bloque `shipping` de un item."""
    if not isinstance(shipping, dict):
        return {}
    dimensions = shipping.get("dimensions")
    if isinstance(dimensions, str) and dimensions:
        dimensions = dimensions.replace("x", " x ").strip()
    return {
        "SHIPPING_MODE": shipping.get("mode"),
        "SHIPPING_FREE_SHIPPING": shipping.get("free_shipping"),
        "SHIPPING_LOGISTIC_TYPE": shipping.get("logistic_type"),
        "SHIPPING_LOCAL_PICK_UP": shipping.get("local_pick_up"),
        "SHIPPING_STORE_PICK_UP": shipping.get("store_pick_up"),
        "SHIPPING_DIMENSIONS": dimensions,
        "SHIPPING_TAGS": _join(shipping.get("tags"), "|"),
    }


def flatten_address(address):
    """Aplana el bloque `seller_address` de un item."""
    if not isinstance(address, dict):
        return {}
    city = _name_of(address.get("city"))
    state = _name_of(address.get("state"))
    return {
        "SELLER_CITY": city,
        "SELLER_STATE": state,
        "SELLER_ZIP_CODE": address.get("zip_code"),
        "SELLER_ADDRESS": " ".join(
            part for part in (address.get("address_line"), city, state) if part
        ).strip() or None,
    }


def flatten_item_attributes(attributes, item_id=None, scope="item", variation_id=None):
    """Pasa la lista `attributes` de un item a filas en formato largo.

    Returns:
        list[dict] con ITEM_ID, VARIATION_ID, ATTRIBUTE_SCOPE, ATTRIBUTE_ID,
        ATTRIBUTE_NAME, VALUE_ID, VALUE_NAME, VALUE_STRUCT, VALUE_TYPE, etc.
    """
    rows = []
    for attribute in attributes or []:
        if not isinstance(attribute, dict):
            continue
        rows.append(
            {
                "ITEM_ID": item_id,
                "VARIATION_ID": variation_id,
                "ATTRIBUTE_SCOPE": scope,
                "ATTRIBUTE_ID": attribute.get("id"),
                "ATTRIBUTE_NAME": attribute.get("name"),
                "ATTRIBUTE_GROUP_ID": attribute.get("attribute_group_id"),
                "ATTRIBUTE_GROUP_NAME": attribute.get("attribute_group_name"),
                "VALUE_ID": attribute.get("value_id"),
                "VALUE_NAME": attribute.get("value_name"),
                "VALUE_STRUCT": _format_struct(attribute.get("value_struct")),
                "VALUE_TYPE": attribute.get("value_type"),
            }
        )
    return rows


def flatten_attribute_combinations(combinations, item_id=None, variation_id=None):
    """Pasa `variations[].attribute_combinations` a filas en formato largo."""
    rows = []
    for combination in combinations or []:
        if not isinstance(combination, dict):
            continue
        rows.append(
            {
                "ITEM_ID": item_id,
                "VARIATION_ID": variation_id,
                "ATTRIBUTE_SCOPE": "variation_combination",
                "ATTRIBUTE_ID": combination.get("id"),
                "ATTRIBUTE_NAME": combination.get("name"),
                "ATTRIBUTE_GROUP_ID": combination.get("attribute_group_id"),
                "ATTRIBUTE_GROUP_NAME": combination.get("attribute_group_name"),
                "VALUE_ID": combination.get("value_id"),
                "VALUE_NAME": combination.get("value_name"),
                "VALUE_STRUCT": _format_struct(combination.get("value_struct")),
                "VALUE_TYPE": combination.get("value_type"),
            }
        )
    return rows


def flatten_variation(variation, item_id=None):
    """Aplana una variacion a un dict de una fila."""
    if not isinstance(variation, dict):
        return {}
    combinations = [comb for comb in variation.get("attribute_combinations") or [] if isinstance(comb, dict)]
    row = {
        "ITEM_ID": item_id,
        "VARIATION_ID": variation.get("id"),
        "VARIATION_PRICE": variation.get("price"),
        "VARIATION_BASE_PRICE": variation.get("base_price"),
        "VARIATION_AVAILABLE_QUANTITY": variation.get("available_quantity"),
        "VARIATION_SOLD_QUANTITY": variation.get("sold_quantity"),
        "VARIATION_INVENTORY_ID": variation.get("inventory_id"),
        "VARIATION_CATALOG_PRODUCT_ID": variation.get("catalog_product_id"),
        "VARIATION_SELLER_CUSTOM_FIELD": variation.get("seller_custom_field"),
        "VARIATION_PICTURE_IDS": _join(variation.get("picture_ids"), "|"),
        "VARIATION_ATTRIBUTE_COUNT": len(variation.get("attributes") or []),
        "VARIATION_COMBINATION_COUNT": len(combinations),
        "VARIATION_COMBINATIONS": _join([comb.get("value_name") for comb in combinations], " x "),
        "VARIATION_ATTRIBUTE_IDS": _join([comb.get("id") for comb in combinations], " | "),
    }
    row.update(_common_attributes(variation.get("attributes") or [], COMMON_ITEM_ATTRIBUTES))
    row["VARIATION_SALE_TERMS_TEXT"] = _format_sale_terms(variation.get("sale_terms"))
    return row


def flatten_product(product, parse_dates=True):
    """Aplana un producto de /products a un dict de una fila."""
    if not isinstance(product, dict):
        return {}

    row = {field: product.get(field) for field in PRODUCT_NATIVE_FIELDS if field in product}
    row["PRODUCT_ID"] = row.get("id")
    row["PRODUCT_NAME"] = row.get("name")

    pictures = [pic for pic in product.get("pictures") or [] if isinstance(pic, dict)]
    picture_urls = [pic.get("url") for pic in pictures]
    row["PICTURE_COUNT"] = len(pictures)
    row["PICTURE_URLS"] = _join(picture_urls)
    row["MAIN_PICTURE_URL"] = picture_urls[0] if picture_urls else None

    children = product.get("children_ids") or []
    row["CHILD_COUNT"] = len(children)
    row["CHILD_IDS"] = _join(children, "|")

    attributes = product.get("attributes") or []
    row["ATTRIBUTE_COUNT"] = len(attributes)
    row.update(_common_attributes(attributes, COMMON_PRODUCT_ATTRIBUTES))

    main_features = [
        feature.get("text") for feature in product.get("main_features") or [] if isinstance(feature, dict)
    ]
    row["MAIN_FEATURES_TEXT"] = _join(main_features, " | ")

    settings = product.get("settings") or {}
    row["LISTING_STRATEGY"] = settings.get("listing_strategy") if isinstance(settings, dict) else None
    row["BUY_BOX_ACTIVATION_DATE"] = (
        settings.get("buy_box_activation_date") if isinstance(settings, dict) else None
    )

    buy_box = product.get("buy_box_winner")
    if isinstance(buy_box, dict):
        row["BUY_BOX_ITEM_ID"] = buy_box.get("item_id")
        row["BUY_BOX_SELLER_ID"] = buy_box.get("seller_id")
        row["BUY_BOX_PRICE"] = buy_box.get("price")
        row["BUY_BOX_BASE_PRICE"] = buy_box.get("base_price")
        row["BUY_BOX_TITLE"] = buy_box.get("title")
        row["BUY_BOX_CATALOG_PRODUCT_ID"] = buy_box.get("catalog_product_id")
        buy_box_shipping = buy_box.get("shipping") or {}
        row["BUY_BOX_SHIPPING_LOGISTIC_TYPE"] = (
            buy_box_shipping.get("logistic_type") if isinstance(buy_box_shipping, dict) else None
        )
        buy_box_seller = buy_box.get("seller") or {}
        row["BUY_BOX_SELLER_REPUTATION"] = (
            buy_box_seller.get("reputation_level_id") if isinstance(buy_box_seller, dict) else None
        )
    else:
        row["BUY_BOX_ITEM_ID"] = None
        row["BUY_BOX_SELLER_ID"] = None
        row["BUY_BOX_PRICE"] = None

    row["PICKER_COUNT"] = len(product.get("pickers") or [])
    row["HAS_BUY_BOX"] = isinstance(buy_box, dict)

    if parse_dates:
        row = _convert_dates(row, ("date_created",))
    return row


def flatten_product_attributes(attributes, product_id=None):
    """Pasa la lista `attributes` de un producto a filas en formato largo."""
    rows = []
    for attribute in attributes or []:
        if not isinstance(attribute, dict):
            continue
        rows.append(
            {
                "PRODUCT_ID": product_id,
                "ATTRIBUTE_SCOPE": "product",
                "ATTRIBUTE_ID": attribute.get("id"),
                "ATTRIBUTE_NAME": attribute.get("name"),
                "VALUE_ID": attribute.get("value_id"),
                "VALUE_NAME": attribute.get("value_name"),
                "VALUE_TYPE": attribute.get("value_type"),
            }
        )
    return rows


def flatten_category_attribute(attribute):
    """Aplana un atributo de /categories/{id}/attributes a un dict de una fila."""
    if not isinstance(attribute, dict):
        return {}
    tags = attribute.get("tags") or {}
    if not isinstance(tags, dict):
        tags = {}
    values = [value for value in attribute.get("values") or [] if isinstance(value, dict)]
    row = {
        "ATTRIBUTE_ID": attribute.get("id"),
        "ATTRIBUTE_NAME": attribute.get("name"),
        "VALUE_TYPE": attribute.get("value_type"),
        "VALUE_MAX_LENGTH": attribute.get("value_max_length"),
        "HIERARCHY": attribute.get("hierarchy"),
        "RELEVANCE": attribute.get("relevance"),
        "ATTRIBUTE_GROUP_ID": attribute.get("attribute_group_id"),
        "ATTRIBUTE_GROUP_NAME": attribute.get("attribute_group_name"),
        "IS_REQUIRED": tags.get("required"),
        "IS_NEW_REQUIRED": tags.get("new_required"),
        "IS_CONDITIONAL_REQUIRED": tags.get("conditional_required"),
        "IS_CATALOG_REQUIRED": tags.get("catalog_required"),
        "ALLOW_VARIATIONS": tags.get("allow_variations"),
        "VARIATION_ATTRIBUTE": tags.get("variation_attribute"),
        "MULTIVALUED": tags.get("multivalued"),
        "VALUE_COUNT": len(values),
        "VALUES_TEXT": _join([value.get("name") for value in values], " | "),
        "ALLOWED_UNITS": _join(attribute.get("allowed_units"), "|"),
    }
    if not row["ATTRIBUTE_ID"]:
        return {}
    return row


def flatten_attribute_value(attribute, value):
    """Aplana un valor permitido de un atributo de categoria."""
    if not isinstance(value, dict):
        return {}
    metadata = value.get("metadata") or {}
    if not isinstance(metadata, dict):
        metadata = {}
    return {
        "ATTRIBUTE_ID": attribute.get("id"),
        "ATTRIBUTE_NAME": attribute.get("name"),
        "VALUE_TYPE": attribute.get("value_type"),
        "VALUE_ID": value.get("id"),
        "VALUE_NAME": value.get("name"),
        "VALUE_METADATA_VALUE": metadata.get("value"),
        "VALUE_METADATA_RGB": metadata.get("rgb"),
    }


def flatten_listing_price(entry):
    """Aplana una fila de GET /sites/{SITE}/listing_prices.

    Trae el desglose de costos por tipo de publicacion: `sale_fee_details` trae
    `meli_percentage_fee` (cargo por vender), `fixed_fee` (cargo fijo) y
    `financing_add_on_fee` (cargo por financiacion). `listing_type_name` trae el
    nombre legible del tipo ("Clasica", "Premium", ...).
    """
    if not isinstance(entry, dict):
        return None
    sale_fee = entry.get("sale_fee_details") if isinstance(entry.get("sale_fee_details"), dict) else {}
    listing_fee = entry.get("listing_fee_details") if isinstance(entry.get("listing_fee_details"), dict) else {}
    return {
        "LISTING_TYPE_ID": entry.get("listing_type_id"),
        "LISTING_TYPE_NAME": entry.get("listing_type_name"),
        "LISTING_MAPPING": entry.get("mapping"),
        "LISTING_EXPOSURE": entry.get("listing_exposure"),
        "CURRENCY_ID": entry.get("currency_id"),
        "REQUIRES_PICTURE": entry.get("requires_picture"),
        "FREE_RELIST": entry.get("free_relist"),
        "STOP_TIME": entry.get("stop_time"),
        "CARGO_PUBLICAR": entry.get("listing_fee_amount"),
        "CARGO_PUBLICAR_FIJO": listing_fee.get("fixed_fee"),
        "CARGO_PUBLICAR_BRUTO": listing_fee.get("gross_amount"),
        "CARGO_VENDER_TOTAL": entry.get("sale_fee_amount"),
        "CARGO_VENDER_ML_PORCENTAJE": sale_fee.get("meli_percentage_fee"),
        "CARGO_VENDER_FIJO": sale_fee.get("fixed_fee"),
        "CARGO_VENDER_BRUTO": sale_fee.get("gross_amount"),
        "CARGO_FINANCIACION": sale_fee.get("financing_add_on_fee"),
        "CARGO_TOTAL_PORCENTAJE": sale_fee.get("percentage_fee"),
    }


def flatten_promotion_offer(entry):
    """Aplana una entrada de GET /seller-promotions/users/{USER_ID}.

    Forma real verificada contra la documentacion (no devuelve items, devuelve
    campanas):

        {"id": "P-MLA1806015", "type": "MARKETPLACE_CAMPAIGN",
         "status": "started", "start_date": "...", "finish_date": "...",
         "name": "...", "benefits": {"type": "REBATE",
                                     "meli_percent": 0, "seller_percent": 0}}

    Por eso `id` va a PROMOTION_ID: si no, `get_rebates_by_publication` descarta
    toda campana con `if not promotion_id` y nunca trae los items. Se conserva la
    forma legacy (donde `id` era la oferta y el campaign venia en `promotion_id`)
    para no romper si la API devuelve ambas claves.
    """
    if not isinstance(entry, dict):
        return None

    promotion_id = entry.get("promotion_id") or entry.get("id")
    if entry.get("promotion_id"):
        # Forma legacy: `id` era la oferta y la campana venia aparte.
        offer_id = entry.get("offer_id") or entry.get("id")
    else:
        offer_id = entry.get("offer_id")

    benefits = entry.get("benefits") if isinstance(entry.get("benefits"), dict) else {}
    return {
        "PROMOTION_OFFER_ID": offer_id,
        "PROMOTION_ID": promotion_id,
        "PROMOTION_TYPE": entry.get("type"),
        "PROMOTION_STATUS": entry.get("status"),
        "PROMOTION_NAME": entry.get("name"),
        "ITEM_ID": entry.get("item_id"),
        "PROMOTION_START_DATE": entry.get("start_date"),
        "PROMOTION_END_DATE": entry.get("finish_date") or entry.get("end_date"),
        "PROMOTION_BENEFITS_TYPE": benefits.get("type"),
        "PROMOTION_BENEFIT_ML": benefits.get("meli_percent"),
        "PROMOTION_BENEFIT_VENDEDOR": benefits.get("seller_percent"),
        "PROMOTION_APPROVED_BY_MELI": entry.get("approved_by_meli"),
        "PROMOTION_STOCK": entry.get("stock"),
    }


def flatten_promotion_item(entry, user_id=None):
    """Aplana un item dentro de una campana co-fondeada (aportes de Mercado Libre).

    `meli_percentage` es el aporte de Mercado Libre sobre el descuento (el "rebate"
    compartido) y `seller_percentage` el del vendedor. `price` es el precio ya
    descontado dentro de la campana.
    """
    if not isinstance(entry, dict):
        return None
    return {
        "ITEM_ID": entry.get("id"),
        "PROMOTION_OFFER_ID": entry.get("offer_id"),
        "PROMOTION_ID": entry.get("promotion_id"),
        "PROMOTION_USER_ID": user_id,
        "PROMOTION_STATUS": entry.get("status"),
        "PROMOTION_TYPE": entry.get("type"),
        "PROMOTION_NAME": entry.get("name"),
        "REBATE_ML_PORCENTAJE": entry.get("meli_percentage"),
        "REBATE_ML_PORCENTAJE_APORTES": _benefit_meli_percent(entry.get("benefits")),
        "REBATE_VENDEDOR_PORCENTAJE": entry.get("seller_percentage"),
        "DESCUENTO_TOTAL_PORCENTAJE": _discount_percentage(entry),
        "PRECIO_CON_REBAJA": entry.get("price"),
        "PRECIO_ORIGINAL_CAMPANA": entry.get("original_price"),
        "NET_PROCEEDS": entry.get("net_proceeds"),
        "BOOSTED_OFFER": entry.get("boosted_offer"),
        "DISCOUNT_MELI_BOOSTED_PERCENTAGE": entry.get("discount_meli_boosted_percentage"),
        "DISCOUNT_MELI_BOOST_AMOUNT": entry.get("discount_meli_boost_amount"),
        "TOTAL_PRICE_FOR_BOOSTED_OFFER": entry.get("total_price_for_boosted_offer"),
        "PROMOTION_START_DATE": entry.get("start_date"),
        "PROMOTION_END_DATE": entry.get("end_date"),
    }


def flatten_price_to_win(payload):
    """Aplana GET /items/{ITEM_ID}/price_to_win (competencia en catalogo).

    `price_to_win` es el precio sugerido para ganar la pagina de producto. En
    publicaciones que no compiten (status `listed`) o que no son de catalogo
    (`not_listed`) el precio viene en null.
    """
    if not isinstance(payload, dict):
        return None
    winner = payload.get("winner") if isinstance(payload.get("winner"), dict) else {}
    return {
        "ITEM_ID": payload.get("item_id"),
        "PRICE_TO_WIN": payload.get("price_to_win"),
        "CURRENT_PRICE": payload.get("current_price"),
        "CURRENCY_ID": payload.get("currency_id"),
        "CATALOG_STATUS": payload.get("status"),
        "VISIT_SHARE": payload.get("visit_share"),
        "CATALOG_PRODUCT_ID": payload.get("catalog_product_id"),
        "WINNER_ITEM_ID": winner.get("item_id"),
        "WINNER_PRICE": winner.get("price"),
        "REASON": _join(payload.get("reason"), "|"),
        "CONSISTENT": payload.get("consistent"),
        "COMPETITORS_SHARING_FIRST_PLACE": payload.get("competitors_sharing_first_place"),
    }


def flatten_shipping_option(option, item_id=None):
    """Aplana una opcion de GET /items/{ITEM_ID}/shipping_options.

    Se usa para ME1, donde /users/{id}/shipping_options/free no aplica
    (responde `invalid item's mode`). `cost` es lo que paga el comprador y
    `list_cost` la tarifa sin descuentos.
    """
    if not isinstance(option, dict):
        return None
    estimated = option.get("estimated_delivery_time")
    if not isinstance(estimated, dict):
        estimated = {}
    return {
        "ENVIO_ITEM_ID": item_id,
        "ENVIO_OPTION_ID": option.get("id"),
        "ENVIO_OPTION_HASH": option.get("option_hash"),
        "ENVIO_METHOD_ID": option.get("shipping_method_id"),
        "ENVIO_METHOD_NAME": option.get("name"),
        "ENVIO_COST": option.get("cost"),
        "ENVIO_LIST_COST": option.get("list_cost"),
        "ENVIO_BASE_COST": option.get("base_cost"),
        "ENVIO_CURRENCY_ID": option.get("currency_id"),
        "ENVIO_SHIPPING_METHOD_TYPE": option.get("shipping_method_type"),
        "ENVIO_SHIPPING_OPTION_TYPE": option.get("shipping_option_type"),
        "ENVIO_DISPLAY": option.get("display"),
        "ENVIO_ESTIMATED_DATE": estimated.get("date"),
    }


def flatten_advertiser(entry):
    """Aplana un advertiser de GET /advertising/advertisers?product_id=PADS."""
    if not isinstance(entry, dict):
        return None
    return {
        "ADVERTISER_ID": entry.get("advertiser_id"),
        "ADVERTISER_SITE_ID": entry.get("site_id"),
        "ADVERTISER_NAME": entry.get("advertiser_name"),
        "ADVERTISER_ACCOUNT_NAME": entry.get("account_name"),
    }


def flatten_ad_group(entry):
    """Aplana un Ad Group de Product Ads (busqueda por item_id)."""
    if not isinstance(entry, dict):
        return None
    return {
        "ADS_AD_GROUP_ID": entry.get("id"),
        "ADS_AD_GROUP_EXTERNAL_ID": entry.get("ad_group_external_id"),
        "ADS_AD_GROUP_TYPE": entry.get("ad_group_type"),
        "ADS_CAMPAIGN_ID": entry.get("campaign_id"),
        "ADS_STATUS": entry.get("status"),
        "ADS_ADVERTISER_ID": entry.get("advertiser_id"),
    }


def flatten_ad_item(entry):
    """Aplana un anuncio con metricas de Product Ads (una fila por item).

    `metrics.advertising_items_quantity` es la cantidad de ventas atribuidas a
    publicidad; `units_quantity` el total de unidades vendidas.
    """
    if not isinstance(entry, dict):
        return None
    metrics = entry.get("metrics") if isinstance(entry.get("metrics"), dict) else {}
    return {
        "ITEM_ID": entry.get("item_id"),
        "ADS_AD_GROUP_ID": entry.get("ad_group_id"),
        "ADS_CAMPAIGN_ID": entry.get("campaign_id"),
        "ADS_STATUS": entry.get("status"),
        "ADS_CATALOG_LISTING": entry.get("catalog_listing"),
        "ADS_UNITS": metrics.get("units_quantity"),
        "ADS_DIRECT_UNITS": metrics.get("direct_units_quantity"),
        "ADS_INDIRECT_UNITS": metrics.get("indirect_units_quantity"),
        "ADS_SALES_ITEMS": metrics.get("advertising_items_quantity"),
        "ADS_ORGANIC_UNITS": metrics.get("organic_units_quantity"),
        "ADS_COST": metrics.get("cost"),
        "ADS_CLICKS": metrics.get("clicks"),
        "ADS_PRINTS": metrics.get("prints"),
    }


def _safe_number(value):
    """Convierte a float tolerando None, '' y strings con coma decimal."""
    if value is None or isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(" ", "").replace("%", "")
    if not text:
        return 0.0
    if "," in text:
        text = text.replace(".", "").replace(",", ".")
    else:
        text = text.replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return 0.0


def _benefit_meli_percent(benefits):
    """Lee benefits.meli_percent de una campana co-fondeada (type=REBATE)."""
    if isinstance(benefits, dict):
        return benefits.get("meli_percent")
    return None


def _discount_percentage(entry):
    """Descuento total de la campana: meli + vendedor, o el discount_percentage explicito."""
    explicit = entry.get("discount_percentage")
    if explicit is not None:
        return explicit
    meli = entry.get("meli_percentage")
    seller = entry.get("seller_percentage")
    if meli is None and seller is None:
        return None
    total = _safe_number(meli) + _safe_number(seller)
    return round(total, 4)


def flatten_shipping_quote(payload):
    """Aplana la cotizacion de GET /users/{USER_ID}/shipping_options/free.

    Ojo: es una cotizacion estimada segun dimensiones y contexto, NO el cargo real
    aplicado al vendedor. Ese ultimo solo existe en /shipments/{id}/costs.

    Forma real verificada contra la API (MLA, 2026-10-06):

        {"coverage": {"all_country": {"list_cost": 8790,
                                      "currency_id": "ARS",
                                      "billable_weight": 1596}}}

    Es decir: no hay `list_cost` arriba del todo ni `options.free`, sino dentro de
    `coverage.<cobertura>`. Se intentan las tres formas para no depender de que la
    API no cambie de nuevo.
    """
    if not isinstance(payload, dict):
        return None

    # 1) Forma real: coverage.<cobertura>.{list_cost, currency_id, billable_weight}
    coverage = payload.get("coverage") if isinstance(payload.get("coverage"), dict) else {}
    cover_name = None
    cover = {}
    if coverage:
        cover_name = "all_country" if isinstance(coverage.get("all_country"), dict) else next(iter(coverage), None)
        selected = coverage.get(cover_name)
        cover = selected if isinstance(selected, dict) else {}

    # 2) Forma legacy: options.free[0]
    options = payload.get("options") if isinstance(payload.get("options"), dict) else {}
    free_methods = options.get("free") if isinstance(options.get("free"), list) else []
    free_method = free_methods[0] if free_methods and isinstance(free_methods[0], dict) else {}

    def first(*values):
        for value in values:
            if value is not None:
                return value
        return None

    return {
        "ENVIO_LIST_COST": first(cover.get("list_cost"), payload.get("list_cost"), free_method.get("list_cost")),
        "ENVIO_COST": first(cover.get("cost"), free_method.get("cost")),
        "ENVIO_COST_COTIZADO": payload.get("cost"),
        "ENVIO_COBERTURA": cover_name,
        "ENVIO_PESO_FACTURABLE": first(cover.get("billable_weight"), payload.get("billable_weight")),
        "ENVIO_SEGUROS": first(cover.get("insurance"), free_method.get("insurance")),
        "ENVIO_MODALIDAD": first(payload.get("mode"), free_method.get("mode")),
        "ENVIO_LOGISTIC_TYPE": first(payload.get("logistic_type"), free_method.get("logistic_type")),
        "ENVIO_CURRENCY_ID": first(cover.get("currency_id"), payload.get("currency_id"), free_method.get("currency_id")),
        "ENVIO_DIAS": payload.get("shipping_time"),
        "ENVIO_QUE_MENOR_COSTO": payload.get("cheapest_option"),
    }


def build_frame(rows, column_order=None):
    """Construye un DataFrame desde filas de dict, en el orden de columnas pedido.

    Si no hay filas pero se indica `column_order`, devuelve un DataFrame vacio con
    esas columnas (util para que `select_columns` y los consumidores encuentren el
    contrato aun cuando la API no devolvio resultados).
    """
    if not rows:
        return pd.DataFrame(columns=list(column_order) if column_order else None)
    frame = pd.DataFrame(rows)
    if column_order:
        ordered = [column for column in column_order if column in frame.columns]
        remaining = [column for column in frame.columns if column not in ordered]
        frame = frame[ordered + remaining]
    else:
        frame = _apply_column_order(frame)
    return frame


def normalize_bulk_entry(entry):
    """Normaliza una entrada del multiget de items.

    Acepta las dos formas documentadas: {code, body} (legacy) y
    {status_code, body, id} (endpoint /items/bulk).
    """
    if not isinstance(entry, dict):
        return None
    status = entry.get("status_code", entry.get("code", 200))
    try:
        status = int(status)
    except (TypeError, ValueError):
        status = 200
    if status != 200:
        body = entry.get("body") if isinstance(entry.get("body"), dict) else entry
        detail = body.get("message") or body.get("error") or body
        logger.warning("El multiget devolvio HTTP %s para el item %s: %s", status, entry.get("id"), detail)
        return None
    body = entry.get("body")
    if isinstance(body, dict):
        if not body.get("id") and entry.get("id"):
            body = {**body, "id": entry.get("id")}
        return body
    return entry if entry.get("id") else None


def _parse_column_spec(spec):
    """Normaliza la especificacion de columnas a lista, o None si pide todas."""
    if spec is None:
        return None
    if isinstance(spec, str):
        parts = [part.strip() for part in spec.split(",") if part.strip()]
    elif isinstance(spec, (list, tuple, set, frozenset)):
        parts = []
        for part in spec:
            text = str(part).strip()
            if text:
                parts.extend(item.strip() for item in text.split(",") if item.strip())
    else:
        raise TypeError(f"columns debe ser None, una lista o un texto; se recibio {type(spec).__name__}.")
    if not parts:
        return None
    if len(parts) == 1 and parts[0].lower() == "all":
        return None
    return parts


def _preview_columns(frame, limit=60):
    columns = list(frame.columns)
    if len(columns) <= limit:
        return ", ".join(columns)
    return ", ".join(columns[:limit]) + f", ... (+{len(columns) - limit} mas)"
