from apscheduler.schedulers.background import BackgroundScheduler
import subprocess
import pandas as pd
import re
import sys
import time
from pathlib import Path
import json 
import warnings
from datetime import datetime
from dateutil.relativedelta import relativedelta


from scrava_core.events.event_registry import (
    register_notification_listeners,
    reload_notification_listeners,
)
from scrava_core.events.registry import notificable
from scrava_core.integrations.netsuite import mirror as netlink
from scrava_core.integrations.netsuite import query_constructor as QC
from scrava_core.runtime import resolve_runtime

warnings.filterwarnings("ignore", category=UserWarning, module="pyodbc")
"""
Este módulo implementa un scheduler que lee configuraciones de actualización desde una tabla de correspondencia,
construye queries dinámicamente y ejecuta procesos de upsert para mantener datos sincronizados con Netsuite.
Las configuraciones de actualización permiten definir filtros de fecha y frecuencia de ejecución, lo que facilita la
automatización de tareas de mantenimiento de datos sin necesidad de intervención manual constante.

Ejemplo recomendado de JSON para guardar en QueryCorrespondence.UpdateBehavior:
{
    "columna_periodo": "TR.TRANDATE",
    "fecha_base": {
        "mode": "relative",
        "amount": 1,
        "unit": "months",
        "direction": "ago"
    },
    "fecha_tope": {
        "mode": "absolute",
        "value": "2026-04-30"
    },
    "frecuencia": {
        "type": "cron",
        "args": {
            "cron": {
                "hour": 2,
                "minute": 30
            }
        }
    }
}

Notas:
- Si columna_periodo es null o vacia, se ejecuta sin filtro por fechas (full refresh).
- fecha_base y fecha_tope aceptan fechas absolutas o configuraciones relativas como 1 día atras, 1 semana atras, x horas atras o x meses atras.
- Para una sola ejecucion usar type="datetime" y args.datetime.run_date.
- Para ejecucion por intervalo usar type="interval" y args.interval (ejemplo: {"minutes": 30}).

"""
BASE_DIR = resolve_runtime().app_root
_scheduler = None
_AUTO_RELOAD_JOB_ID = "netsuite_updater_reloader"
_NOTIFICATION_RELOAD_JOB_ID = "netsuite_notification_reloader"
_job_config_cache = {}


def get_jobs():
    jobs_df=netlink.get_correspondence_table_data()
    return jobs_df


def get_job_config(table_name):
    raw_behavior = netlink.get_update_behavior(table_name)
    if raw_behavior is None:
        return {}
    return _normalize_job_json(raw_behavior)

def get_query(query_path):
    with open(query_path, 'r') as file:
        query = file.read()
    return query
    

def validate_job_config(job_json):
    validated_config = _normalize_job_json(job_json)
    _extract_trigger(validated_config)
    _build_period_filters(validated_config)
    return validated_config
    
def _resolve_date_filter_aliases(filter_text, columns):
    alias_to_column = {}
    for col in columns or []:
        if isinstance(col, dict):
            alias = str(col.get("alias") or "").strip()
            physical = str(col.get("column") or "").strip()
            if alias and physical:
                alias_to_column[alias] = physical

    if not alias_to_column:
        return filter_text

    def _replace_alias(match):
        return alias_to_column[match.group(1)]

    sorted_aliases = sorted(alias_to_column.keys(), key=len, reverse=True)
    alias_pattern = re.compile(r"\b(" + "|".join(re.escape(alias) for alias in sorted_aliases) + r")\b")
    return alias_pattern.sub(_replace_alias, filter_text)

def _resolve_mirror_date_column(query, column_reference):
    """
    Mapea la referencia de columna de período desde el contexto de la query
    (ej. 'TR.TRANDATE' o su alias) al nombre real que usa la tabla espejo/staging.
    Las tablas locales se crean con los nombres que devuelve el SELECT (alias si
    existe, o el nombre físico sin prefijo de tabla), por eso 'TR.TRANDATE' en el
    job no coincide con la columna 'TRANDATE' de la tabla.
    """
    reference = str(column_reference or "").strip()
    if not reference:
        return ""

    try:
        columns, *_ = QC.DisassembleQuery(query)
    except Exception:
        return reference

    normalized = reference.lower()

    for col in columns or []:
        alias = str(col.get("alias") or "").strip()
        if alias and alias.lower() == normalized:
            return alias

    for col in columns or []:
        physical = str(col.get("column") or "").strip()
        if physical and physical.lower() == normalized:
            alias = str(col.get("alias") or "").strip()
            if alias:
                return alias
            return physical.rsplit(".", 1)[-1].strip()

    return reference

