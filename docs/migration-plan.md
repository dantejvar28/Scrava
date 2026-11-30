# Plan de separación Core / Perfil

> Historical document: this is the migration plan used to extract Scrava Core
> from the original monorepo. Some paths refer to the old repository layout;
> current core paths and commands are documented in the root `README.md`.
> The core repository is now `dantejvar28/Scrava`; the profile repository is
> `CevenBI/Scrava-Ceven`.

Estado: borrador para revisión
Fecha: 2026-11-27
Alcance: separar el framework reutilizable (core open source) de las funcionalidades
del cliente actual (perfil privado), manteniendo la aplicación funcionando durante
toda la migración.

> **Estado de ejecución (2026-11-27):** fases 0, 1 y 2 validadas; la migración de
> código de la Fase 2.5 está completada (`scrava_core/` + `scrava_profile/`,
> `config/scrava.toml`, supervisor en `scrava_core/supervisor/` y assets en el
> perfil; shims legacy eliminados; 605 tests en verde). Queda la limpieza final:
> adoptar `scrava_core.api` en el perfil y consolidar los tests.
> El detalle vive en [`estado-ejecucion.md`](estado-ejecucion.md).

## 1. Objetivo

Convertir Scrava en dos productos con ciclos de vida independientes:

- Un **core open source**, actualizable por versión, que contiene el framework de
  aplicación y las capacidades reutilizables.
- Uno o más **perfiles de cliente**, privados, que contienen páginas, módulos,
  operaciones, SQL, configuración, branding y documentación del cliente.

La regla central es:

> El core nunca importa un perfil. El perfil solo importa la API pública del core.

## 2. Decisiones tomadas

| Tema | Decisión |
|---|---|
| Arquitectura | Core + perfiles |
| Repositorios | Repos separados |
| ScravaLink | Feature core, no plugin opcional |
| Backend | SQL Server como único backend de datos de negocio |
| Migración | Branch de trabajo, pruebas, y merge a `main` cuando esté validado |

### Supuestos a confirmar

- El repo actual (`Scrava`) queda como **perfil privado** y el core nace en un repo
  público nuevo con historia limpia.
- Mercado Libre queda como **integración core opcional**; el reporte
  `MeliPublicationsCosts` queda en el perfil.
- Los stores auxiliares SQLite actuales (`scheduler.db`, `notifications.db`,
  `source_recipes.db`, `presupuesto_temporal.db`) siguen como están en esta
  migración. SQL Server es el único backend de datos de negocio.
- La documentación del core se publica en inglés con una versión resumida en
  español; la UI y la documentación del perfil siguen en español.

## 3. Diagnóstico del acoplamiento actual

> **Nota histórica:** esta sección describe el estado **previo** a la migración
> (rutas `AppPages/`, `Modules/`, `Operations/`, etc.). Se conserva como registro
> del diagnóstico; ya no refleja el árbol actual. Ver
> [`estado-ejecucion.md`](estado-ejecucion.md).

El proyecto está separado por capas (UI / Modules / Operations), pero no por
producto vs. cliente. Los principales acoplamientos son:

1. `main.py` es shell, login, CSS, branding, roles y navegación. Además importa
   `AppPages.UserCreation`, con lo que el núcleo depende de una página.
2. `AppPages/Board.py` hace `from main import set_page, logo_path`: dependencia
   circular entre página y entrypoint.
3. `Modules/page_loader.py` escanea carpetas fijas y usa el título como clave.
   Dos perfiles/páginas con el mismo título colisionan.
4. `Modules/DBConection.py` mezcla motor DB, autenticación y 24 funciones del
   dominio de publicaciones/Bench.
5. `Modules/DBSourcesOperations.py` mezcla el motor genérico de fuentes con 11
   funciones de Presupuesto y 3 funciones muertas con columnas del cliente.
6. `Modules/NetsuiteDataExtraction.py` contiene casi todo el modelo NetSuite del
   cliente: Rubro, Marca, SubRubro, empleados, ventas, stock y órdenes de compra.
7. El scheduler descubre operaciones con `os.listdir("Operations")` y guarda el
   nombre de archivo, no un ID estable.
8. `app_admin_cli.py` inicializa ScravaLink de forma directa. Como ScravaLink es
   core, esto es aceptable, pero la declaración de servicios debe ser config.
9. Hay datos del cliente hardcodeados en el core: `@ceven.com`,
   `equipo.bi@ceven.com`, cuentas `HP`/`DMAKER`, roles, logos y rutas de
   credenciales.
10. `UnitTests/` está en `.gitignore`: el core no puede publicarse sin tests.
11. No hay `pyproject.toml`, migraciones de esquema ni versión de compatibilidad.
12. Las rutas se resuelven con `Path(__file__).parents[...]`. Cuando el core se
    instale como paquete, esas rutas apuntarán a `site-packages`, no al deployment.

## 4. Modelo objetivo: tres capas

