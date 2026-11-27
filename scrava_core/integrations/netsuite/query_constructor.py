import os
import re
import pandas as pd
"""
This module constructs the query for transactions based on the received column and filters defined by the user.
The user must provide the column name, the table where the column is located, the relationships between the tables, and the filters to be applied to the query. 
This module will add columns to the existing query and will also add the necessary joins to the query based on the relationships provided by the user.
The output of this module is a string with the query to be executed in the database.
"""
columns = []
main_table = ""
main_table_alias = ""
joins = []
filters = []
where_filters = []
group_by_clauses = []
having_filters = []
order_by_clauses = []
other_tail_clauses = []
engine = "SQLServer"

_CLAUSE_TYPE_MARKERS = {
    "where": "/*filter*/",
    "group_by": "/*filter_group_by*/",
    "having": "/*filter_having*/",
    "order_by": "/*filter_order_by*/",
    "other_tail": "/*filter_other_tail*/",
}
_CLAUSE_MARKER_TYPES_BY_TOKEN = {token.lower(): clause_type for clause_type, token in _CLAUSE_TYPE_MARKERS.items()}
_CLAUSE_MARKER_SPLIT_RE = re.compile(
    r"(/\*\s*filter(?:_group_by|_having|_order_by|_other_tail)?\s*\*/)",
    flags=re.IGNORECASE,
)
_CLAUSE_MARKER_STRIP_RE = re.compile(
    r"^/\*\s*filter(?:_group_by|_having|_order_by|_other_tail)?\s*\*/\s*",
    flags=re.IGNORECASE,
)

def _SplitMainTableAndAlias(table_expression):
    cleaned_table = table_expression.strip()
    parts = cleaned_table.split()

    if len(parts) >= 2:
        if parts[-2].upper() == "AS":
            return " ".join(parts[:-2]), parts[-1]
        return " ".join(parts[:-1]), parts[-1]

    return cleaned_table, ""