def set_date_range(query, date_filters):
    columns, main_table, joins, existing_filters, engine, main_table_alias = QC.DisassembleQuery(query)
    # Si un filtro viene con ';' final, al agregar otro filtro queda "...; AND ..."
    # y rompe sintaxis. Limpiamos terminadores antes de reconstruir el WHERE.
    sanitized_existing_filters = [str(filter_text).rstrip().rstrip(";").strip() for filter_text in existing_filters]
    sanitized_date_filters = [
        _resolve_date_filter_aliases(str(filter_text).rstrip().rstrip(";").strip(), columns)
        for filter_text in date_filters
        if str(filter_text).strip()
    ]
    normalized_filters = QC._NormalizeQueryClauses(sanitized_existing_filters)
    # Los filtros de fecha del job son siempre predicados de WHERE. Si se agregan
    # despues de una clausula GROUP BY en la lista plana, _SplitFilterClauses los
    # interpreta como columnas de agrupacion. Por eso van al bucket where.
    clauses = dict(normalized_filters)
    clauses["where"] = normalized_filters["where"] + sanitized_date_filters
    combined_filters = (
        clauses["where"]
        + clauses["group_by"]
        + clauses["having"]
        + clauses["order_by"]
        + clauses["other_tail"]
    )
    QC.InitializeOtherQuery(columns, main_table, main_table_alias, joins, combined_filters, engine, other_query_clauses=clauses)
    new_query = QC.ConstructQuery(query_type="select", query_engine=engine or "Netsuite")
    return new_query
    
def _days_back_from_fecha_base(job_config, default=60):
    """
    Deriva el número de días hacia atrás (days_back) a partir de fecha_base del job,
    para que el cleanup de sobrantes coincida con el filtro de período del query.
    Soporta configuraciones relativas (amount/unit) y absolutas (value/fecha).
    """
    if not isinstance(job_config, dict):
        return default
    fecha_base = job_config.get("fecha_base")
    if fecha_base is None:
        return default

    try:
        if isinstance(fecha_base, dict):
            mode = str(fecha_base.get("mode") or fecha_base.get("type") or "").lower()
            if mode == "relative":
                amount = int(fecha_base.get("amount", 0))
                unit = str(fecha_base.get("unit", "")).lower()
                unit_to_kwargs = {
                    "day": {"days": 1},
                    "days": {"days": 1},
                    "d": {"days": 1},
                    "week": {"weeks": 1},
                    "weeks": {"weeks": 1},
                    "w": {"weeks": 1},
                    "month": {"months": 1},
                    "months": {"months": 1},
                    "mon": {"months": 1},
                    "hour": {"hours": 1},
                    "hours": {"hours": 1},
                    "h": {"hours": 1},
                }
                if unit in unit_to_kwargs:
                    delta_kwargs = dict(unit_to_kwargs[unit])
                    for key in delta_kwargs:
                        delta_kwargs[key] *= amount
                    now = datetime.now()
                    past_date = now - relativedelta(**delta_kwargs)
                    return max(1, (now - past_date).days)
                return default
            value = fecha_base.get("value", fecha_base.get("date", fecha_base.get("datetime")))
        else:
            value = fecha_base

        past = pd.to_datetime(value)
        return max(1, int((pd.Timestamp.now() - past).days))
    except Exception as e:
        print(f"  Advertencia calculando days_back desde fecha_base: {e}")
        return default