| Capa | Qué es | Repositorio | Ejemplos |
|---|---|---|---|
| Core | Framework de aplicación, auth, navegación, DB, widgets, recetas, scheduler, notificaciones, supervisor, ScravaLink | Público, MIT, versionado | `scrava-core` |
| Integraciones core opcionales | Capacidades reutilizables que pueden activarse por configuración | Dentro del core, como subpaquetes | Mercado Libre |
| Perfil | Páginas, módulos, operaciones, SQL, branding, configuración y documentación del cliente | Privado, uno por cliente | `scrava-profile-bench` |

## 5. Qué queda en cada capa

### 5.1 Core

| Componente actual | Destino core |
|---|---|
| `main.py` (login, menú, CSS, roles) | `scrava_core/app.py`, `navigation.py`, `theme.py`, `auth/` |
| `Modules/page_loader.py` | Registro de páginas multi-paquete con IDs estables |
| `admin/`, `app_admin_cli.py` | Supervisor config-driven |
| `scrava_widgets/` | UI core (`Kpicard`, `DataTable`, `LoadingSpinner`, `ConfirmDialog`) |
| `Modules/EventBus.py`, `EventRegistry.py`, `NotificationRegistry.py` | Sistema de eventos core |
| `Modules/EmailOperations.py` | Transporte SMTP + store SQLite + listener configurable |
| `Modules/SourceTransform/`, `Modules/SourceRecipeStore.py` | Motor de recetas de ingesta |
| `SourceManagmentPages/SourcesList.py`, `NewSourcePage.py`, `CheckSourceData.py`, `SourceRecipePage.py` | Gestión genérica de fuentes |
| `AppPages/MainScheduler.py`, `SchedulingOperations/Scheduler_Service.py` | Scheduler core con registro de operaciones |
| `AppPages/RoleManagmentPage.py`, `UserCreation.py`, `UserEdit.py`, `SelfUserManagment.py` | Auth/usuarios core |
| `AppPages/NotificationManager.py` | Notificaciones core |
| `Modules/DBConection.py` (parte genérica + auth) | Motor DB y repositorio de auth |
| `Modules/DBSourcesOperations.py` (parte genérica) | Motor de fuentes |
| `Modules/Validations.py` (parte genérica) | Validaciones de tablas/CSV |
| `Modules/DBIntermediateNetsuite.py` | Acceso a DB intermedia de staging |
| `Modules/NetsuiteDataExtraction.py` (solo cliente genérico) | Cliente NetSuite |
| `Modules/ComplexDBOperations/*` | ScravaLink completo |
| `AppPages/QueriesAdmin.py` | Página ScravaLink |
| `Modules/MercadoLibreIntegration/*` | Integración MELI opcional |
| `Queries/SystemSourcesTable.sql` | Migración core (`SystemRegister`) |
| Tests de core | `tests/` versionado |

### 5.2 Perfil Bench

| Componente actual | Destino perfil |
|---|---|
| `AppPages/Board.py`, `Modules/BoardOperations.py` | `pages/board`, `modules/board` |
| `AppPages/Presupuesto.py`, `Modules/BudgetOperations/*`, `Modules/PresupuestoTemporalDB.py`, `DashboardPages/DashboardPresupuesto.py`, `Modules/Validatedata.py` | `modules/budget` + `pages/presupuesto` |
| `PublicationList`, `ArticleList`, `ArticleEdit`, `AddPublication`, `ProductCheck`, `BenchExtractionManagment` + funciones de publicación de `DBConection` | `modules/publishing` + `pages/publications` |
| `SourceManagmentPages/CustomerTracking.py` | `pages/customer_tracking` |
| `AppPages/UploadMeliData.py` | `pages/meli_upload` |
| `AppPages/Rebates.py`, `Operations/RebatesControlNotification.py` | `modules/rebates` |
| `DashboardPages/SalesOrderDash.py`, `SalesOrderUpdate.py`, `NetsuiteDataUpdate.py`, `NetsuiteSecondaryDataUpdate.py`, `ResolveCosts.py` | `modules/netsuite_data` |
| `Operations/Bench*.py`, `BenchDefinitions/`, `MatchBenchProducts.py`, `BenchExcelExport.py`, `DataCollectorGoogle.py`, `sync_linked.py` | `operations/bench` |
| `Operations/MeliPublicationsCosts.py` | `operations/meli_costs` (usa la integración MELI del core) |
| `Operations/ZentorCostsUpdate.py`, `ProductecaConnect.py` | `modules/integrations/` + `operations/` |
| SQL de negocio | `queries/` |
| Logos GFK/Context/Tesys, branding Bench | `assets/` |
| Docs de Presupuesto/Forecast/Bench | `docs/` |

## 6. Auditoría: funciones del core que deben pasar al perfil

> **Nota histórica:** la auditoría siguiente usa las rutas previas a la migración
> y se conserva como registro de las decisiones. El código ya vive en
> `scrava_core/` y `scrava_profile/`.

### 6.1 `Modules/DBConection.py` → repositorio de Publishing

Mover a `scrava_profile/modules/publishing/repository.py`:

**Bloque Category / Stores / Products**

- `get_category_links`
- `get_store_data`
- `get_categories_data`
- `insert_category_link`
- `update_category_link`
- `update_category_link_by_id`
- `delete_category_link`
- `delete_category_link_by_id`
- `get_category_link`
- `get_all_category_links`
- `get_products`
- `get_products_minimal`
- `get_category_links_minimal`