def DisassembleQuery(query):
    """
    Returns this data on each position of the array:
    0: columns with their aliases in an array of dictionaries with the format {"column": column_name, "alias": alias_name}
    1: main table as a string
    2: joins in an array of dictionaries with the format {"table": table_name, "condition": join_condition}
    3: filters in an array of strings with the filter conditions
    4: engine as a string. If no marker is provided, default is SQLServer.
    5: main table alias as a string. Empty string if there is no alias.
    This function disassembles the query into its components: select, from, joins and where as a main parts
    each part is disassembled into its components. 
    For the select part it disassembles the columns and the aliases, for the from part it disassembles the table and its alias, all columns are separated by a commentary /*column*/ and the main table is separated by a comment /*MainTable*/.
    columnas and aliases must be returned in an array of dictionaries with the format {"column": column_name, "alias": alias_name} and the main table must be returned as a string.
    for the joins part it disassembles the tables and their aliases and the join conditions, all joins are separated by a commentary /*Join*/ and the section is enclosed by /*JoinsSection*/ and /*EndJoinsSection*/.
    for the where part it disassembles the filters and their conditions, all filters are separated by a commentary /*filter*/ and the section is enclosed by /*FiltersSection*/ and /*EndFiltersSection*/.
    """
    engine = "SQLServer"
    working_query = query

    # Optional engine marker format expected at the very beginning: /*Engine=Netsuite*/
    engine_marker_match = re.match(r"^\s*/\*\s*Engine\s*=\s*([^*]+?)\s*\*/", working_query, flags=re.IGNORECASE)
    if engine_marker_match:
        marker_engine = engine_marker_match.group(1).strip()
        if marker_engine:
            engine = marker_engine
        working_query = working_query[engine_marker_match.end():].lstrip()

    # Disassemble select part
    select_part = working_query.split("FROM")[0].replace("SELECT", "").strip()
    columns = []
    for part in select_part.split("/*column*/"):
        cleaned_part = part.strip()
        cleaned_part = cleaned_part.replace("/*ColumnSection*/", "").replace("/*EndColumnSection*/", "").replace("/*MainTable*/", "").strip()
        cleaned_part = cleaned_part.rstrip(",").strip()
        if cleaned_part:
            column_alias = cleaned_part.rsplit(" AS ", 1)
            if len(column_alias) == 2:
                columns.append({"column": column_alias[0].strip(), "alias": column_alias[1].strip()})
            else:
                columns.append({"column": cleaned_part, "alias": None})
    
    # Disassemble from part
    if "/*MainTable*/" not in working_query or "/*JoinsSection*/" not in working_query:
        raise ValueError("Query format inválido: faltan marcadores /*MainTable*/ o /*JoinsSection*/")

    from_part = working_query.split("/*MainTable*/", 1)[1].split("/*JoinsSection*/", 1)[0].strip()
    if from_part.upper().startswith("FROM"):
        from_expression = from_part[4:].strip()
    else:
        from_expression = from_part

    main_table, main_table_alias = _SplitMainTableAndAlias(from_expression)
    
    # Disassemble joins part
    joins_part = working_query.split("/*JoinsSection*/")[1].split("/*EndJoinsSection*/")[0].strip()
    joins = []
    for part in joins_part.split("/*Join*/"):
        if part.strip():
            join_parts = re.split(r"\bON\b", part.strip(), maxsplit=1, flags=re.IGNORECASE)
            if len(join_parts) == 2:
                join_table = join_parts[0].strip()
                join_condition = join_parts[1].strip()
                joins.append({"table": join_table, "condition": join_condition})
    
    # Disassemble filters part.
    # Clauses serialized with typed markers (/*filter_group_by*/, /*filter_other_tail*/,
    # etc.) keep their type so a reload in the admin does not fold trailing clauses
    # into WHERE predicates. Lines only preceded by the plain /*filter*/ marker are
    # returned bare for backward compatibility and routed later by keyword.
    filters_part = working_query.split("/*FiltersSection*/")[1].split("/*EndFiltersSection*/")[0].strip()
    filters = []
    current_marker_type = "where"
    for part in _CLAUSE_MARKER_SPLIT_RE.split(filters_part):
        part = part.strip()
        if not part:
            continue
        marker_type = _CLAUSE_MARKER_TYPES_BY_TOKEN.get(part.lower())
        if marker_type is not None:
            current_marker_type = marker_type
            continue
        cleaned_filter = re.sub(r"^WHERE\b\s*", "", part, flags=re.IGNORECASE)
        cleaned_filter = re.sub(r"^AND\b\s*", "", cleaned_filter, flags=re.IGNORECASE)
        cleaned_filter = cleaned_filter.strip()
        if not cleaned_filter:
            continue
        if current_marker_type == "where":
            filters.append(cleaned_filter)
        else:
            filters.append(f"{_CLAUSE_TYPE_MARKERS[current_marker_type]} {cleaned_filter}")

    return columns, main_table, joins, filters, engine, main_table_alias

def AddColumnToQuery(column, alias=None):
    global columns
    if alias:
        new_column = f"{column} AS {alias}"
    else:
        new_column = column
    columns.append({"column": column, "alias": alias})
    return new_column

def AddJoinToQuery(table, condition):
    global joins
    new_join = f"JOIN {table} ON {condition}"
    joins.append({"table": table, "condition": condition})
    return new_join

def AddFilterToQuery(filter_condition):
    global filters, where_filters, group_by_clauses, having_filters, order_by_clauses, other_tail_clauses
    filters.append(filter_condition)
    normalized_clauses = _NormalizeQueryClauses(filters)
    where_filters = normalized_clauses["where"]
    group_by_clauses = normalized_clauses["group_by"]
    having_filters = normalized_clauses["having"]
    order_by_clauses = normalized_clauses["order_by"]
    other_tail_clauses = normalized_clauses["other_tail"]
    return filter_condition

def _ExtractTableAlias(table_expression):
    cleaned_table = table_expression.strip()
    parts = cleaned_table.split()
    if len(parts) >= 2:
        if parts[-2].upper() == "AS":
            return parts[-1]
        return parts[-1]
    return cleaned_table

