import streamlit as st
import pandas as pd
import scrava_core.db.sources as dbs
import scrava_core.validation as val

PAGE_CONFIG={
    "id": "core.sources",
    "title": "Fuentes de Datos",
    "visible": 1,
    "MinRolAccess": 100,
    "priority": 4
}


def Show():
    
    dataSources = dbs.list_tables_with_columns()

    tablas_ocultas = {"SystemRegister", "sysdiagrams"}
    dataSources = {t: c for t, c in dataSources.items() if t not in tablas_ocultas}
    # Crear DataFrame con una fila por columna, incluyendo tabla, columna, tipo de dato y nullabilidad
    df_sources = pd.DataFrame([
        {
            "Nombre de Tabla": table,
            "Nombre de Columna": col_name,
            "Tipo de Dato": col_type,
            "Permite Nulos": "✔️ Sí" if is_nullable == "YES" else "❌ No"
        }
        for table, columns in dataSources.items()
        for col_name, col_type, is_nullable in columns
    ])
    
    #if dataSources:
        #print(dataSources)
    
    st.title("Fuentes de Datos BI")
    
    search_text = st.text_input(
        "Buscar Fuente de Datos",
        key="search_source",
        placeholder="Ingresa el nombre de la fuente de datos"
    )
    if search_text:
        search_text = search_text.lower()
        mask = df_sources['Nombre de Tabla'].str.lower().str.contains(search_text)
        df_sources = df_sources[mask]
    
    col1, col2 = st.columns(2)
    with col1:
        if st.button("➕ Agregar Nueva Fuente de Datos"):
            st.session_state.current_page = "Nueva Fuente de Datos"
            st.rerun()
    with col2:
        if st.button("🔄 Refrescar Lista"):
            st.rerun()
    
    # Agrupar por tabla para mostrar en el expander
    grouped = df_sources.groupby("Nombre de Tabla")
    for table_name, group in grouped:
        #print(f"table_name: {table_name}")
        row_expander = st.expander(f"📁 {table_name} ({len(group)} columnas)")
        with row_expander:
            for _, col_row in group.iterrows():
                st.write(
                    f"- {col_row['Nombre de Columna']} "
                    f"({col_row['Tipo de Dato']}) "
                    f"[Vacíos: {col_row['Permite Nulos']}]"
                )
            button_key = f"view_{table_name.replace(' ', '_')}"
            if st.button("Ver Fuente", key=button_key):
                st.session_state['table_data'] = str(table_name)
                st.session_state['current_page'] = "Ver Tabla"
                #print("Se va a vista")
                st.rerun()
        
                
    