**Bloque Publicaciones / Matching**

- `insert_new_publications`
- `get_unlinked_publications`
- `get_unlinked_publications_minimal`
- `get_matched_join`
- `get_cleaned_publication_links`
- `get_store_id_map`
- `resolve_store_id`
- `insert_product_publications`
- `get_matched_join_excluding_existing`
- `mark_unlinked_as_linked`
- `sync_unlinked_linked_flags`

Consumidores actuales: `AppPages/BenchExtractionManagment.py`,
`Operations/BenchDefinitions/CategoryBenchLink.py`, `Operations/BenchProductExtraction.py`,
`Operations/MatchBenchProducts.py`, `Operations/sync_linked.py`. Todos custom.

**Queda en el core**

- `get_user_data` y `get_users_mails` → repositorio de auth core.
- `query_update`, `query_bulk_insert`, `query_select`, `read_db_to_dataframe`,
  `query_delete` → motor DB core.

### 6.2 `Modules/DBSourcesOperations.py` → repositorio de Presupuesto

Mover a `scrava_profile/modules/budget/repository.py`:

- `_normalize_month_text`
- `_month_text_to_number`
- `get_presupuesto_filtered`
- `update_presupuesto_row`
- `actualizar_item_presupuesto`
- `close_presupuesto`
- `open_presupuesto`
- `insert_presupuesto_line`
- `delete_presupuesto_line_by_id`
- `verify_presupuesto_is_closed`
- `verify_this_presupuesto_is_already_uploaded`

También se llevan los eventos `@notificable("presupuesto_cerrado")` y
`@notificable("presupuesto_abierto")`.

Consumidores: `AppPages/Presupuesto.py`,
`Modules/BudgetOperations/BudgetDetailLine.py`,
`Modules/BudgetOperations/RecomendationAlgorithms.py`,
`Modules/BoardOperations.py`. Todos custom.

**Funciones muertas a eliminar**

No tienen consumidores y hardcodean `Responsable`, `Marca`, `Rubro`, `Mes`,
`FECHA` y `Canal`:

- `count_table_rows_filtered`
- `select_data_page_filtered`
- `get_years_from_table`

Recomendación: eliminarlas. Si se quieren conservar, moverlas al repositorio de
Presupuesto y parametrizar las columnas.

**Queda en el core**

- `get_connection`, `read_db_to_dataframe`
- `new_source_creation`
- `list_tables_with_columns`
- `_quote_identifier`, `_table_column_names`, `_lookup_tables`,
  `_resolve_table_name`, `_resolve_column_name`, `_normalize_lookup_columns`,
  `_normalize_lookup_filters`, `_build_lookup_query`
- `read_lookup_table`
- `select_table_data`
- `import_schema`
- `_executemany_with_retry`
- `insert_new_data_validated`
- `select_table_headers`
- `count_table_rows`
- `select_data_page`

### 6.3 `Modules/NetsuiteDataExtraction.py` → extracción del cliente

Mover a `scrava_profile/modules/netsuite_data/extraction.py`.

**Constantes SQL**

- `query_items`
- `query_Customers`
- `query_Class`
- `query_rubro`
- `query_marca`
- `query_employee`
- `query_customercategory`

**Funciones**

- `fetch_netsuite_items`
- `fetch_netsuite_customers`
- `fetch_netsuite_secondary_data`
- `fetch_netsuite_last_six_month_sales`
- `fetch_pm_by_item`
- `extract_stock_to_df`
- `extract_po_to_df`
- `get_items_stock_and_pos`
- `fetch_class_pm_brand_category`

**SQL asociado que también se mueve**

- `Queries/Query_stock.sql`
- `Queries/query_OC.sql`

Consumidores: `Operations/NetsuiteDataUpdate.py`,
`Operations/NetsuiteSecondaryDataUpdate.py`,
`Modules/BudgetOperations/RecomendationAlgorithms.py`. Todos custom.

**Queda en el core**

Solo la parte reusable del cliente NetSuite:

- `get_connection`
- `get_netsuite_data_with_query`

Destino: `scrava_core/integrations/netsuite/client.py`.

### 6.4 `Modules/Validations.py`

Mover a `scrava_profile/modules/publishing/marketplaces.py`:

- `ValidateStoreLink`
- El diccionario `ValidLinks` con BNA, Bapro, ICBC, Fravega, Cetrogar,
  Galicia, Megatone y Macro.

Consumidores: `AppPages/AddPublication.py` y `AppPages/ProductCheck.py`. Ambos custom.

**Queda en el core**

- `SQL_TO_PANDAS`
- `derecha`
- `is_valid_table_name`
- `validate_csv`

### 6.5 `Modules/ComplexDBOperations/QueryConstructor.py`

Eliminar del core:

- `GetTransactionsMainQuery`
- `InitializeQuery`

Leen `Queries/RebatesQueries/MainTransactionQuery.sql`, usan `os.getcwd()` y no
tienen consumidores. Además, ese archivo SQL no existe en el repositorio.

Si en el futuro se necesita ese constructor para Rebates, se implementa en el perfil.

### 6.6 Hardcodeos de cliente que deben salir del core

