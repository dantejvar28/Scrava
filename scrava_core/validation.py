"""Generic tabular validation helpers (legacy API).

This is the core replacement for the old ``Modules/Validations.py``: SQL Server
type mapping, ``validate_csv`` for uploaded files and ``is_valid_table_name``.
It contains no client domain rules.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

__all__ = [
    "SQL_TO_PANDAS",
    "derecha",
    "is_valid_table_name",
    "validate_csv",
]

# Mapeo de tipos SQL Server -> tipos de pandas/numpy
SQL_TO_PANDAS = {
    "INT": np.int64,
    "BIGINT": np.int64,
    "SMALLINT": np.int64,
    "TINYINT": np.int64,
    "DECIMAL": np.float64,
    "NUMERIC": np.float64,
    "FLOAT": np.float64,
    "REAL": np.float32,
    "BIT": bool,
    "NVARCHAR": str,
    "VARCHAR": str,
    "CHAR": str,
    "TEXT": str,
    "DATE": "datetime64[ns]",
    "DATETIME": "datetime64[ns]",
    "DATETIME2": "datetime64[ns]",
    "SMALLDATETIME": "datetime64[ns]",
    "TIME": "datetime64[ns]",
}


def derecha(texto, num_caracteres):
    return texto[-num_caracteres:]

# ValidateStoreLink y el diccionario de marketplaces viven ahora en el perfil:
# scrava_profile/modules/publishing/marketplaces.py

def is_valid_table_name(name:str):
    import re
    # Verifica que el nombre comience con una letra y contenga solo letras, números y guiones bajos
    return bool(re.match(r'^[A-Za-z][A-Za-z0-9_]*$', name))

def validate_csv(df_csv: pd.DataFrame, expected_schema: dict, nullable_schema: dict):
    """
    Valida que un DataFrame de CSV coincida con un esquema esperado y respete la nullabilidad.
    
    Parameters:
        df_csv (pd.DataFrame): Datos del CSV
        expected_schema (dict): {columna: tipo_sqlserver}
        nullable_schema (dict): {columna: True si permite NULL, False si NO}
    
    Returns:
        dict con resultados: columnas faltantes, columnas extra, errores de tipo, errores de nulls
    """
    internal_cols = ["systemID"]

    # Filtrar de expected_schema y nullable_schema
    expected_schema = {k: v for k, v in expected_schema.items() if k not in internal_cols}
    nullable_schema = {k: v for k, v in nullable_schema.items() if k not in internal_cols}
    
    results = {
        "missing_columns": [],
        "extra_columns": [],
        "type_errors": {},
        "null_errors": {}
    }
    
    # --- Validar columnas ---
    csv_columns = set(df_csv.columns)
    expected_columns = set(expected_schema.keys())
    results["missing_columns"] = list(expected_columns - csv_columns)
    results["extra_columns"] = list(csv_columns - expected_columns)
    
    # --- Validar tipos y nulls ---
    for col, sql_type in expected_schema.items():
        if col not in df_csv.columns:
            continue  # ya lo reportamos como faltante
        
        expected_dtype = SQL_TO_PANDAS.get(sql_type.upper(), None)
        if expected_dtype is None:
            results["type_errors"][col] = f"Tipo {sql_type} no mapeado"
            continue
        
        # Validar nulls si la columna es NOT NULL
        if not nullable_schema.get(col, True):  # False significa NO permite null
            if df_csv[col].isna().any() or (df_csv[col] == "").any():
                results["null_errors"][col] = "Columna no permite valores vacíos"
        
        # Validar tipo
        try:
            if "datetime64" in str(expected_dtype):
                pd.to_datetime(df_csv[col], errors="raise")
            elif expected_dtype == str:
                df_csv[col].astype(str)
            else:
                df_csv[col].astype(expected_dtype)
        except Exception as e:
            results["type_errors"][col] = f"Error de conversión a {sql_type}: {e}"
    
    return results