def upsert_data(table_name, query):
    print(f"Ejecutando job de upsert para {table_name}")
    new_data=netlink.get_netsuite_data(query)
    inserted_rows = netlink.insert_data_on_staging_table(new_data, table_name)
    pk_columns = netlink.get_pk_columns_from_table(table_name)
    if not pk_columns:
        print(f"Error: La tabla {table_name} no tiene columnas PK definidas.")
        return
    
    # Extract cleanup configuration from job_config
    job_config = get_job_config(table_name)
    period_column = str(job_config.get("columna_periodo") or "").strip() if isinstance(job_config, dict) else ""
    cleanup_unmatched = False
    cleanup_date_column = None
    cleanup_days_back = 60
    cleanup_window_configured = False
    
    if isinstance(job_config, dict):
        cleanup_settings = job_config.get("cleanup_unmatched", {})
        if isinstance(cleanup_settings, dict):
            # Explicit type conversion for safety
            cleanup_unmatched = bool(cleanup_settings.get("enabled", False))
            cleanup_date_column = None
            cleanup_days_back = 60
            cleanup_window_configured = False
            
            if cleanup_unmatched:
                dc = cleanup_settings.get("date_column")
                cleanup_date_column = str(dc) if dc is not None else None
                
                # Try to calculate real calendar days from period config (e.g., 3 months = 87-90 days depending on actual month)
                period_config = cleanup_settings.get("period")
                if isinstance(period_config, dict):
                    try:
                        amount = int(period_config.get("amount", 0))
                        unit = str(period_config.get("unit", "")).lower()
                        
                        # Map unit to relativedelta kwargs
                        unit_mapping = {
                            "day": {"days": 1},
                            "days": {"days": 1},
                            "d": {"days": 1},
                            "week": {"weeks": 1},
                            "weeks": {"weeks": 1},
                            "w": {"weeks": 1},
                            "month": {"months": 1},
                            "months": {"months": 1},
                            "mon": {"months": 1},
                            "hour": {"hours": 1},
                            "hours": {"hours": 1},
                            "h": {"hours": 1},
                        }
                        
                        if unit in unit_mapping:
                            cleanup_window_configured = True
                            delta_kwargs = unit_mapping[unit]
                            # Multiply amount
                            for key in delta_kwargs:
                                delta_kwargs[key] *= amount
                            
                            # Calculate real days from now - period
                            now = datetime.now()
                            past_date = now - relativedelta(**delta_kwargs)
                            cleanup_days_back = max(1, (now - past_date).days)
                            print(f"  Cleanup: calculated {amount} {unit} -> {cleanup_days_back} real days (relativedelta)")
                        else:
                            # Fallback to days_back if unit unknown
                            db = cleanup_settings.get("days_back")
                            if db is not None:
                                try:
                                    cleanup_days_back = int(db)
                                    cleanup_window_configured = True
                                except (TypeError, ValueError):
                                    cleanup_days_back = 60
                    except Exception as e:
                        print(f"  Advertencia calculando period: {e}, usando days_back fallback")
                        db = cleanup_settings.get("days_back")
                        if db is not None:
                            try:
                                cleanup_days_back = int(db)
                                cleanup_window_configured = True
                            except (TypeError, ValueError):
                                cleanup_days_back = 60
                else:
                    # No period config, use days_back directly
                    db = cleanup_settings.get("days_back")
                    if db is not None:
                        try:
                            cleanup_days_back = int(db)
                            cleanup_window_configured = True
                        except (TypeError, ValueError):
                            cleanup_days_back = 60
                            print(f"Advertencia: days_back inválido ({db}), usando default 60")
    
    # La limpieza (allow_deletions) sigue al filtro de período del job:
    #  - allow_deletions activo y hay filtro de período -> limpiar los unmatched de ese período.
    #  - allow_deletions activo y sin filtro de período  -> limpiar los unmatched de todo.
    # Si cleanup no trae su propia columna de fecha, usa columna_periodo del query como fecha de corte.
    if cleanup_unmatched and not cleanup_date_column:
        cleanup_date_column = period_column or None

    # columna_periodo se referencia como en la query (ej: 'TR.TRANDATE'), pero las
    # tablas espejo/staging usan el nombre real de la columna (ej: 'TRANDATE').
    # Sin este mapeo, delete_unmatched_in_period consulta una columna inexistente
    # y la limpieza por período se saltea silenciosamente.
    if cleanup_date_column:
        resolved_date_column = _resolve_mirror_date_column(query, cleanup_date_column)
        if resolved_date_column and resolved_date_column != cleanup_date_column:
            print(f"  Cleanup: date_column '{cleanup_date_column}' -> '{resolved_date_column}'")
        cleanup_date_column = resolved_date_column or cleanup_date_column

    # Sin columna de fecha (ni columna_periodo en el query) => actualización completa:
    # el borrado total de unmatched lo ejecuta el MERGE (WHEN NOT MATCHED BY SOURCE THEN DELETE).
    full_cleanup_deletion = cleanup_unmatched and not cleanup_date_column
    
    # Si no vino ventana explícita en cleanup, deriva days_back desde fecha_base del job
    # para que el barrido de sobrantes coincida con el filtro de período del query.
    if cleanup_unmatched and cleanup_date_column and not cleanup_window_configured:
        cleanup_days_back = _days_back_from_fecha_base(job_config, cleanup_days_back)
    
    print(f"  Config cleanup -> enabled={cleanup_unmatched}, date_column={cleanup_date_column}, final_days_back={cleanup_days_back}, full_deletion={full_cleanup_deletion}")
    
    # La limpieza por período requiere un índice cuyo primer campo sea la columna
    # de fecha; sin él, delete_unmatched_in_period se saltea por seguridad. Lo
    # aseguramos acá (idempotente) para cubrir configs guardadas antes del
    # auto-creado desde QueriesAdmin.
    if cleanup_unmatched and cleanup_date_column:
        try:
            index_message = netlink.ensure_index_on_table(
                table_name,
                [cleanup_date_column],
                index_name=f"IX_{table_name}_{cleanup_date_column}",
                user="ScravaLink Scheduler",
            )
            if index_message:
                print(f"  Cleanup: {index_message}")
        except Exception as exc:
            print(f"  Advertencia asegurando índice de limpieza para {table_name}: {exc}")
    
    netlink.upsert_from_staging_to_main(
        table_name, 
        pk_columns,
        user="ScravaLink Scheduler",
        operation="Scheduled Upsert from Mirror",
        allow_deletions=bool(full_cleanup_deletion),
        cleanup_unmatched=cleanup_unmatched,
        date_column=cleanup_date_column,
        days_back=cleanup_days_back
    )
    print(f"Upsert completado para {table_name}. Filas insertadas en staging: {inserted_rows}")
    return inserted_rows