**Destinatarios de correo**

- `Modules/EmailOperations.py`, `notification_event_listener`: agrega siempre
  `equipo.bi@ceven.com`.
- `SourceManagmentPages/CheckSourceData.py`: repite `equipo.bi@ceven.com` en 4 lugares.

Pasa a configuración del perfil:

```toml
[notifications]
default_recipients = ["equipo.bi@ceven.com"]
always_cc = ["equipo.bi@ceven.com"]
```

**Dominio de usuarios**

- `Modules/PasswordOperations.py`, `create_user`: hardcodea `@ceven.com`.

Pasa a configuración:

```toml
[auth]
allowed_email_domains = ["ceven.com"]
```

La función queda en el core, parametrizada.

**Roles**

- `main.py`, `roles_ponder`.
- `AppPages/UserEdit.py`, `user_roles_types`.
- `AppPages/UserCreation.py`, opciones de rol.

Consolidar en configuración:

```toml
[roles]
Admin = 100
SuperUser = 90
Lead = 80
SectorHead = 75
Analist = 70
Back = 60
User = 1
```

**Cuentas de Mercado Libre**

- `Modules/MercadoLibreIntegration/config.py`:
  - `ACCOUNTS` hardcodea `HP` y `DMAKER`.
  - `DEFAULT_ACCOUNT = "HP"`.

Pasa al perfil:

```toml
[integrations.mercadolibre]
default_account = "HP"
accounts = { HP = ["HP_CLIENT_ID", "HP_CLIENT_SECRET", "HP_REFRESH_TOKEN"], DMAKER = ["DMAKER_CLIENT_ID", "DMAKER_CLIENT_SECRET", "DMAKER_REFRESH_TOKEN"] }
```

El cliente MELI queda en el core; las cuentas son del cliente.

**Servicios del supervisor**

- `admin/process_supervisor.py`:
  - `DEFAULT_CONFIG` hardcodea `Scrava`, `ScheduleService` y `Scravalink`.
  - `SERVICE_ALIASES` hardcodea nombres y comandos.

Pasa a `services.toml` del perfil. ScravaLink sigue siendo core; la declaración
del servicio es del deployment.

**Branding**

- `main.py`: `logo_path`, `page_title="Scrava"`, CSS.
- `Assets/Logos/*` de GFK, Context y Tesys.

Pasa a `config/scrava.toml` y a `assets/` del perfil. El core trae branding neutro.

### 6.7 Módulos completos que no son core

Van completos al perfil:

- `Modules/BoardOperations.py` — GFK, Context, Tesys, presupuesto, canales.
- `Modules/BudgetOperations/` — dominio de presupuesto/forecast.
- `Modules/PresupuestoTemporalDB.py` — SQLite de borradores de presupuesto.
- `Modules/Validatedata.py` — esquema de columnas de presupuesto.

## 7. Rutas y credenciales hardcodeadas

> **Nota histórica:** tabla del estado previo. Las rutas ya se movieron al core o
> al perfil; se conserva como evidencia de la deuda que motivó la Fase 2.5.

No son funciones de negocio, pero impiden separar los repos tal como está:

| Archivo | Hardcodeo |
|---|---|
| `Modules/DBConection.py` | `LoginDB/User Local.env` |
| `Modules/DBSourcesOperations.py` | `LoginDB/UserSources.env` |
| `Modules/DBIntermediateNetsuite.py` | `LoginDB/NetsuiteIntermediateDB.env` |
| `Modules/ComplexDBOperations/NetsuiteLinkOnServer.py` | `LoginDB/NetSuiteCredentials.env`, `LoginDB/NetsuiteLink.env` |
| `Modules/EmailOperations.py` | `LoginDB/MailLogin.env`, `Data/notifications.db`, `smtp.office365.com` |
| `Modules/SourceRecipeStore.py` | `Data/source_recipes.db` |
| `SchedulingOperations/Scheduler_Service.py` | `SchedulingOperations/scheduler.db`, `Operations/` |
| `AppPages/MainScheduler.py` | `Operations/`, `scheduler.db` |
| `AppPages/QueriesAdmin.py` | `Queries/EngineQueries` |
| `app_admin_cli.py` | `Queries/EngineQueries/Main` y `User` |

Todos deben resolverse desde `scrava_core.runtime` y `config/scrava.toml`. Si no, el core
instalado como paquete buscará `LoginDB/` y `Data/` dentro de `site-packages`.

## 8. Estructura objetivo de repositorios

### 8.1 Core público

```text
scrava-core/
├── pyproject.toml
├── scrava_core/
│   ├── app.py
│   ├── api.py
│   ├── runtime.py
│   ├── config.py
│   ├── cli.py
│   ├── auth/
│   ├── db/
│   ├── events/
│   ├── notifications/
│   ├── recipes/
│   ├── scheduler/
│   ├── supervisor/
│   ├── ui/
│   ├── pages/
│   ├── integrations/
│   │   ├── netsuite/
│   │   └── mercadolibre/
│   └── migrations/
├── examples/profile-hello/
├── docs/
└── tests/
```

### 8.2 Perfil Bench privado