def _BuildMainTableExpression(table_name, table_alias):
    cleaned_table = table_name.strip()
    cleaned_alias = (table_alias or "").strip()

    if not cleaned_alias:
        return cleaned_table

    return f"{cleaned_table} {cleaned_alias}"

def _SplitFilterClauses(local_filters):
    """
    Splits free-text filter lines into WHERE predicates and trailing clauses
    like GROUP BY / HAVING / ORDER BY.
    """
    predicate_filters = []
    group_by = []
    having = []
    order_by = []
    other_tail = []
    current_tail_bucket = None
    tail_start_pattern = re.compile(
        r"^(GROUP\s+BY|HAVING|ORDER\s+BY|LIMIT|OFFSET|FETCH\b|QUALIFY|WINDOW)\b",
        flags=re.IGNORECASE,
    )

    for raw_filter in local_filters or []:
        filter_text = str(raw_filter or "").strip()
        if not filter_text:
            continue

        # Explicit typed markers (/*filter_group_by*/, /*filter_other_tail*/, ...)
        # take precedence over keyword inference. This makes round trips through the
        # serialized query file lossless even for arbitrary trailing clauses such as
        # "Otra" entries that do not start with a recognized keyword.
        marker_match = _CLAUSE_MARKER_STRIP_RE.match(filter_text)
        if marker_match:
            marker_token = marker_match.group(0).strip()
            routed_type = _CLAUSE_MARKER_TYPES_BY_TOKEN.get(marker_token.lower())
            remainder = filter_text[marker_match.end():].strip()
            if routed_type == "group_by":
                current_tail_bucket = "group_by"
                group_by.append(remainder)
                continue
            if routed_type == "having":
                current_tail_bucket = "having"
                having.append(remainder)
                continue
            if routed_type == "order_by":
                current_tail_bucket = "order_by"
                order_by.append(remainder)
                continue
            if routed_type == "other_tail":
                current_tail_bucket = "other_tail"
                other_tail.append(remainder)
                continue
            # Plain /*filter*/ marker or unknown token: treat as WHERE predicate.
            current_tail_bucket = None
            remainder = re.sub(r"^WHERE\b\s*", "", remainder, flags=re.IGNORECASE)
            remainder = re.sub(r"^AND\b\s*", "", remainder, flags=re.IGNORECASE)
            if remainder:
                predicate_filters.append(remainder)
            continue

        upper_filter = filter_text.upper()
        if re.match(r"^GROUP\s+BY\b", upper_filter, flags=re.IGNORECASE):
            current_tail_bucket = "group_by"
            group_by.append(filter_text)
            continue
        if re.match(r"^HAVING\b", upper_filter, flags=re.IGNORECASE):
            current_tail_bucket = "having"
            having.append(filter_text)
            continue
        if re.match(r"^ORDER\s+BY\b", upper_filter, flags=re.IGNORECASE):
            current_tail_bucket = "order_by"
            order_by.append(filter_text)
            continue
        if tail_start_pattern.match(filter_text):
            current_tail_bucket = "other_tail"
            other_tail.append(filter_text)
            continue

        # If a tail section already started, additional lines are interpreted
        # as continuation lines of the active clause block.
        if current_tail_bucket == "group_by":
            group_by.append(filter_text)
            continue
        if current_tail_bucket == "having":
            having.append(filter_text)
            continue
        if current_tail_bucket == "order_by":
            order_by.append(filter_text)
            continue
        if current_tail_bucket == "other_tail":
            other_tail.append(filter_text)
            continue

        # Allow users to type optional WHERE/AND prefixes without duplicating them.
        filter_text = re.sub(r"^WHERE\b\s*", "", filter_text, flags=re.IGNORECASE)
        filter_text = re.sub(r"^AND\b\s*", "", filter_text, flags=re.IGNORECASE)
        if filter_text:
            predicate_filters.append(filter_text)

    return {
        "where": predicate_filters,
        "group_by": group_by,
        "having": having,
        "order_by": order_by,
        "other_tail": other_tail,
    }