def _build_job_id(table_name):
    safe_name = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(table_name).strip())
    return f"netsuite_upsert::{safe_name}"


def _build_job_signature(table_name, trigger_type, trigger_args, job_config):
    normalized_table = str(table_name).strip().lower()
    serialized_trigger_args = json.dumps(trigger_args or {}, sort_keys=True, ensure_ascii=True, default=str)
    serialized_job_config = json.dumps(job_config or {}, sort_keys=True, ensure_ascii=True, default=str)
    return f"{normalized_table}|{trigger_type}|{serialized_trigger_args}|{serialized_job_config}"


def _normalize_job_json(job_json):
    if isinstance(job_json, dict):
        return job_json
    if isinstance(job_json, str) and job_json.strip():
        return json.loads(job_json)
    raise ValueError("El job debe ser un dict o un JSON serializado.")


def _extract_trigger(job_config):
    frequency = job_config.get("frecuencia") or {}
    trigger_type = frequency.get("type", "cron")
    trigger_args = frequency.get("args", {}).get(trigger_type, {})

    if not trigger_args:
        raise ValueError("La frecuencia del job no contiene argumentos configurados.")

    if trigger_type == "datetime":
        return "date", trigger_args

    if trigger_type not in {"cron", "interval"}:
        raise ValueError(f"Tipo de trigger no soportado: {trigger_type}")

    # Evita que los interval jobs se pateen eternamente por el autoreload
    # (add_job + replace_existing cada 30s): para intervalos compatibles, usar cron fijo.
    if trigger_type == "interval":
        minutes_value = trigger_args.get("minutes")
        hours_value = trigger_args.get("hours")
        try:
            minutes = int(minutes_value) if minutes_value is not None else None
        except (TypeError, ValueError):
            minutes = None
        try:
            hours = int(hours_value) if hours_value is not None else None
        except (TypeError, ValueError):
            hours = None

        if minutes is not None and 1 <= minutes <= 59 and 60 % minutes == 0:
            return "cron", {"minute": f"*/{minutes}"}

        if hours is not None and 1 <= hours <= 23 and 24 % hours == 0:
            return "cron", {"hour": f"*/{hours}", "minute": 0}

    return trigger_type, trigger_args


def _normalize_period_column(column_name):
    if column_name is None:
        return ""
    return str(column_name).strip()