```text
scrava-profile-bench/
├── main.py
├── pyproject.toml
├── scrava_profile/
│   ├── profile.py
│   ├── pages/
│   ├── modules/
│   ├── operations/
│   ├── queries/
│   └── assets/
├── config/
│   └── scrava.toml
├── LoginDB/
├── Data/
├── tests/
└── docs/
```

## 9. Contratos y mecanismos del core

### 9.1 Runtime y paths

- `config/scrava.toml` en la raíz del deployment.
- `SCRava_HOME` opcional; por defecto, la carpeta de `main.py`.
- `scrava_core.runtime` expone `app_root`, `credentials_dir`, `data_dir`,
  `logs_dir`, `queries_dir`, `engine_queries_dir`, `assets_dir`.
- Ningún módulo core usa `Path(__file__).parents[...]` para datos o credenciales.

### 9.2 Page registry

- `PAGE_CONFIG` v2:

```python
PAGE_CONFIG = {
    "id": "profile.presupuesto",
    "title": "Presupuesto",
    "visible": 1,
    "min_role": "SectorHead",
    "priority": 50,
    "group": "Finanzas",
}
```

- `id` obligatorio y único.
- Se mantiene `MinRolAccess` para compatibilidad durante la migración.
- Descubrimiento por paquetes (`pkgutil`), no por carpetas fijas.
- El core descubre páginas de:
  - `scrava_core.pages`
  - integraciones core habilitadas
  - paquetes declarados por el perfil
- Un perfil puede reemplazar una página core con `override = true`.
- El `session_state` usa `current_page_id`, no el título. Se mantiene un mapa de
  títulos legacy para no romper sesiones existentes.

### 9.3 Operation registry

- `OPERATION_CONFIG`:

```python
OPERATION_CONFIG = {
    "id": "profile.completo",
    "name": "Bench Completo",
    "description": "...",
    "timeout_minutes": 180,
    "singleton": True,
}
```

- El scheduler descubre operaciones por paquetes, no por `os.listdir`.
- `scheduler.db` migra de `script` (nombre de archivo) a `operation_id`, con
  compatibilidad para jobs viejos.
- Ejecución con `python -m scrava_core.cli run-operation <id>`.
- El CLI resuelve el módulo, configura el runtime y ejecuta `main()`.

### 9.4 DB y migraciones

- Conexiones nombradas en `config/connections.toml`:
  - `main`
  - `sources`
  - `intermediate`
  - `netsuite`
  - `netsuite_link`
- API objetivo (el gateway `scrava_core.api.db` todavía no está implementado; hoy
  se usa `ConnectionManager` + `load_connections` o el módulo del target):

```python
from scrava_core.api import db

df = db.read_df("main", "SELECT ...", params)
rows = db.select("sources", "SELECT ...", params)
db.execute("main", "UPDATE ...", params)
```

- SQL Server único backend de datos de negocio.
- Sin conexiones en tiempo de import.
- Migraciones core versionadas en `scrava_core/migrations/`.
- Migraciones del perfil en `profile/migrations/`, con `scope` separado.
- Tabla `schema_migrations(scope, version, applied_at)`.
- Baseline para bases existentes: detectar tablas y registrarlas sin recrearlas.

### 9.5 Auth y roles

- `AuthProvider` con implementación SQL Server.
- Tabla y columnas configurables: `Usuarios`, `userMail`, `PasswordHash`,
  `Usuario`, `RolUsuario`.
- `allowed_email_domains` en configuración.
- `allow_self_registration` configurable; por defecto `false`.
- Roles y `LevelAccess` en `config/scrava.toml`.
- `UserCreation`, `RoleManagmentPage`, `UserEdit` y `SelfUserManagment` usan el
  repositorio de auth, no SQL directo.

### 9.6 Tema y branding

- CSS del shell en `scrava_core/ui/theme.py`.
- Colores, logo, nombre y favicon desde `config/scrava.toml`.
- El core trae branding neutro; el perfil lo pisa.
- `.streamlit/config.toml` sigue en el deployment.

### 9.7 Notificaciones y email

- `EventBus`, `EventRegistry` y `NotificationRegistry` core.
- SMTP configurable: host, port, remitente, prefijo y TLS.
- Destinatarios por defecto y `always_cc` en configuración del perfil.
- Plantillas y eventos del perfil descubiertos desde sus paquetes.
- `notifications.db` con ruta configurable.

### 9.8 Supervisor

- Servicios declarados en `services.toml` del perfil.
- El core no importa módulos de negocio.
- ScravaLink se inicializa desde un hook core (`integrations.netsuite.startup`).
- Logs y estado con rutas configurables.

### 9.9 API pública y aislamiento

- `scrava_core.api` reexporta:
  - `config`, `runtime`, `db`, `auth`, `navigation`, `ui`, `events`,
    `notifications`, `registry`, `logging`.
- El perfil solo puede importar `scrava_core.api`.
- Un lint de imports (`import-linter`) verifica:
  - core no importa `scrava_profile_*`;
  - perfil no importa `scrava_core.*` salvo `scrava_core.api`.

## 10. Plan de migración por fases

### Fase 0 — Preparación y red de seguridad

