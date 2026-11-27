import streamlit as st
import pandas as pd
import scrava_core.db.sources as dbs
import scrava_core.validation as val
import scrava_core.notifications.email as mail
import scrava_core.recipes.store as recipe_store
import scrava_core.recipes.transform as transform
import hashlib
import io
import json
import traceback
import uuid
from datetime import datetime
import time
from scrava_core.ui.widgets import ConfirmDialog, DataTable, LoadingSpinner


PAGE_CONFIG={
    "id": "core.source_check",
    "title": "Ver Tabla",
    "visible": 0,
    "MinRolAccess": 100
}

def dataframe_to_excel_bytes(df: pd.DataFrame) -> bytes:
    buffer=io.BytesIO()
    with pd.ExcelWriter(buffer, engine='openpyxl') as writer:
        df.to_excel(writer, index=False, sheet_name='Datos')
    buffer.seek(0)
    return buffer.getvalue()


def _render_recipe_result_download(
    result: pd.DataFrame,
    signature: str,
    table_name: str,
    version: int,
) -> None:
    """Prepara y descarga el DataFrame transformado, antes de validar/insertar."""
    bytes_key = f"recipe_excel_bytes_{table_name}"
    signature_key = f"recipe_excel_signature_{table_name}"

    with st.container(border=True):
        st.markdown("**Descargar resultado convertido**")
        st.caption(
            f"{len(result)} filas · {len(result.columns)} columnas. "
            "El Excel contiene solo la hoja 'Datos'."
        )

        with st.expander("Ver columnas y tipos del resultado", expanded=False):
            schema = pd.DataFrame(
                {
                    "Columna": [str(column) for column in result.columns],
                    "Tipo": [str(dtype) for dtype in result.dtypes],
                }
            )
            st.dataframe(schema, hide_index=True, width="stretch")

        if st.session_state.get(signature_key) != signature:
            st.session_state.pop(bytes_key, None)
            st.session_state.pop(signature_key, None)

        data = st.session_state.get(bytes_key)
        if data is None:
            if st.button(
                "Preparar Excel para descargar",
                key=f"recipe_excel_prepare_{table_name}",
            ):
                with LoadingSpinner("Generando Excel...", overlay=True):
                    try:
                        st.session_state[bytes_key] = dataframe_to_excel_bytes(
                            result
                        )
                        st.session_state[signature_key] = signature
                    except Exception as exc:  # noqa: BLE001
                        st.error(f"No se pudo generar el Excel: {exc}")
                        return
                st.rerun()
        else:
            st.download_button(
                label="Descargar Excel",
                data=data,
                file_name=(
                    f"{table_name}_convertido_v{version}_"
                    f"{datetime.now():%Y%m%d_%H%M}.xlsx"
                ),
                mime=(
                    "application/vnd.openxmlformats-officedocument."
                    "spreadsheetml.sheet"
                ),
                key=f"recipe_excel_download_{table_name}",
            )


def _open_recipe_page(table_name: str) -> None:
    st.session_state["recipe_target_table"] = table_name
    st.session_state["current_page"] = "Receta de Fuente"
    st.rerun()


def _recipe_schema(schema_dict: dict, table_name: str) -> list:
    """Esquema destino sin columnas internas ni autoincrementales declaradas."""
    result = []
    for name, column_type, nullable in schema_dict.get(table_name, []):
        if str(name).lower() == "systemid":
            continue
        if "IDENTITY" in str(column_type).upper():
            continue
        result.append((name, column_type, nullable))
    return result


def _recipe_effective_schema(
    schema_dict: dict,
    table_name: str,
    autoincrement_cols: list,
) -> list:
    """Esquema real de la tabla, sin columnas internas ni autoincrementales."""
    skipped = {"systemid"}
    skipped.update(str(col).lower() for col in autoincrement_cols or [])
    return [
        column
        for column in _recipe_schema(schema_dict, table_name)
        if str(column[0]).lower() not in skipped
    ]