def _NormalizeQueryClauses(local_filters=None, query_clauses=None):
    """
    Normalizes clauses from either legacy free-text filters or explicit buckets.
    Explicit buckets take precedence over inferred values from legacy filters.
    """
    inferred = _SplitFilterClauses(local_filters or [])
    clauses = {
        "where": list(inferred["where"]),
        "group_by": list(inferred["group_by"]),
        "having": list(inferred["having"]),
        "order_by": list(inferred["order_by"]),
        "other_tail": list(inferred["other_tail"]),
    }

    if isinstance(query_clauses, dict):
        for key in ("where", "group_by", "having", "order_by", "other_tail"):
            if key in query_clauses and isinstance(query_clauses[key], list):
                normalized_values = [str(value).strip() for value in query_clauses[key] if str(value).strip()]
                clauses[key] = normalized_values

    return clauses

def _StripClausePrefix(clause_text, clause_type):
    text = str(clause_text or "").strip()
    if not text:
        return ""

    if clause_type == "group_by":
        return re.sub(r"^GROUP\s+BY\b\s*", "", text, flags=re.IGNORECASE).strip()
    if clause_type == "having":
        return re.sub(r"^HAVING\b\s*", "", text, flags=re.IGNORECASE).strip()
    if clause_type == "order_by":
        return re.sub(r"^ORDER\s+BY\b\s*", "", text, flags=re.IGNORECASE).strip()
    return text

def _BuildCombinedTrailingClause(clause_values, clause_type):
    normalized_values = []
    for value in clause_values or []:
        normalized = _StripClausePrefix(value, clause_type)
        if normalized:
            normalized_values.append(normalized)

    if not normalized_values:
        return ""

    if clause_type == "group_by":
        return f"GROUP BY {', '.join(normalized_values)}"

    if clause_type == "order_by":
        return f"ORDER BY {', '.join(normalized_values)}"

    if clause_type == "having":
        combined_parts = [normalized_values[0]]
        for item in normalized_values[1:]:
            if re.match(r"^(AND|OR)\b", item, flags=re.IGNORECASE):
                combined_parts.append(item)
            else:
                combined_parts.append(f"AND {item}")
        return f"HAVING {' '.join(combined_parts)}"

    return ""

def _BuildTrailingClauses(clause_parts, include_markers):
    tail_lines = []
    combined_group_by = _BuildCombinedTrailingClause(clause_parts.get("group_by", []), "group_by")
    combined_having = _BuildCombinedTrailingClause(clause_parts.get("having", []), "having")
    combined_order_by = _BuildCombinedTrailingClause(clause_parts.get("order_by", []), "order_by")

    for clause_type, clause in (
        ("group_by", combined_group_by),
        ("having", combined_having),
        ("order_by", combined_order_by),
    ):
        if clause:
            if include_markers:
                tail_lines.append(f"    {_CLAUSE_TYPE_MARKERS[clause_type]}")
            tail_lines.append(clause)

    for clause in clause_parts.get("other_tail", []):
        normalized_clause = str(clause or "").strip()
        if not normalized_clause:
            continue
        if include_markers:
            tail_lines.append(f"    {_CLAUSE_TYPE_MARKERS['other_tail']}")
        tail_lines.append(normalized_clause)

    return "\n".join(tail_lines)

def _BuildWhereClause(clause_parts, include_markers):
    where_lines = ["/*FiltersSection*/"] if include_markers else []
    predicate_filters = clause_parts.get("where", []) if isinstance(clause_parts, dict) else []

    if predicate_filters:
        where_lines.append("WHERE")
        for index, filter_condition in enumerate(predicate_filters):
            prefix = "" if index == 0 else "AND "
            if include_markers:
                where_lines.append("    /*filter*/")
            where_lines.append(f"    {prefix}{filter_condition}")

    trailing = _BuildTrailingClauses(clause_parts, include_markers)
    if trailing:
        where_lines.append(trailing)

    if include_markers:
        where_lines.append("/*EndFiltersSection*/")
    return "\n".join(where_lines)