- Crear rama de integración `refactor/core-profile` desde `develop`.
- Sacar `UnitTests/` del `.gitignore` y crear `tests/core` y `tests/profile`.
- Tests de humo:
  - importar todas las páginas y validar `PAGE_CONFIG` + `Show`;
  - detectar IDs duplicados;
  - importar todas las operaciones y validar `OPERATION_CONFIG` + `main`;
  - login, recetas, eventos y scheduler.
- Inventario de páginas, operaciones y jobs con rol mínimo y visibilidad.
- Congelar el esquema de `config/scrava.toml`.
- Tag `pre-core-split-2026-11`.

**Criterio de salida:** los tests corren en la branch y fallan si una página u
operación deja de cargar.

### Fase 1 — Runtime y contratos del core

- Crear `scrava_core/` dentro del repo actual.
- Implementar `runtime.py`, `config.py`, `navigation.py`, `theme.py` y `auth/`.
- `main.py` pasa a ser un wrapper de tres líneas.
- Page registry y operation registry con IDs estables.
- Motor DB con conexiones nombradas y migraciones.
- Auth provider SQL Server y roles configurables.
- Notificaciones/email configurables.
- Supervisor config-driven.
- Mover ScravaLink y MELI a `scrava_core/integrations/`.
- Mantener shims en las rutas viejas.

**Criterio de salida:** la app arranca igual, todas las páginas cargan y los jobs
viejos siguen ejecutándose.

### Fase 2 — Migrar el perfil Bench

Orden, de menor a mayor riesgo:

1. `ValidateStoreLink` → `publishing/marketplaces.py`.
2. Bloque Publishing de `DBConection` → `publishing/repository.py`.
3. Bloque Presupuesto de `DBSourcesOperations` → `budget/repository.py`.
4. `NetsuiteDataExtraction` → `netsuite_data/extraction.py`; dejar solo el
   cliente genérico en core.
5. Eliminar código muerto de `DBSourcesOperations` y `QueryConstructor`.
6. Mover hardcodeos a configuración: destinatarios, dominio, roles, cuentas MELI,
   branding y servicios.
7. Mover páginas, operaciones, SQL, assets y docs del cliente.
8. Borrar shims progresivamente.

**Criterio de salida:** el perfil no importa ningún módulo interno del core; solo
`scrava_core.api`.

### Fase 2.5 — Limpieza y orden del repositorio

Fase formal de cierre de la migración de Fase 2. Va **después** de L3 (NetSuite)
y L5 (Fuentes/Recetas): no se puede limpiar mientras quede código sin migrar en
las rutas legacy.

**Dependencia:** ejecutar solo cuando L3 NetSuite y L5 Sources/Recipes estén
validadas y la suite completa esté en verde. Antes de L3/L5 la suite completa
pasó con 246 tests; ese número es la línea base, no el criterio final.

**Tareas:**

1. (Hecho) Borrar las carpetas legacy: `AppPages/`, `DashboardPages/`,
   `SourceManagmentPages/`, `Modules/`, `Operations/`, `SchedulingOperations/`,
   `scrava_widgets/`, `admin/`, `Assets/`. Solo queda `Queries/` como runtime.
   No borrar una carpeta que todavía tenga código sin migrar: confirmarlo con
   `Docs/Arquitectura/mapa-dependencias-fase1.md` y con `grep`/`rg` de imports y
   referencias antes de eliminar.
2. (Hecho) `config/scrava.toml` es el default de
   `scrava_core.runtime.resolve_runtime` para que apunte a esa ruta.
3. Organizar la documentación en `docs/architecture/`, `docs/core/` y
   `docs/profile/` (o conservar `Docs/Arquitectura` durante la transición,
   documentando el mapeo).
4. Confirmar que el repo de perfil solo contiene `scrava_profile/`,
   `main.py`, `config/`, `tests/profile/`, `docs/`, `scripts/` y los directorios
   de runtime (`LoginDB/`, `Data/`, `.streamlit/`, `admin/logs/`).
5. Confirmar que el repo core solo contiene `scrava_core/`, `tests/core/`,
   `docs/`, `examples/`, `scripts/` y `pyproject.toml`.
6. Actualizar los imports y quitar los shims que la limpieza deje obsoletos;
   correr `pytest tests -q` y un smoke de `page_loader`
   (`len(discover_pages()) == 22`, o el conteo final esperado si cambió).

**Criterio de aceptación:**

- No quedan carpetas legacy con código fuente.
- El core no importa el perfil.
- El perfil no importa `scrava_core.*` salvo `scrava_core.api`.
- La suite completa pasa en verde.
- El perfil se instala y arranca en un venv limpio con el core pinneado por tag.

### Fase 3 — Empaquetar y separar repositorios

- `scrava_core/pyproject.toml` con entry points `scrava` y `scrava-admin`.
- `scrava_profile/pyproject.toml` con entry point:

```toml
[project.entry-points."scrava.profiles"]
bench = "scrava_profile:PROFILE"
```

- Crear repo público `scrava-core` con `scrava_core/`, docs core y tests.
- Tag `v0.14.0` (updated to `v0.15.0` after the optional update UI).
- En el repo actual, quitar la copia local del core y agregar la dependencia al tag.
- Validar en un venv limpio:

```bash
pip install -e .
streamlit run main.py
```

- Probar el ciclo de actualización: publicar `v0.14.1`, subir el pin y correr tests.
- Merge final a `develop` y luego a `main`.

### Fase 4 — Madurez open source

- Perfil de ejemplo público con una página y una operación.
- README del core en inglés + español.
- Guía de perfil, integraciones, migraciones y actualización.
- CI: pytest, ruff, import-linter, secret scanning y build de wheel.
- `docker-compose.dev.yml` con SQL Server para contributors.
- Política de compatibilidad SemVer y deprecaciones.
- `CONTRIBUTING`, `CODE_OF_CONDUCT`, `SECURITY` y plantillas de issues/PRs.

## 11. Estrategia de branch, pruebas y merge

- Rama de integración: `refactor/core-profile`, desde `develop`.
- Sub-ramas por fase, con PR a la rama de integración:
  - `refactor/00-guardrails`
  - `refactor/01-core-runtime`
  - `refactor/02-registries`
  - `refactor/03-db-auth`
  - `refactor/04-scravalink-core`
  - `refactor/05-profile-bench`
  - `refactor/06-split-repos`
- Validación en staging con copia de la base.
- PR final de `refactor/core-profile` a `develop`; después `develop` → `main`.
- Tag `pre-core-split-2026-11` antes de empezar.
- Rollback: revertir el merge; las migraciones deben ser aditivas e idempotentes.

### Pruebas

- Unitarias: sin DB, con `pyodbc` mockeado.
- Contrato: page registry, operation registry, versiones, imports.
- Smoke: importar todas las páginas y operaciones.
- Integración: SQL Server de test, marcadas con `@pytest.mark.integration`.
- Staging: login, menú por rol, páginas críticas, scheduler, ScravaLink,
  recetas, notificaciones y Presupuesto/Forecast.
- Test de pureza del core: falla si aparece `Presupuesto`,
  `ProductPublication`, `Category_links`, `Rubro`, `Marca`,
  `equipo.bi@ceven.com`, `HP`, `DMAKER` o `RebatesQueries` dentro de
  `scrava_core/`.

## 12. Estrategia de separación de repositorios

Recomendación:

1. El repo actual `Scrava` queda como **perfil privado** (`scrava-profile-bench`),
   conservando su historia y el código del cliente.
2. Se crea un repo público nuevo `scrava-core` con historia limpia desde la
   extracción. No se publica la historia de Bench.
3. El perfil depende del core por tag:

```toml
dependencies = ["scrava-core @ git+https://github.com/dantejvar28/Scrava@v0.15.0"]
```

4. Para servidores sin internet, se adjunta el wheel
   `scrava_core-0.14.0-py3-none-any.whl` al release y se vendoriza en el perfil.
5. Si se quiere preservar historia del core, se puede hacer con `git filter-repo`
   sobre un clon, pero no es recomendable para la primera extracción.

## 13. Estrategia de actualización del core

- SemVer para `scrava-core`.
- El perfil declara `core_version = ">=0.14,<1.0"` y luego `>=1.0,<2.0`.
- El core valida la versión del perfil al arrancar.
- Cambios de contrato (`PAGE_CONFIG`, `OPERATION_CONFIG`, `scrava_core.api`) solo
  en major.
- Migraciones de core y perfil separadas por `scope`.
- Actualización típica: subir pin, correr migraciones, tests de contrato y smoke
  test de páginas críticas.
- Rollback: volver el pin a la versión anterior.
- Regla de gobernanza: si un cliente necesita un cambio en el core, se implementa
  como feature genérica o hook upstream; no se parchea el core en el repo del
  cliente.

## 14. Criterios de aceptación antes de pasar a `main`

- Inventario de páginas y accesos por rol idéntico al actual.
- Todas las páginas importan y renderizan.
- Todos los jobs del scheduler aparecen, migran y ejecutan.
- ScravaLink sincroniza una tabla de prueba y mantiene correspondencia.
- Recetas de ingesta funcionan.
- Login, alta de usuario, cambio de contraseña y roles funcionan.
- Presupuesto/Forecast abre, edita, guarda y exporta.
- Operaciones Bench corren en dry-run o contra base de test.
- El core se instala en un venv limpio y arranca con el perfil de ejemplo.
- El perfil se instala en un venv limpio usando el core por tag y arranca.
- No hay secretos ni datos de clientes en el repo core.
- Tests de core y perfil pasan.
- Tiempo de arranque y descubrimiento de páginas no empeora de forma perceptible.

## 15. Riesgos y mitigaciones

| Riesgo | Mitigación |
|---|---|
| `Presupuesto.py` (~4.640 líneas) es el archivo más acoplado | Moverlo al final, con tests de regresión y staging |
| `Board.py` importa `main` | Eliminar el ciclo en Fase 1 con `navigation.py` |
| El scheduler guarda nombres de archivo | Migrar a `operation_id` con compatibilidad legacy |
| La navegación usa títulos | Migrar a `page_id` con mapa de títulos legacy |
| `UnitTests/` está ignorado | Versionar tests desde Fase 0 |
| `QueryConstructor` referencia Rebates y `cwd` | Eliminar código muerto |
| `DBSourcesOperations` se conecta al importar | Quitar efectos colaterales y usar runtime config |
| Nombres de `.env` inconsistentes | Normalizar en `connections.toml` |
| Sin SQLite de demo, el onboarding depende de SQL Server | Docker Compose y tests mockeados |
| El core instalado busca datos en `site-packages` | Resolver todo con `scrava_core.runtime` |
| ScravaLink requiere credenciales NetSuite | Activación por configuración y mensaje claro si falta |