def _recipe_file_extensions(config: dict) -> list:
    """Extensiones aceptadas según la entrada configurada en la receta v2."""
    input_config = config.get("input")
    candidates = []

    if isinstance(input_config, str):
        candidates.append(input_config)
    elif isinstance(input_config, dict):
        for key in (
            "extensions",
            "extension",
            "file_extension",
            "file_types",
            "file_type",
            "format",
            "type",
        ):
            value = input_config.get(key)
            if not value:
                continue
            if isinstance(value, (list, tuple, set)):
                candidates.extend(value)
            else:
                candidates.append(value)

    extensions = []
    for candidate in candidates:
        value = str(candidate).strip().lower().lstrip(".")
        if value in {"xlsx", "excel", "xls"}:
            value = "xlsx"
        elif value == "csv":
            value = "csv"
        else:
            continue
        if value not in extensions:
            extensions.append(value)

    return extensions or ["xlsx", "csv"]


def _apply_saved_recipe(raw_bytes: bytes, recipe: dict, variables: dict):
    run_recipe = getattr(transform, "run_recipe", None)
    if not callable(run_recipe):
        raise transform.RecipeError(
            "El motor de recetas v2 no está disponible en esta instalación."
        )

    result = run_recipe(
        raw_bytes,
        recipe,
        variables,
        data_provider=dbs.read_lookup_table,
    )
    if not isinstance(result, pd.DataFrame):
        raise transform.RecipeError("La receta no devolvió un DataFrame.")
    return result


def _variable_default(variable: dict):
    if "value" in variable:
        return variable.get("value")
    return variable.get("default")


def _is_blank(value) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, tuple, set, dict)):
        return not value
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def _as_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "si", "sí", "on"}
    return bool(value)


def _as_date(value):
    if value in (None, ""):
        return None
    parsed = pd.to_datetime(value, errors="coerce")
    if pd.isna(parsed):
        return None
    return parsed.date()


def _render_recipe_variables(variables: list, key_prefix: str):
    """Pide en cada carga las variables con mode='prompt' de la receta v2."""
    values = {}
    missing = []
    if not variables:
        return values, missing

    with st.container(border=True):
        st.markdown("**Parámetros de la carga**")
        for variable in variables:
            name = variable.get("name")
            if not name:
                continue

            kind = str(variable.get("type") or "text").strip().lower()
            default = _variable_default(variable)
            mode = str(variable.get("mode") or "").strip().lower()
            label = variable.get("label") or name
            required = bool(variable.get("required"))
            key = f"{key_prefix}_{name}"

            if mode != "prompt":
                values[name] = default
                if required and _is_blank(default):
                    missing.append(label)
                continue

            if kind in {"number", "integer", "int", "float", "decimal"}:
                default_number = None
                if default not in (None, ""):
                    try:
                        default_number = float(default)
                    except (TypeError, ValueError):
                        default_number = None if required else 0.0
                elif not required:
                    default_number = 0.0

                value = st.number_input(
                    label,
                    value=default_number,
                    key=key,
                )
                if required and value is None:
                    missing.append(label)
                if value is not None and kind in {"integer", "int"}:
                    value = int(value)
                values[name] = value
            elif kind in {"date", "datetime"}:
                value = st.date_input(label, value=_as_date(default), key=key)
                values[name] = value
                if required and value is None:
                    missing.append(label)
            elif kind in {"boolean", "bool"}:
                values[name] = st.checkbox(label, value=_as_bool(default), key=key)
            elif kind in {"select", "choice", "enum"} and variable.get("options"):
                options = list(variable.get("options") or [])
                if not required:
                    options = [""] + [option for option in options if option != ""]
                index = 0
                if default in options:
                    index = options.index(default)
                values[name] = st.selectbox(label, options, index=index, key=key)
                if required and _is_blank(values[name]):
                    missing.append(label)
            else:
                text_value = "" if default is None else str(default)
                values[name] = st.text_input(label, value=text_value, key=key)
                if required and _is_blank(values[name]):
                    missing.append(label)

    return values, missing


