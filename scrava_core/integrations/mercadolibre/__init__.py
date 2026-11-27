"""Integracion de SOLO LECTURA con Mercado Libre: productos y publicaciones.

Todas las funciones devuelven DataFrames y aceptan `columns` para elegir que
columnas queres en el resultado.

Uso rapido (crea el cliente por cuenta y cachea el token):

    import scrava_core.integrations.mercadolibre as meli

    df_pub = meli.search_publications(account="HP", status="active")
    df_atr = meli.get_publication_attributes(df_pub["ITEM_ID"], account="HP")
    df_prod = meli.get_catalog_products_from_publications(df_pub["ITEM_ID"], account="HP")

    print(meli.available_columns(df_pub))

Costos, catalogo, ventas y Product Ads:

    df_costos = meli.get_publication_costs("MLA123", account="HP")
    df_p2w = meli.get_catalog_competition(["MLA123", "MLA456"], account="HP")
    df_sku = meli.get_sales_by_sku(date_from="2026-10-01", date_to="2026-10-23", account="HP")
    df_ads = meli.get_product_ads_metrics(
        ["MLA123", "MLA456"], date_from="2026-10-01", date_to="2026-10-23", account="HP"
    )

Con cliente explicito (compartilo entre consultas para reusar el token):

    from scrava_core.integrations.mercadolibre import MercadoLibreClient
    import scrava_core.integrations.mercadolibre as meli

    hp = MercadoLibreClient("HP")
    df_pub = meli.search_publications(client=hp, columns=["ITEM_ID", "title", "price", "ATTR_GTIN"])
    df_prod = meli.search_catalog_products(client=hp, q="teclado", max_results=20)

Credenciales: LoginDB/Meli_Credentials.env (HP_* y DMAKER_*).
El refresh_token se renueva solo y el nuevo queda cacheado en Data/meli_tokens.json.

Docs: https://developers.mercadolibre.com.ar/es_ar/api-docs-es
"""

# 1) Imports
import logging

from scrava_core.integrations.mercadolibre import ads, auth, catalog, config, fees, frames, orders, products, publications
from scrava_core.integrations.mercadolibre.client import (
    MercadoLibreClient,
    MercadoLibreError,
    MercadoLibreHTTPError,
    MercadoLibreRateLimitError,
    get_client,
)

logger = logging.getLogger(__name__)


# 2) Constantes y configuracion local
DEFAULT_ACCOUNT = config.DEFAULT_ACCOUNT

# Lee LoginDB/Meli_Credentials.env una vez al importar. No dispara red ni falla si no existe.
config.reload_credentials()


# 4) API publica del modulo

# --- Publicaciones (items) ---
search_publications = publications.search_publications
get_publication = publications.get_publication
get_publications = publications.get_publications
search_publication_ids = publications.search_publication_ids
get_publication_attributes = publications.get_publication_attributes
get_publication_variations = publications.get_publication_variations
get_publication_descriptions = publications.get_publication_descriptions
get_publication_status_summary = publications.get_publication_status_summary
get_catalog_product_ids_from_publications = publications.get_catalog_product_ids_from_publications
get_account_info = publications.get_account_info

# --- Productos de catalogo y categorias ---
get_catalog_product = products.get_catalog_product
get_catalog_products = products.get_catalog_products
search_catalog_products = products.search_catalog_products
get_catalog_products_from_publications = products.get_catalog_products_from_publications
get_catalog_product_attributes = products.get_catalog_product_attributes
get_category_attributes = products.get_category_attributes
get_attribute_values = products.get_attribute_values
get_categories = products.get_categories
get_sites = products.get_sites

# --- Utilidades de DataFrame ---
select_columns = frames.select_columns
available_columns = frames.available_columns
normalize_id_list = frames.normalize_id_list

# --- Credenciales ---
available_accounts = config.available_accounts
register_account = config.register_account
reload_credentials = config.reload_credentials
credentials_source = config.credentials_source
Credentials = auth.Credentials
resolve_credentials = auth.resolve_credentials
read_token_store = auth.read_token_store

# --- Costos, rebates (aportes) y envio ---
get_listing_prices = fees.get_listing_prices
get_publication_costs = fees.get_publication_costs
get_seller_promotions = fees.get_seller_promotions
get_promotion_items = fees.get_promotion_items
get_rebates_by_publication = fees.get_rebates_by_publication
estimate_shipping_cost = fees.estimate_shipping_cost
get_item_shipping_options = fees.get_item_shipping_options

# --- Competencia en catalogo ---
get_price_to_win = catalog.get_price_to_win
get_catalog_competition = catalog.get_catalog_competition
catalog_product_url = catalog.catalog_product_url

# --- Ventas por SKU (ordenes) ---
search_orders = orders.search_orders
get_sales_by_sku = orders.get_sales_by_sku
get_order_items = orders.get_order_items

# --- Product Ads (Mercado Ads) ---
get_advertisers = ads.get_advertisers
get_product_ads_metrics = ads.get_product_ads_metrics

# --- Errores ---
MercadoLibreAuthError = auth.MercadoLibreAuthError

__all__ = [
    "MercadoLibreClient",
    "MercadoLibreError",
    "MercadoLibreHTTPError",
    "MercadoLibreRateLimitError",
    "MercadoLibreAuthError",
    "Credentials",
    "search_publications",
    "get_publication",
    "get_publications",
    "search_publication_ids",
    "get_publication_attributes",
    "get_publication_variations",
    "get_publication_descriptions",
    "get_publication_status_summary",
    "get_catalog_product_ids_from_publications",
    "get_account_info",
    "get_catalog_product",
    "get_catalog_products",
    "search_catalog_products",
    "get_catalog_products_from_publications",
    "get_catalog_product_attributes",
    "get_category_attributes",
    "get_attribute_values",
    "get_categories",
    "get_sites",
    "get_listing_prices",
    "get_publication_costs",
    "get_seller_promotions",
    "get_promotion_items",
    "get_rebates_by_publication",
    "estimate_shipping_cost",
    "get_item_shipping_options",
    "get_price_to_win",
    "get_catalog_competition",
    "catalog_product_url",
    "search_orders",
    "get_sales_by_sku",
    "get_order_items",
    "get_advertisers",
    "get_product_ads_metrics",
    "select_columns",
    "available_columns",
    "normalize_id_list",
    "available_accounts",
    "register_account",
    "reload_credentials",
    "credentials_source",
    "resolve_credentials",
    "read_token_store",
    "get_client",
]