def _format_period_boundary(timestamp):
    if pd.isna(timestamp):
        raise ValueError("Fecha inválida en UpdateBehavior.")

    normalized_timestamp = pd.Timestamp(timestamp)
    has_time_component = any(
        [
            normalized_timestamp.hour,
            normalized_timestamp.minute,
            normalized_timestamp.second,
            normalized_timestamp.microsecond,
        ]
    )
    if has_time_component:
        return f"{{ts '{normalized_timestamp.strftime('%Y-%m-%d %H:%M:%S')}'}}"

    return f"{{d '{normalized_timestamp.strftime('%Y-%m-%d')}'}}"


def _normalize_period_boundary(value):
    if value is None:
        return None

    if isinstance(value, dict):
        boundary_type = str(value.get("mode") or value.get("type") or value.get("kind") or "").strip().lower()
        if not boundary_type:
            if any(key in value for key in ("amount", "unit", "direction")):
                boundary_type = "relative"
            elif any(key in value for key in ("value", "date", "datetime", "timestamp")):
                boundary_type = "absolute"

        if boundary_type in {"absolute", "date", "datetime", "fixed"}:
            absolute_value = value.get("value", value.get("date", value.get("datetime", value.get("timestamp"))))
            return _normalize_period_boundary(absolute_value)

        if boundary_type in {"relative", "offset", "ago", "past"}:
            amount = value.get("amount", value.get("value"))
            unit = str(value.get("unit", "")).strip().lower()
            direction = str(value.get("direction", value.get("when", "ago"))).strip().lower()

            if amount is None or not unit:
                raise ValueError("Configuración relativa inválida en UpdateBehavior: faltan amount o unit.")

            try:
                amount = abs(int(amount))
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Configuración relativa inválida en UpdateBehavior: {value}") from exc

            unit_aliases = {
                "day": "days",
                "days": "days",
                "d": "days",
                "week": "weeks",
                "weeks": "weeks",
                "w": "weeks",
                "hour": "hours",
                "hours": "hours",
                "h": "hours",
                "month": "months",
                "months": "months",
                "mon": "months",
                "minute": "minutes",
                "minutes": "minutes",
                "min": "minutes",
            }
            normalized_unit = unit_aliases.get(unit)
            if normalized_unit is None:
                raise ValueError(f"Unidad relativa no soportada en UpdateBehavior: {unit}")

            positive_direction = direction in {"future", "ahead", "after", "plus", "forward", "adelante"}
            current_timestamp = pd.Timestamp.now()
            if normalized_unit == "months":
                offset = pd.DateOffset(months=amount)
            else:
                offset = pd.Timedelta(**{normalized_unit: amount})

            resolved_timestamp = current_timestamp + offset if positive_direction else current_timestamp - offset
            return _format_period_boundary(resolved_timestamp)

        raise ValueError(f"Configuración de fecha no soportada en UpdateBehavior: {value}")

    string_value = str(value).strip()
    if not string_value:
        return None

    timestamp = pd.to_datetime(string_value, errors="coerce")
    if pd.isna(timestamp):
        raise ValueError(f"Fecha inválida en UpdateBehavior: {value}")

    return _format_period_boundary(timestamp)


def _build_period_filters(job_config):
    period_column = _normalize_period_column(job_config.get("columna_periodo"))
    fecha_base = _normalize_period_boundary(job_config.get("fecha_base"))
    fecha_tope = _normalize_period_boundary(job_config.get("fecha_tope"))

    if not period_column:
        if fecha_base or fecha_tope:
            raise ValueError("Si se define fecha_base o fecha_tope, columna_periodo es obligatoria.")
        return []

    filters = []
    if fecha_base:
        filters.append(f"{period_column} >= {fecha_base}")
    if fecha_tope:
        filters.append(f"{period_column} <= {fecha_tope}")
    return filters


def build_job_query(table_name, job_config=None):
    query_path_info = netlink.get_query_real_path(table_name)
    if not isinstance(query_path_info, tuple):
        raise ValueError(query_path_info)

    query_path, _ = query_path_info
    base_query = get_query(query_path)
    resolved_job_config = job_config if job_config is not None else get_job_config(table_name)
    period_filters = _build_period_filters(resolved_job_config)

    if not period_filters:
        return base_query

    return set_date_range(base_query, period_filters)