def _show_recipe_upload(
    table_name: str,
    record: dict,
    schema_dict: dict,
    autoincrement_cols: list,
) -> None:
    schema = _recipe_effective_schema(schema_dict, table_name, autoincrement_cols)
    config = record["config"]
    mode_label = "pasos y mapeo"

    st.title(f"Datos de tabla: {table_name}")

    with st.container(border=True):
        st.markdown(f"**Receta activa v{record['version']}** · {mode_label}")
        st.caption(
            f"Creada por {record['created_by']} el {record['created_at']} · "
            f"última modificación por {record['updated_by']} el {record['updated_at']}"
        )
        if st.button("Editar receta", key=f"edit_recipe_{table_name}"):
            _open_recipe_page(table_name)

    with st.expander("Ver datos actuales"):
        total_rows = dbs.count_table_rows(table_name)
        current = dbs.select_data_page(table_name, 0, 100)
        st.caption(f"{total_rows} filas en la tabla. Mostrando las primeras 100.")
        if current is not None and not current.empty:
            DataTable(
                current,
                edition_enabled=False,
                num_rows="fixed",
                key=f"current_data_{table_name}",
            )
        else:
            st.info("La tabla todavía no tiene datos.")

    upload_version_key = f"recipe_upload_version_{table_name}"
    signature_key = f"recipe_upload_signature_{table_name}"
    result_key = f"recipe_upload_df_{table_name}"

    upload_version = st.session_state.get(upload_version_key, 0)
    variables, missing_variables = _render_recipe_variables(
        config.get("variables") or [],
        f"recipe_vars_{table_name}_{upload_version}",
    )

    uploaded_file = st.file_uploader(
        "Subí el archivo del proveedor",
        type=_recipe_file_extensions(config),
        key=f"recipe_upload_{table_name}_{upload_version}",
    )

    if uploaded_file is None:
        st.info("La receta se aplica automáticamente sobre el archivo que subas.")
        return

    if missing_variables:
        st.error(
            "Completá los parámetros obligatorios antes de procesar el archivo: "
            + ", ".join(missing_variables)
        )
        return

    raw_bytes = uploaded_file.getvalue()
    signature = hashlib.sha256(
        raw_bytes
        + json.dumps(config, sort_keys=True, default=str).encode("utf-8")
        + json.dumps(variables, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()

    result = None
    if st.session_state.get(signature_key) == signature:
        result = st.session_state.get(result_key)

    if result is None:
        with LoadingSpinner("Aplicando la receta al archivo...", overlay=True):
            try:
                result = _apply_saved_recipe(raw_bytes, config, variables)
            except Exception as exc:  # noqa: BLE001
                st.error(f"No se pudo aplicar la receta: {exc}")
                with st.expander("Detalle del error"):
                    st.text(traceback.format_exc())
                return
        st.session_state[signature_key] = signature
        st.session_state[result_key] = result

    st.success(f"Archivo transformado: {len(result)} filas listas para cargar.")
    DataTable(
        result.head(200),
        edition_enabled=False,
        num_rows="fixed",
        key=f"recipe_upload_preview_{table_name}",
    )

    _render_recipe_result_download(
        result,
        signature,
        table_name,
        record["version"],
    )

    expected_schema = {name: column_type for name, column_type, _ in schema}
    nullable_schema = {name: nullable == "YES" for name, _, nullable in schema}
    validation = val.validate_csv(result, expected_schema, nullable_schema)

    missing_cols = validation.get("missing_columns", [])
    extra_cols = validation.get("extra_columns", [])
    type_errors = validation.get("type_errors", [])
    null_errors = validation.get("null_errors", {})

    if missing_cols or extra_cols or type_errors or null_errors:
        st.error("❌ Errores en los datos transformados:")
        if missing_cols:
            st.write(f"- Columnas faltantes: {missing_cols}")
        if extra_cols:
            st.write(f"- Columnas extra: {extra_cols}")
        if type_errors:
            st.write(f"- Errores de tipo: {type_errors}")
        if null_errors:
            st.write(f"- Errores de nulos: {null_errors}")
        return

    confirm = ConfirmDialog(
        "Subir datos a la base de datos",
        (
            f"Se cargarán {len(result)} filas en la tabla '{table_name}' "
            f"usando la receta v{record['version']}. Esta operación no se puede deshacer."
        ),
        key=f"recipe_upload_confirm_{table_name}",
        yes_text="Sí, subir",
        no_text="Cancelar",
    )

    if st.button("⬆️ Subir datos a la base de datos", key=f"recipe_upload_btn_{table_name}"):
        confirm.open()

    if not confirm.show():
        return

    loading = LoadingSpinner("Insertando en base...", overlay=True, size="lg")
    insert_started = datetime.now()
    time.sleep(0.25)

    try:
        df_insert = result.copy()
        if "systemID" in df_insert.columns:
            df_insert.drop(columns=["systemID"], inplace=True)

        system_id = f"SYS{uuid.uuid4()}"
        dbs.insert_new_data_validated(
            df=df_insert,
            table_name=table_name,
            system_id=system_id,
            usuario=st.session_state.user_email,
            autoincrement_cols=autoincrement_cols,
            operation_file_name=uploaded_file.name,
        )
    except Exception as exc:  # noqa: BLE001
        message = (
            f"El usuario {st.session_state.user_email} intentó una subida de datos "
            f"el {datetime.now().date()} a las {datetime.now().strftime('%H:%M:%S')} "
            f"a la tabla {table_name} con receta v{record['version']} "
            f"y archivo {uploaded_file.name}, con error {exc}"
        )
        loading.update("Enviando notificación de error...")
        try:
            mail.send_to_default_recipients(
                f"Carga de datos en tabla {table_name}",
                message,
            )
        finally:
            loading.empty()
        st.error(f"❌ Error al subir datos: {exc}")
        st.text(traceback.format_exc())
        return

    message = (
        f"El usuario {st.session_state.user_email} realizó una subida de datos "
        f"el {datetime.now().date()} a las {datetime.now().strftime('%H:%M:%S')} "
        f"a la tabla {table_name} con receta v{record['version']} "
        f"y archivo {uploaded_file.name}, con carga exitosa"
    )
    loading.update("Enviando notificación...")
    try:
        mail.send_to_default_recipients(
            f"Carga de datos en tabla {table_name}",
            message,
        )
    finally:
        remaining = 1.0 - (datetime.now() - insert_started).total_seconds()
        if remaining > 0:
            time.sleep(remaining)
        loading.empty()

    st.success("✅ Datos subidos correctamente a la base de datos")
    st.session_state[upload_version_key] = upload_version + 1
    st.session_state.pop(signature_key, None)
    st.session_state.pop(result_key, None)
    st.session_state.pop(f"recipe_excel_bytes_{table_name}", None)
    st.session_state.pop(f"recipe_excel_signature_{table_name}", None)
    time.sleep(1.5)
    st.rerun()


def Show():
    table_name = st.session_state.get('table_data', None)
    if table_name is None:
        st.warning("No se seleccionó ninguna tabla.")
        return

    schema_dict = dbs.import_schema(table_name)
    autoincrement_cols = []
    if table_name in schema_dict:
        for col_name, col_type, _ in schema_dict[table_name]:
            # Buscar múltiples indicadores de columnas autoincrementales
            col_type_upper = col_type.upper()
            if ("IDENTITY" in col_type_upper or 
                "AUTO_INCREMENT" in col_type_upper or 
                "AUTOINCREMENT" in col_type_upper or
                "SERIAL" in col_type_upper):
                autoincrement_cols.append(col_name)

    recipe_record = recipe_store.get_recipe(table_name)
    if recipe_record is not None:
        _show_recipe_upload(table_name, recipe_record, schema_dict, autoincrement_cols)
        return

    rows_per_page = 1000
    total_rows=dbs.count_table_rows(table_name)
    total_pages=(total_rows - 1) // rows_per_page + 1
    if total_pages < 1:
        total_pages = 1 
    # -------------------------------
    # Inicializar estados de sesión
    # -------------------------------
    if 'uploaded_excel' not in st.session_state:
        st.session_state.uploaded_excel = None
    if 'uploaded_excel_name' not in st.session_state:
        st.session_state.uploaded_excel_name = None
    if 'excel_uploader_version' not in st.session_state:
        st.session_state.excel_uploader_version = 0
     
    # -------------------------------
    # Mostrar datos actuales de la tabla 
    # -------------------------------
    # -------------------------------
    # Control de página
    title_col, recipe_col = st.columns([4, 1])
    with title_col:
        st.title(f"Datos de tabla: {table_name}")
    with recipe_col:
        st.write("")
        if st.button("Configurar receta", key=f"configure_recipe_{table_name}"):
            _open_recipe_page(table_name)

    page = st.number_input(
        "Página:",
        min_value=1,
        max_value=total_pages,
        value=1,
        step=1
    )

    offset = (page - 1) * rows_per_page

    # Traer solo los datos de esa página desde SQL
    df_tabla = dbs.select_data_page(table_name, offset, rows_per_page)
    df_tabla_Headers = dbs.select_table_headers(table_name)

    if df_tabla is None or df_tabla.empty:
        st.warning("No se encontraron datos en la tabla.")
        st.dataframe(df_tabla_Headers)
    else:
        st.dataframe(df_tabla)
        st.caption(f"Mostrando filas {offset + 1:,} - {min(offset + rows_per_page, total_rows):,} de {total_rows:,}")

    # -------------------------------
    # Mostrar información sobre columnas autoincrementales
    # -------------------------------
    if autoincrement_cols:
        st.info(f"ℹ️ Las siguientes columnas son autoincrementales y NO deben incluirse en el Excel: {', '.join(autoincrement_cols)}")

    # -------------------------------
    # Botones de acción
    # -------------------------------
    col1, col2, col3 = st.columns(3)

    # Descargar Excel con headers (sin columnas autoincrementales)
    with col1:
        if df_tabla_Headers.columns.size > 0:
            # Normalizar nombres de columnas
            df_tabla_Headers.columns = df_tabla_Headers.columns.str.strip()
            
            internal_cols = ["systemID"]
            
            # Filtrar columnas autoincrementales
            autoincrement_cols_upper = [col.upper() for col in autoincrement_cols]
            cols_to_keep = [
                col for col in df_tabla_Headers.columns
                if col.upper() not in autoincrement_cols_upper
                and col.upper() not in [c.upper() for c in internal_cols]
            ]
            if cols_to_keep:
                # Crear DataFrame solo con las columnas permitidas
                df_headers_filtered = df_tabla_Headers[cols_to_keep]
                
                # Generar CSV filtrado (sin columnas autoincrementales)
                excel_bytes=dataframe_to_excel_bytes(df_headers_filtered)
                st.download_button(
                    label="Descargar Excel Modelo",
                    data=excel_bytes,
                    file_name=f"{table_name}_modelo.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                )
            else:
                st.warning("⚠️ Todas las columnas son autoincrementales. No hay modelo CSV disponible.")
        else:
            st.warning("No se encontraron columnas para generar el CSV.")

    # Exportar tabla completa
    with col3:
        csv_buffer_full = io.StringIO()
        if df_tabla is not None and not df_tabla.empty:
            df_tabla.to_csv(csv_buffer_full, index=False, sep=";", encoding='utf-8')
            csv_buffer_full.seek(0)
            st.download_button(
                label="Descargar tabla completa",
                data=csv_buffer_full.getvalue(),
                file_name=f"{table_name}_completo.csv",
                mime="text/csv",
                disabled=False  # botón activo
            )
        else:
            # Creamos un CSV vacío con solo headers si df_tabla_Headers existe
            if df_tabla_Headers is not None and not df_tabla_Headers.empty:
                df_tabla_Headers.to_csv(csv_buffer_full, index=False, sep=";")
            else:
                csv_buffer_full.write("")  # archivo vacío
            csv_buffer_full.seek(0)
            st.download_button(
                label="Descargar tabla completa",
                data=csv_buffer_full.getvalue(),
                file_name=f"{table_name}_completo.csv",
                mime="text/csv",
                disabled=True  # botón inactivo
            )

    # -------------------------------
    # Convertir tipos según el esquema esperado
    # -------------------------------
    def convert_types_for_sql(df: pd.DataFrame, schema_dict: dict, autoincrement_cols: list):
        """
        Convierte las columnas del dataframe según su tipo SQL, evitando autoincrementales.
        """
        autoincrement_cols_upper = [c.upper() for c in autoincrement_cols]

        for col_name, col_type, is_nullable in schema_dict.get(table_name, []):
            if col_name.upper() in autoincrement_cols_upper:
                continue  # ignorar autoincrementales

            if col_name not in df.columns:
                continue  # columna no presente en CSV

            col_type_upper = col_type.upper()
            # DECIMAL
            if "DECIMAL" in col_type_upper or "NUMERIC" in col_type_upper:
                # Convertir a float y reemplazar NaN por None si es nullable
                df[col_name] = df[col_name].apply(
                    lambda x: None if (pd.isna(x) and is_nullable.upper() == "YES") else float(x)
                )
            # INT
            elif "INT" in col_type_upper:
                df[col_name] = df[col_name].apply(
                    lambda x: None if (pd.isna(x) and is_nullable.upper() == "YES") else int(x)
                )
            # NVARCHAR / VARCHAR / CHAR
            elif "CHAR" in col_type_upper or "TEXT" in col_type_upper:
                df[col_name] = df[col_name].apply(lambda x: None if pd.isna(x) else str(x))
            # DATETIME / DATE / TIMESTAMP
            elif "DATE" in col_type_upper or "TIME" in col_type_upper:
                df[col_name] = pd.to_datetime(df[col_name], errors='raise', dayfirst=True)

        return df

    # -------------------------------
    # Mostrar uploader siempre
    # -------------------------------
    uploader_key=f"excel_uploader_{st.session_state.excel_uploader_version}"
    uploaded_file = st.file_uploader("📂 Subí el Excel aquí para cargar los datos", 
                                     type=["xlsx"])
    
    # Guardar archivo en sesión si se sube uno nuevo
    if uploaded_file is not None:
        st.session_state.uploaded_excel = uploaded_file
        st.session_state.uploaded_excel_name = uploaded_file.name

    # Recuperar Excel desde sesión
    excel_in_memory = st.session_state.get('uploaded_excel', None)

    
    if excel_in_memory is not None:
        try:
            raw_bytes= excel_in_memory.getvalue()

            # Si el archivo quedó vacío tras el rerun → resetear estado
            if not raw_bytes or raw_bytes.strip() == b"":
                st.warning("⚠️ El archivo Excel se perdió tras recargar la página. Por favor, volvé a subirlo.")
                st.session_state.uploaded_excel = None
                st.session_state.uploaded_excel_name = None
                return

            excel_loading = LoadingSpinner(
                "Leyendo el archivo Excel...",
                overlay=True,
                states=["Leyendo archivo", "Validando datos"],
            )
            forbidden_cols = []
            try:
                # Rebobinar para pandas
                df_excel=pd.read_excel(io.BytesIO(raw_bytes))
                df_excel.columns=[str(col).strip() for col in df_excel.columns]

                # -------------------------------
                # VALIDAR INMEDIATAMENTE:
                # No debe contener columnas autoincrementales
                # -------------------------------

                excel_columns_upper = [col.upper() for col in df_excel.columns]
                autoincrement_cols_upper = [col.upper() for col in autoincrement_cols]
                forbidden_cols = [col for col in df_excel.columns if col.upper() in autoincrement_cols_upper]

                if not forbidden_cols:
                    excel_loading.set_state("Validando datos", "Validando columnas y tipos del Excel...")

                    # -----------------------------------
                    # Convertir automáticamente columnas de fecha si el formato es D/M/A
                    # -----------------------------------
                    if table_name in schema_dict:
                        date_like_types = {"date", "datetime", "datetime2", "smalldatetime"}
                        for col_name, col_type, _ in schema_dict[table_name]:
                            if (
                                col_name in df_excel.columns
                                and any(t in col_type.lower() for t in date_like_types)
                            ):
                                try:
                                    # Intentar parseo estricto D/M/A
                                    df_excel[col_name] = pd.to_datetime(
                                        df_excel[col_name],
                                        format="%d/%m/%Y",
                                        errors="raise"
                                    )
                                except Exception:
                                    # Si no cumple el formato exacto, permitir otros formatos comunes
                                    df_excel[col_name] = pd.to_datetime(
                                        df_excel[col_name],
                                        dayfirst=True,
                                        errors="coerce"
                                    )

                    # -------------------------------
                    # Preparar esquema esperado (SIN columnas autoincrementales)
                    # -------------------------------
                    expected_schema = {}
                    nullable_schema = {}
                    if table_name in schema_dict:
                        for col_name, col_type, is_nullable in schema_dict[table_name]:
                            # Excluir completamente las columnas autoincrementales del esquema esperado
                            if col_name.upper() not in autoincrement_cols_upper:
                                expected_schema[col_name] = col_type
                                nullable_schema[col_name] = is_nullable == "YES"

                    # -------------------------------
                    # Validar Excel contra el esquema sin columnas autoincrementales
                    # -------------------------------
                    validation_result = val.validate_csv(df_excel, expected_schema, nullable_schema)
            finally:
                excel_loading.empty()

            if forbidden_cols:
                st.error(f"❌ ERROR: El Excel contiene columnas autoincrementales no permitidas: {', '.join(forbidden_cols)}")
                st.error("Por favor, elimina estas columnas del Excel y vuelve a subirlo.")
                st.session_state.uploaded_excel = None
                st.session_state.uploaded_excel_name = None
                return

            st.success("✅ Excel cargado correctamente")
            st.write("Verifica los datos ⬇️")

            st.dataframe(df_excel.head())
            missing_cols = validation_result.get('missing_columns', [])
            extra_cols = validation_result.get('extra_columns', [])
            type_errors = validation_result.get('type_errors', [])
            null_errors = validation_result.get('null_errors', {})

            # Mostrar resultados de validación
            with st.expander("🔍 Información de debugging"):
                st.json(validation_result)

            if not missing_cols and not extra_cols and not type_errors and not null_errors:
                # Insertar a SQL evitando duplicados
                # Si la PK es autoincremental, no se usa como unique_key
                upload_confirm = ConfirmDialog(
                    "Subir datos a la base de datos",
                    (
                        f"Se cargarán los datos del Excel en la tabla '{table_name}'. "
                        "Esta operación no se puede deshacer."
                    ),
                    key="check_source_data_upload",
                    yes_text="Sí, subir",
                    no_text="Cancelar",
                )

                if st.button("⬆️ Subir datos a la base de datos"):
                    upload_confirm.open()

                if upload_confirm.show():
                    upload_loading = LoadingSpinner(
                        "Preparando los datos para la carga...",
                        overlay=True,
                        states=["Preparando datos", "Insertando en base", "Notificando"],
                    )
                    upload_ok = False
                    try:
                        df_excel = convert_types_for_sql(df_excel, schema_dict, autoincrement_cols)
                        if "systemID" in df_excel.columns:
                            df_excel.drop(columns=["systemID"], inplace=True)

                        systemnewID= str(f"SYS{uuid.uuid4()}")
                        upload_loading.set_state("Insertando en base", "Insertando filas en la base de datos...")
                        dbs.insert_new_data_validated(
                            df=df_excel,
                            table_name=table_name,
                            system_id=systemnewID,
                            usuario=st.session_state.user_email,
                            autoincrement_cols=autoincrement_cols,
                            operation_file_name=st.session_state.get('uploaded_excel_name')
                        )

                        # Resetear Excel en sesión → esto elimina la tabla en el próximo render
                        st.session_state.uploaded_excel = None
                        st.session_state.uploaded_excel_name = None
                        st.session_state.excel_uploader_version += 1  # forzar reset del uploader

                        upload_loading.set_state("Notificando", "Enviando notificación por correo...")
                        message=(
                            f"El usuario {st.session_state.user_email} realizó una subida de datos "
                            f"el {datetime.now().date()} a las {datetime.now().strftime('%H:%M:%S')} "
                            f"con carga exitosa"
                        )

                        mail.send_to_default_recipients(f"Carga de datos en tabla {table_name}",message)
                        upload_ok = True

                    except Exception as e:
                        message=(
                            f"El usuario {st.session_state.user_email} Intentó una subida de datos "
                            f"el {datetime.now().date()} a las {datetime.now().strftime('%H:%M:%S')} "
                            f"Con error {e}"
                        )
                        mail.send_to_default_recipients(f"Carga de datos en tabla {table_name}",message)
                        st.error(f"❌ Error al subir datos: {e}")
                        st.text(traceback.format_exc())
                    finally:
                        upload_loading.empty()

                    if upload_ok:
                        st.success("✅ Datos subidos correctamente a la base de datos")
                        time.sleep(2)
                        st.rerun()
            else:
                st.error("❌ Errores en el Excel:")
                if missing_cols: st.write(f"- Columnas faltantes: {missing_cols}")
                if extra_cols: st.write(f"- Columnas extra: {extra_cols}")
                if type_errors: st.write(f"- Errores de tipo: {type_errors}")
                if null_errors: st.write(f"- Errores de nulos: {null_errors}")

        except Exception as e:
            st.error(f"Error al leer CSV: {e}")
            st.text(traceback.format_exc())
    else:
        st.info("👉 Subí un archivo Excel para continuar.")

