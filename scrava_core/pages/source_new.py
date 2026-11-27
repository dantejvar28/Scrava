import streamlit as st
import pandas as pd
import scrava_core.db.sources as dbs
import scrava_core.validation as val
from scrava_core.ui.widgets import ConfirmDialog, LoadingSpinner

PAGE_CONFIG={
    "id": "core.source_new",
    "title": "Nueva Fuente de Datos",
    "visible": 0,
    "MinRolAccess": 60
}

def Show():
    def MakeDataDictionary():
        columns_def = {}
        primary_key = None
        for fila in st.session_state.filas:
            seen_names=set()
            col_name = fila["Nombre de Columna"].strip()
            col_name = col_name.replace(" ", "_")
            
            if not val.is_valid_table_name(col_name):
                st.error(f"El nombre de la columna '{col_name}' no es válido.")
                return None, None
            
            if col_name in seen_names:
                st.error(f"El nombre de la columna '{col_name}' está duplicado. Cada columna debe tener un nombre único.")
                return None, None
            data_type = fila["Tipo de Dato"]
            admite_vacio = fila["Admite Vacío"]
            is_pk = fila.get("Clave Primaria", False)

            if not col_name:
                continue

            if data_type == "Texto":
                sql_type = "NVARCHAR(255)"
                nullability = "NULL" if admite_vacio == "Admite Vacío" else "NOT NULL"
                pk_sql = " PRIMARY KEY" if is_pk else ""
            elif data_type == "Número":
                sql_type = "DECIMAL(38,6)"
                nullability = "NULL" if admite_vacio == "Admite Vacío" else "NOT NULL"
                pk_sql = " PRIMARY KEY" if is_pk else ""
            elif data_type == "Fecha":
                sql_type = "DATETIME"
                nullability = "NULL" if admite_vacio == "Admite Vacío" else "NOT NULL"
                pk_sql = " PRIMARY KEY" if is_pk else ""
            elif data_type == "Booleano":
                sql_type = "BIT"
                nullability = "NULL" if admite_vacio == "Admite Vacío" else "NOT NULL"
                pk_sql = " PRIMARY KEY" if is_pk else ""
            elif data_type == "Autoincremental":
                sql_type = "INT IDENTITY(1,1)"
                nullability = "NOT NULL"
                pk_sql = " PRIMARY KEY"
                is_pk = True
            else:
                sql_type = "NVARCHAR(255)"
                nullability = "NULL" if admite_vacio == "Admite Vacío" else "NOT NULL"
                pk_sql = " PRIMARY KEY" if is_pk else ""

            columns_def[col_name] = f"{sql_type} {nullability}{pk_sql}"

            if is_pk:
                primary_key = col_name

        return columns_def, primary_key


        
    def create_table():
        if not val.is_valid_table_name(table_name):
            st.error("El nombre de la tabla no es válido. Debe comenzar con una letra y contener solo letras, números y guiones bajos.")
            return
        if not st.session_state.filas:
            st.error("Agrega al menos una columna para crear la tabla.")
            return

        columns_def, pk_col = MakeDataDictionary()
        
        # ⚠️ Validación: debe haber exactamente UNA PK
        pk_count = sum(1 for f in st.session_state.filas if f.get("Clave Primaria"))
        if pk_count == 0:
            st.error("Debes seleccionar al menos una columna como Clave Primaria (PK).")
            return
        elif pk_count > 1:
            st.error("Solo se permite una columna como Clave Primaria (PK).")
            return

        if not columns_def:
            st.error("Asegúrate de que todas las columnas tengan nombres válidos.")
            return

        with LoadingSpinner("Creando tabla en la fuente de datos...", overlay=True):
            creada = dbs.new_source_creation(table_name, columns_def)
        if creada:
            st.success(f"Tabla '{table_name}' creada exitosamente.")
            st.session_state.filas = []  # Limpiar filas después de crear
            st.session_state.pk_index = None
        else:
            st.error("Error al crear la tabla. Revisa los datos e intenta nuevamente. (Recordá que la PK NO DEBE ADMITIR VACIOS)")
           
    if "filas" not in st.session_state:
        st.session_state.filas = []
    if "pk_index" not in st.session_state:
        st.session_state.pk_index = None
        
    def agregar_fila():
        st.session_state.filas.append({"Nombre de Columna": "", "Tipo de Dato": "", "Admite Vacío":"", "Clave Primaria": False})

    st.title("Agregar Nueva Fuente de Datos")
    table_name = st.text_input("Nombre de la Tabla")

    tipo_dato_options = ["Texto", "Número", "Fecha", "Booleano", "Autoincremental"]
    admiteNull = ["Admite Vacío","No Admite Vacío"]

    for i, fila in enumerate(st.session_state.filas):
        col1, col2, col3, col4, col5 = st.columns([2, 1, 1, 1, 1])

        with col1:
            st.session_state.filas[i]["Nombre de Columna"] = st.text_input(
                f"Nombre de Columna {i+1}", 
                fila["Nombre de Columna"], 
                key=f"col_name_{i}"
            )

        with col2:
            tipo_actual = fila["Tipo de Dato"]
            st.session_state.filas[i]["Tipo de Dato"] = st.selectbox(
                f"Tipo de Dato {i+1}", 
                tipo_dato_options, 
                index=tipo_dato_options.index(tipo_actual) if tipo_actual in tipo_dato_options else 0, 
                key=f"data_type_{i}"
            )
        is_autoincremental = st.session_state.filas[i]["Tipo de Dato"] == "Autoincremental"
        # Si esta columna es Autoincremental
        if is_autoincremental:
            # Forzar PK y resetear otros PK
            st.session_state.pk_index = i
            for j, f in enumerate(st.session_state.filas):
                f["Clave Primaria"] = (j == i)
            st.session_state.filas[i]["Admite Vacío"] = "No Admite Vacío"

            with col3:
                st.write("⚡ PK & AI")
            with col4:
                st.write("No admite NULL")
        else:
            has_autoincremental=any(f["Tipo de Dato"] == "Autoincremental" for f in st.session_state.filas)
            with col3:
                st.session_state.filas[i]["Admite Vacío"] = st.selectbox(
                    f"Admite Vacío {i+1}",
                    admiteNull,
                    index=admiteNull.index(fila["Admite Vacío"]) if fila["Admite Vacío"] in admiteNull else 0,
                    key=f"admite_null_{i}"
                )

            with col4:
                def set_pk(idx=i):
                    # Solo permitir PK si no hay Autoincremental en la tabla
                    if not has_autoincremental:
                        st.session_state.pk_index = idx
                        for j, f in enumerate(st.session_state.filas):
                            f["Clave Primaria"] = (j == idx)

                has_autoincremental = any(f["Tipo de Dato"] == "Autoincremental" for f in st.session_state.filas)

                st.session_state.filas[i]["Clave Primaria"] = st.checkbox(
                    "PK",
                    value=(st.session_state.pk_index == i),
                    key=f"pk_{i}",
                    on_change=set_pk,
                    disabled=has_autoincremental  # 👈 se deshabilita si existe un autoincremental
                )
                            
        with col5:
            st.button("❌", key=f"delete_{i}", on_click=lambda idx=i: st.session_state.filas.pop(idx))



    st.button("Agregar Columna", on_click=agregar_fila)

    create_confirm = ConfirmDialog(
        "Crear tabla",
        (
            f"Se creará la tabla '{table_name}' en la fuente de datos. "
            "Esta operación no se puede deshacer."
        ),
        key="new_source_create_table",
        yes_text="Sí, crear tabla",
        no_text="Cancelar",
    )

    if st.button("Crear Tabla"):
        create_confirm.open()

    if create_confirm.show():
        create_table()
    
    if st.button("⬅️ Volver a Lista de Fuentes"):
        st.session_state["current_page"] = "Fuentes de Datos"
        st.rerun()

    st.write("📋 Datos actuales:", st.session_state.filas)