## 16. Decisiones pendientes

1. Confirmar que el repo actual queda como perfil privado y que el core nace como
   repo público nuevo con historia limpia.
2. Confirmar Mercado Libre como integración core opcional, no repo separado.
3. Confirmar que los SQLite auxiliares actuales siguen como están en esta
   migración.
4. Definir nombres definitivos de repositorios y paquetes.
5. Definir idioma de la documentación pública del core.

## 17. Anexo: orden de movimiento recomendado

1. `ValidateStoreLink` → `publishing/marketplaces.py`.
2. Bloque Publishing de `DBConection` → `publishing/repository.py`.
3. Bloque Presupuesto de `DBSourcesOperations` → `budget/repository.py`.
4. `NetsuiteDataExtraction` → `netsuite_data/extraction.py`.
5. Eliminar código muerto de `DBSourcesOperations` y `QueryConstructor`.
6. Mover hardcodeos a configuración.
7. Mover páginas, operaciones, SQL, assets y docs del cliente.
8. Empaquetar y separar repositorios.
9. Validar en staging y merge a `develop`/`main`.

## 18. Organización final del repositorio y Fase 2.5 (limpieza)

Los dos compartimentos de código ya son `scrava_core/` y
`scrava_profile/`. No se agrega un directorio envolvente `core/` +
`custom/` por encima de los paquetes Python: solo agregaría un nivel de
indirección, complicaría los imports, el descubrimiento de páginas y el
empaquetado (`pyproject.toml` tendría que declarar `packages = ["core.scrava_core"]`
y el `sys.path` del deployment cambiaría sin beneficio). Las carpetas `core/` y
`custom/` son una categoría mental, no una capa del filesystem.

Este es el destino de la Fase 2.5 formal (section 10); aquí solo se documentan
los árboles y el porqué.

### 18.1 Árbol final del repo de perfil

```text
scrava-profile-bench/
├── main.py
├── pyproject.toml
├── scrava_profile/
│   ├── pages/
│   ├── modules/
│   ├── operations/
│   ├── queries/
│   ├── assets/
│   └── profile.py
├── config/scrava.toml
├── tests/profile/
├── docs/
├── LoginDB/ (ignored)
├── Data/ (ignored)
└── scripts/
```

### 18.2 Árbol final del repo core

```text
scrava-core/
├── pyproject.toml
├── scrava_core/
│   ├── app.py
│   ├── api.py
│   ├── runtime.py
│   ├── config.py
│   ├── auth/
│   ├── db/
│   ├── events/
│   ├── notifications/
│   ├── recipes/
│   ├── scheduler/
│   ├── supervisor/
│   ├── ui/
│   ├── pages/
│   ├── integrations/
│   └── migrations/
├── examples/profile-hello/
├── tests/core/
├── docs/
└── scripts/
```

### 18.3 Carpetas legacy

Las carpetas tradicionales (`AppPages/`, `DashboardPages/`,
`SourceManagmentPages/`, `Modules/`, `Operations/`, `SchedulingOperations/`,
`scrava_widgets/`, `admin/` y `Assets/`) eran **legacy** y ya fueron eliminadas.
No se recrean: todo código nuevo va a `scrava_core/` o a
`scrava_profile/`.

### 18.4 Runtime y deployment

`LoginDB/`, `Data/`, `.streamlit/` y `admin/logs/` son estado de ejecución y
deployment, no core ni custom. Quedan en el repo de perfil, ignorados por git,
y se resuelven siempre vía `scrava_core.runtime`.

### 18.5 Organización de la documentación

- `docs/architecture/` — plan de separación, mapa de dependencias y este
  documento de organización.
- `docs/core/` — contratos, API pública y guías del framework.
- `docs/profile/` — páginas, operaciones, integraciones y configuración del
  cliente Bench.

Durante la transición se puede mantener `Docs/Arquitectura/` como está y migrar
después.

### 18.6 Relación con Fase 2.5

La ejecución del orden se define en
[Fase 2.5 — Limpieza y orden del repositorio](#fase-25--limpieza-y-orden-del-repositorio)
(section 10). Esta sección solo fija el destino; el checklist operativo, la
dependencia de L3/L5 y los criterios de aceptación viven en la fase formal.

### 18.7 Alternativa descartada: monorepo

Un layout monorepo (`packages/scrava_core`, `packages/scrava_profile`,
`apps/bench`) **no se recomienda**: el objetivo son dos repositorios separados
con ciclos de vida y visibilidad distintos (core público, perfil privado). Un
monorepo obligaría a mover los paquetes otra vez al separar los repos y a
mantener tooling de workspaces que no se necesita.