def _BuildJoinLines(local_joins, include_markers):
    join_lines = ["/*JoinsSection*/"] if include_markers else []
    for join in local_joins:
        join_table = join["table"].strip()
        if re.match(r"^(JOIN|LEFT\s+JOIN|RIGHT\s+JOIN|INNER\s+JOIN|FULL\s+JOIN|CROSS\s+JOIN)\b", join_table, flags=re.IGNORECASE):
            join_expression = f"{join_table} ON {join['condition']}"
        else:
            join_expression = f"JOIN {join_table} ON {join['condition']}"

        if include_markers:
            join_lines.append("/*Join*/")
        join_lines.append(join_expression)

    if include_markers:
        join_lines.append("/*EndJoinsSection*/")
    return "\n".join(join_lines)

def _AddEngineMarker(query_text, target_engine):
    clean_query = query_text.strip()
    return f"/*Engine={target_engine}*/\n{clean_query}"

def ConstructQuery(query_type="select", query_engine="SQLServer"):
    """
    This function constructs the query based on the columns, main table, joins and filters defined by the user.
    query_type must be one of: select, update or delete.
    engine defines SQL dialect differences and currently supports SQLServer and Netsuite.
    """
    
    global columns, main_table, main_table_alias, joins, filters, where_filters, group_by_clauses, having_filters, order_by_clauses, other_tail_clauses, engine

    normalized_query_type = str(query_type).strip().lower() if query_type is not None else ""
    normalized_engine = str(query_engine).strip().lower() if query_engine is not None else ""

    valid_query_types = {"select","select10", "update", "delete"}
    if normalized_query_type not in valid_query_types:
        raise ValueError(
            f"query_type no soportado: '{query_type}'. "
            "Valores soportados: select, update o delete."
        )

    sqlserver_aliases = {"sqlserver", "sql_server", "mssql"}
    netsuite_aliases = {"netsuite", "analyticsconnect", "analytics_connect", "suiteql"}

    if normalized_engine in sqlserver_aliases:
        target_engine = "SQLServer"
    elif normalized_engine in netsuite_aliases:
        target_engine = "Netsuite"
    else:
        raise ValueError(
            f"engine no soportado: '{query_engine}'. "
            "Valores soportados: SQLServer o Netsuite."
        )
    
        
    if target_engine == "Netsuite" and (normalized_query_type != "select" and normalized_query_type != "select10"):
        raise ValueError("Netsuite Analytics Connect solo soporta consultas SELECT en este constructor.")

    # Keep structural markers for SELECT in both engines so queries can be
    # disassembled/edited later in the admin UI.
    include_markers = normalized_query_type == "select"
    use_as_for_alias = (target_engine == "SQLServer" or target_engine == "Netsuite")
    from_table_expression = _BuildMainTableExpression(main_table, main_table_alias)

    if normalized_query_type == "select10":
        select_lines = ["SELECT TOP 10"]
        if include_markers:
            select_lines.append("    /*ColumnSection*/")
        for index, col in enumerate(columns):
            if col["alias"]:
                if use_as_for_alias:
                    col_expr = f"{col['column']} AS {col['alias']}"
                else:
                    col_expr = f"{col['column']} {col['alias']}"
            else:
                col_expr = col["column"]

            suffix = "," if index < len(columns) - 1 else ""
            if include_markers:
                select_lines.append("    /*column*/")
            select_lines.append(f"    {col_expr}{suffix}")

        if include_markers:
            select_lines.append("    /*EndColumnSection*/")
        select_clause = "\n".join(select_lines)

        if include_markers:
            from_clause = f"/*MainTable*/\nFROM {from_table_expression}"
        else:
            from_clause = f"FROM {from_table_expression}"

        join_clause = _BuildJoinLines(joins, include_markers)
        clause_parts = {
            "where": where_filters,
            "group_by": group_by_clauses,
            "having": having_filters,
            "order_by": order_by_clauses,
            "other_tail": other_tail_clauses,
        }
        where_clause = _BuildWhereClause(clause_parts, include_markers)

        query_result = f"{select_clause}\n{from_clause}\n{join_clause}\n{where_clause}".strip()
        return _AddEngineMarker(query_result, target_engine)    
            
    if normalized_query_type == "select":
        select_lines = ["SELECT"]
        if include_markers:
            select_lines.append("    /*ColumnSection*/")

        for index, col in enumerate(columns):
            if col["alias"]:
                if use_as_for_alias:
                    col_expr = f"{col['column']} AS {col['alias']}"
                else:
                    col_expr = f"{col['column']} {col['alias']}"
            else:
                col_expr = col["column"]

            suffix = "," if index < len(columns) - 1 else ""
            if include_markers:
                select_lines.append("    /*column*/")
            select_lines.append(f"    {col_expr}{suffix}")

        if include_markers:
            select_lines.append("    /*EndColumnSection*/")
        select_clause = "\n".join(select_lines)

        if include_markers:
            from_clause = f"/*MainTable*/\nFROM {from_table_expression}"
        else:
            from_clause = f"FROM {from_table_expression}"

        join_clause = _BuildJoinLines(joins, include_markers)
        clause_parts = {
            "where": where_filters,
            "group_by": group_by_clauses,
            "having": having_filters,
            "order_by": order_by_clauses,
            "other_tail": other_tail_clauses,
        }
        where_clause = _BuildWhereClause(clause_parts, include_markers)

        query_result = f"{select_clause}\n{from_clause}\n{join_clause}\n{where_clause}".strip()
        return _AddEngineMarker(query_result, target_engine)

    join_clause = _BuildJoinLines(joins, include_markers=False)
    clause_parts = {
        "where": where_filters,
        "group_by": group_by_clauses,
        "having": having_filters,
        "order_by": order_by_clauses,
        "other_tail": other_tail_clauses,
    }
    where_clause = _BuildWhereClause(clause_parts, include_markers=False)

    if normalized_query_type == "update":
        if not columns:
            raise ValueError("Para query_type='update' debes agregar al menos una columna/asignación.")

        set_lines = ["SET"]
        for index, col in enumerate(columns):
            if col["alias"]:
                assignment = f"{col['column']} = {col['alias']}"
            else:
                assignment = col["column"]
            suffix = "," if index < len(columns) - 1 else ""
            set_lines.append(f"    {assignment}{suffix}")

        set_clause = "\n".join(set_lines)
        target_alias = main_table_alias.strip() if main_table_alias else _ExtractTableAlias(main_table)
        update_head = f"UPDATE {target_alias}" if joins else f"UPDATE {main_table}"
        from_clause = f"FROM {from_table_expression}" if joins else ""

        query_result = f"{update_head}\n{set_clause}\n{from_clause}\n{join_clause}\n{where_clause}".strip()
        return _AddEngineMarker(query_result, target_engine)

    # delete
    if joins:
        target_alias = main_table_alias.strip() if main_table_alias else _ExtractTableAlias(main_table)
        delete_head = f"DELETE {target_alias}"
        from_clause = f"FROM {from_table_expression}"
        query_result = f"{delete_head}\n{from_clause}\n{join_clause}\n{where_clause}".strip()
        return _AddEngineMarker(query_result, target_engine)

    query_result = f"DELETE FROM {main_table}\n{where_clause}".strip()
    return _AddEngineMarker(query_result, target_engine)


