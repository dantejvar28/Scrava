"""Core contract for the generic validation helpers."""

from __future__ import annotations

import numpy as np
import pandas as pd

import scrava_core.validation as validation


def test_core_exposes_the_validation_helpers():
    for name in ("derecha", "is_valid_table_name", "validate_csv"):
        assert callable(getattr(validation, name)), name
        assert name in validation.__all__, name

    assert validation.SQL_TO_PANDAS["INT"] is np.int64


def test_derecha_returns_the_last_characters():
    assert validation.derecha("abcdef", 2) == "ef"
    assert validation.derecha("abc", 10) == "abc"


def test_is_valid_table_name_accepts_simple_identifiers():
    assert validation.is_valid_table_name("Products") is True
    assert validation.is_valid_table_name("Sales_2024") is True


def test_is_valid_table_name_rejects_unsafe_identifiers():
    assert validation.is_valid_table_name("2024Sales") is False
    assert validation.is_valid_table_name("Sales Orders") is False
    assert validation.is_valid_table_name("Sales; DROP TABLE Products") is False
    assert validation.is_valid_table_name("") is False


def test_validate_csv_accepts_matching_data():
    df = pd.DataFrame({"ID": [1, 2], "NAME": ["a", "b"], "CREATED": ["2024-01-01", "2024-01-02"]})
    schema = {"ID": "INT", "NAME": "NVARCHAR", "CREATED": "DATETIME"}

    result = validation.validate_csv(df, schema, {"ID": False, "NAME": True, "CREATED": True})

    assert result == {
        "missing_columns": [],
        "extra_columns": [],
        "type_errors": {},
        "null_errors": {},
    }


def test_validate_csv_ignores_the_internal_system_column_in_the_schema():
    df = pd.DataFrame({"ID": [1], "systemID": ["x"]})
    schema = {"ID": "INT", "systemID": "NVARCHAR"}

    result = validation.validate_csv(df, schema, {"systemID": False})

    # systemID no se valida contra el esquema, pero sigue siendo una columna
    # del CSV: el comportamiento historico la reporta como extra.
    assert result["missing_columns"] == []
    assert result["extra_columns"] == ["systemID"]
    assert result["type_errors"] == {}
    assert result["null_errors"] == {}


def test_validate_csv_reports_missing_and_extra_columns():
    df = pd.DataFrame({"ID": [1], "EXTRA": ["x"]})
    schema = {"ID": "INT", "NAME": "NVARCHAR"}

    result = validation.validate_csv(df, schema, {})

    assert result["missing_columns"] == ["NAME"]
    assert result["extra_columns"] == ["EXTRA"]


def test_validate_csv_reports_type_errors_for_unexpected_values():
    df = pd.DataFrame({"ID": ["not-a-number"]})

    result = validation.validate_csv(df, {"ID": "INT"}, {})

    assert "ID" in result["type_errors"]
    assert "INT" in result["type_errors"]["ID"]


def test_validate_csv_reports_unmapped_types():
    df = pd.DataFrame({"ID": [1]})

    result = validation.validate_csv(df, {"ID": "GEOGRAPHY"}, {})

    assert result["type_errors"]["ID"] == "Tipo GEOGRAPHY no mapeado"


def test_validate_csv_reports_nulls_in_not_null_columns():
    df = pd.DataFrame({"ID": [1, None], "NAME": ["a", ""]})
    schema = {"ID": "INT", "NAME": "NVARCHAR"}

    result = validation.validate_csv(df, schema, {"ID": False, "NAME": False})

    assert set(result["null_errors"]) == {"ID", "NAME"}


def test_validate_csv_allows_nulls_in_nullable_columns():
    df = pd.DataFrame({"NAME": [None, ""]})

    result = validation.validate_csv(df, {"NAME": "NVARCHAR"}, {"NAME": True})

    assert result["null_errors"] == {}