def _get_job_rows():
    jobs_df = get_jobs()
    if not isinstance(jobs_df, pd.DataFrame) or jobs_df.empty:
        return []
    if "TableName" not in jobs_df.columns or "UpdateBehavior" not in jobs_df.columns:
        return []

    filtered_jobs = jobs_df.dropna(subset=["UpdateBehavior"])
    normalized_behavior = filtered_jobs["UpdateBehavior"].astype(str).str.strip()
    null_like_values = {"", "null", "none", "nan", "nat"}
    filtered_jobs = filtered_jobs[~normalized_behavior.str.lower().isin(null_like_values)]
    return filtered_jobs[["TableName", "UpdateBehavior"]].to_dict("records")


def load_jobs(scheduler):
    global _job_config_cache

    existing_job_ids = {job.id for job in scheduler.get_jobs() if job.id.startswith("netsuite_upsert::")}
    current_job_ids = set()

    for row in _get_job_rows():
        table_name = str(row["TableName"]).strip()
        try:
            job_config = _normalize_job_json(row["UpdateBehavior"])
            trigger_type, trigger_args = _extract_trigger(job_config)
            job_id = _build_job_id(table_name)
            desired_signature = _build_job_signature(table_name, trigger_type, trigger_args, job_config)

            existing_job = scheduler.get_job(job_id)
            if existing_job is not None and _job_config_cache.get(job_id) == desired_signature:
                current_job_ids.add(job_id)
                continue

            scheduler.add_job(
                run_update_job,
                trigger_type,
                id=job_id,
                args=[table_name],
                replace_existing=True,
                max_instances=1,
                coalesce=True,
                misfire_grace_time=300,
                **trigger_args,
            )
            _job_config_cache[job_id] = desired_signature
            current_job_ids.add(job_id)
        except Exception as exc:
            print(f"Error cargando job de upsert para {table_name}: {exc}")

    for job_id in existing_job_ids - current_job_ids:
        scheduler.remove_job(job_id)
        _job_config_cache.pop(job_id, None)

    return scheduler.get_jobs()


def refresh_scheduler_jobs():
    if _scheduler is None:
        return []
    return load_jobs(_scheduler)


def _count_upsert_jobs(scheduler):
    return sum(1 for job in scheduler.get_jobs() if str(job.id).startswith("netsuite_upsert::"))


def start_scheduler(reload_interval_seconds=30):
    global _scheduler

    if _scheduler is None:
        _scheduler = BackgroundScheduler()
        _scheduler.start()
        register_notification_listeners()
        _scheduler.add_job(
            reload_notification_listeners,
            "interval",
            seconds=max(30, reload_interval_seconds),
            id=_NOTIFICATION_RELOAD_JOB_ID,
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=30,
        )
        _scheduler.add_job(
            refresh_scheduler_jobs,
            "interval",
            seconds=reload_interval_seconds,
            id=_AUTO_RELOAD_JOB_ID,
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=30,
        )

    load_jobs(_scheduler)
    return _scheduler


def stop_scheduler():
    global _scheduler

    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None

@notificable("scrava_link_upsert_complete")
def run_update_job(table_name):
    start_time = datetime.now()
    print(f"Ejecutando job de upsert para {table_name} a las {start_time}")
    job_config = get_job_config(table_name)
    query = build_job_query(table_name, job_config)
    #print(f"Query construida para {table_name}: {query}")
    inserted_rows = upsert_data(table_name, query)
    end_time = datetime.now()
    duration = end_time - start_time
    print(f"Upsert completado para {table_name}. Filas cargadas en staging: {inserted_rows}. Duración: {duration}")
    return f"Upsert completado para {table_name}. Filas cargadas en staging: {inserted_rows}. Duración: {duration}"


def run_scheduler_forever(reload_interval_seconds=30):
    scheduler = start_scheduler(reload_interval_seconds=reload_interval_seconds)
    total_jobs = len(scheduler.get_jobs())
    upsert_jobs = _count_upsert_jobs(scheduler)
    internal_jobs = total_jobs - upsert_jobs
    print(
        f"Scheduler NetsuiteLink iniciado. "
        f"Jobs de upsert: {upsert_jobs}, jobs internos: {internal_jobs}, total: {total_jobs}."
    )

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        stop_scheduler()
        print("Scheduler NetsuiteLink detenido.")


def open_scheduler_in_new_window():
    script_path = Path(__file__).resolve()
    creation_flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    return subprocess.Popen(
        [sys.executable, str(script_path)],
        cwd=str(BASE_DIR),
        creationflags=creation_flags,
    )


if __name__ == "__main__":
    run_scheduler_forever()
   
   