def SaveQueryToFile(query, filename, username, querycategory="User"):
    """
    this funtion will save the query to a file in the UserQuerie folder with the name of the username and the filename provided by the user,
    the file will be saved in the format .sql, in case that the userFolder does not exist, it will be created. The function will return the path of the saved file.
    
    """
    if querycategory =="Main":
        user_folder = os.path.join(os.getcwd(),"Queries","EngineQueries","Main")
    else:
        user_folder = os.path.join(os.getcwd(),"Queries","EngineQueries","User",username)
    
    if not os.path.exists(user_folder):
        os.makedirs(user_folder)
    
    filename = str(filename).strip()
    if filename.lower().endswith(".sql"):
        filename = filename[:-4]

    file_path = os.path.join(user_folder, f"{filename}.sql")
    with open(file_path, "w") as file:
        file.write(query)
    
    return file_path
    
def InitializeOtherQuery(other_columns, other_main_table, other_main_table_alias, other_joins, other_filters, other_engine="SQLServer", other_query_clauses=None):
    global columns, main_table, main_table_alias, joins, filters, where_filters, group_by_clauses, having_filters, order_by_clauses, other_tail_clauses, engine
    #sanitize main table alias by replacing spaces with underscores
    other_main_table_alias = other_main_table_alias.strip().replace(" ", "_")
    #separate columns from their aliases if they are provided in the format "column AS alias" or "column alias"
    sanitized_columns = []
    for col in other_columns:
        if isinstance(col, dict) and "column" in col and "alias" in col:
            sanitized_columns.append({"column": col["column"].strip(), "alias": col["alias"].strip() if col["alias"] else None})
        elif isinstance(col, str):
            column_alias = col.strip().rsplit(" AS ", 1)
            if len(column_alias) == 2:
                sanitized_columns.append({"column": column_alias[0].strip(), "alias": column_alias[1].strip()})
            else:
                column_alias = col.strip().rsplit(" ", 1)
                if len(column_alias) == 2:
                    sanitized_columns.append({"column": column_alias[0].strip(), "alias": column_alias[1].strip()})
                else:
                    sanitized_columns.append({"column": col.strip(), "alias": None})
        else:
            raise ValueError(f"Formato de columna no soportado: {col}")
    columns = sanitized_columns
    main_table = other_main_table
    main_table_alias = other_main_table_alias
    joins = other_joins
    normalized_clauses = _NormalizeQueryClauses(other_filters, other_query_clauses)
    where_filters = normalized_clauses["where"]
    group_by_clauses = normalized_clauses["group_by"]
    having_filters = normalized_clauses["having"]
    order_by_clauses = normalized_clauses["order_by"]
    other_tail_clauses = normalized_clauses["other_tail"]

    # Keep legacy compatibility for consumers that still rely on this list.
    filters = list(where_filters) + list(group_by_clauses) + list(having_filters) + list(order_by_clauses) + list(other_tail_clauses)
    engine = other_engine

def ClearGlobalQueryData():
    global columns, main_table, main_table_alias, joins, filters, where_filters, group_by_clauses, having_filters, order_by_clauses, other_tail_clauses, engine
    columns = []
    main_table = ""
    main_table_alias = ""
    joins = []
    filters = []
    where_filters = []
    group_by_clauses = []
    having_filters = []
    order_by_clauses = []
    other_tail_clauses = []
    engine = "SQLServer"

def LoadQueryFromFile(file_path):
    with open(file_path, "r") as file:
        query = file.read()
    return query

def create_table_query_constructor(columns_schema_df, table_name):
    columns_with_types = ", ".join([f"{col} {pd.io.sql.get_sqltype(columns_schema_df[col].dtype)}" for col in columns_schema_df.columns])
    create_table_query = f"CREATE TABLE {table_name} ({columns_with_types})"
    return create_table_query

def upsert_query_constructor(df, table_name, pk_column):
    if pk_column not in df.columns:
        raise ValueError(f"La columna PK '{pk_column}' no existe en el DataFrame.")

    source_columns = ", ".join(df.columns)
    source_placeholders = ", ".join(["?"] * len(df.columns))
    non_pk_columns = [col for col in df.columns if col != pk_column]

    update_set_clause = ", ".join([f"target.{col} = source.{col}" for col in non_pk_columns])
    insert_columns = ", ".join(df.columns)
    insert_values = ", ".join([f"source.{col}" for col in df.columns])

    when_matched_clause = ""
    if update_set_clause:
        when_matched_clause = f"\nWHEN MATCHED THEN\n    UPDATE SET {update_set_clause}"

    upsert_query = f"""
    MERGE INTO {table_name} AS target
    USING (VALUES ({source_placeholders})) AS source ({source_columns})
    ON (target.{pk_column} = source.{pk_column}){when_matched_clause}
    WHEN NOT MATCHED THEN
        INSERT ({insert_columns})
        VALUES ({insert_values});
    """
    return upsert_query.strip()
    
def define_table_pk(table_name, pk_columns):
    pk_columns_list = ", ".join(pk_columns)
    return f"ALTER TABLE {table_name} ADD PRIMARY KEY ({pk_columns_list})"



