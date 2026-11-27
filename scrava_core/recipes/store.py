import hashlib
import json
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from scrava_core.runtime import resolve_runtime


RUNTIME = resolve_runtime()
DATA_DIR = RUNTIME.data_dir
DB_PATH = DATA_DIR / "source_recipes.db"
REFERENCES_DIR = DATA_DIR / "references"

REFERENCE_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
ALLOWED_REFERENCE_SUFFIXES = {".xlsx", ".xls", ".csv"}


@dataclass
class SaveResult:
    ok: bool
    version: int | None = None
    changed: bool = False
    conflict: bool = False
    message: str = ""


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _json_default(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return str(value)


def _dump(config: dict) -> str:
    return json.dumps(
        config or {},
        ensure_ascii=False,
        sort_keys=True,
        default=_json_default,
    )


def _load(value: str | None) -> dict:
    if not value:
        return {}
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return {}


def _get_connection() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(DB_PATH), timeout=15)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA busy_timeout=5000")
    _init_db(connection)
    return connection


def _init_db(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS source_recipe (
            table_name   TEXT PRIMARY KEY,
            mode         TEXT NOT NULL,
            config_json  TEXT NOT NULL,
            version      INTEGER NOT NULL DEFAULT 1,
            created_by   TEXT NOT NULL,
            created_at   TEXT NOT NULL,
            updated_by   TEXT NOT NULL,
            updated_at   TEXT NOT NULL,
            deleted_by   TEXT,
            deleted_at   TEXT
        );

        CREATE TABLE IF NOT EXISTS source_recipe_history (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            table_name   TEXT NOT NULL,
            version      INTEGER NOT NULL,
            action       TEXT NOT NULL,
            config_json  TEXT,
            user_email   TEXT NOT NULL,
            created_at   TEXT NOT NULL,
            note         TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_recipe_history
            ON source_recipe_history(table_name, version);

        CREATE TABLE IF NOT EXISTS reference_file (
            name         TEXT PRIMARY KEY,
            filename     TEXT NOT NULL,
            stored_name  TEXT NOT NULL,
            sha256       TEXT NOT NULL,
            size         INTEGER NOT NULL,
            uploaded_by  TEXT NOT NULL,
            uploaded_at  TEXT NOT NULL
        );
        """
    )
    connection.commit()


def _recipe_from_row(row: sqlite3.Row) -> dict:
    return {
        "table_name": row["table_name"],
        "mode": row["mode"],
        "config": _load(row["config_json"]),
        "version": row["version"],
        "created_by": row["created_by"],
        "created_at": row["created_at"],
        "updated_by": row["updated_by"],
        "updated_at": row["updated_at"],
        "deleted_by": row["deleted_by"],
        "deleted_at": row["deleted_at"],
    }


def get_recipe(table_name: str) -> dict | None:
    """Devuelve la receta activa de una tabla, o None si no existe."""
    with closing(_get_connection()) as connection:
        row = connection.execute(
            "SELECT * FROM source_recipe WHERE table_name = ? AND deleted_at IS NULL",
            (table_name,),
        ).fetchone()
    return _recipe_from_row(row) if row else None


def get_recipe_including_deleted(table_name: str) -> dict | None:
    with closing(_get_connection()) as connection:
        row = connection.execute(
            "SELECT * FROM source_recipe WHERE table_name = ?",
            (table_name,),
        ).fetchone()
    return _recipe_from_row(row) if row else None


def _insert_history(
    connection: sqlite3.Connection,
    table_name: str,
    version: int,
    action: str,
    config_json: str,
    user_email: str,
    note: str | None,
) -> None:
    connection.execute(
        """
        INSERT INTO source_recipe_history
            (table_name, version, action, config_json, user_email, created_at, note)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (table_name, version, action, config_json, user_email, _now(), note),
    )


def save_recipe(
    table_name: str,
    mode: str,
    config: dict,
    user_email: str,
    note: str | None = None,
    expected_version: int | None = None,
    action: str = "updated",
) -> SaveResult:
    """Crea o actualiza una receta con historial y bloqueo optimista."""
    if not table_name:
        return SaveResult(ok=False, message="Falta la tabla destino.")
    if not user_email:
        return SaveResult(ok=False, message="Falta el usuario que guarda.")

    config_json = _dump(config)

    with closing(_get_connection()) as connection:
        row = connection.execute(
            "SELECT * FROM source_recipe WHERE table_name = ?", (table_name,)
        ).fetchone()

        if row is not None:
            current_version = int(row["version"])
            if expected_version is not None and current_version != int(expected_version):
                return SaveResult(
                    ok=False,
                    conflict=True,
                    version=current_version,
                    message=(
                        f"La receta fue modificada por {row['updated_by']} "
                        f"el {row['updated_at']} (version {current_version})."
                    ),
                )

            if (
                row["deleted_at"] is None
                and row["config_json"] == config_json
                and row["mode"] == mode
            ):
                return SaveResult(
                    ok=True,
                    version=current_version,
                    changed=False,
                    message="Sin cambios.",
                )

            new_version = current_version + 1
            connection.execute(
                """
                UPDATE source_recipe
                SET mode = ?, config_json = ?, version = ?, updated_by = ?,
                    updated_at = ?, deleted_by = NULL, deleted_at = NULL
                WHERE table_name = ?
                """,
                (mode, config_json, new_version, user_email, _now(), table_name),
            )
            history_action = action if action in {"updated", "restored"} else "updated"
            _insert_history(
                connection, table_name, new_version, history_action,
                config_json, user_email, note,
            )
            connection.commit()
            return SaveResult(
                ok=True,
                version=new_version,
                changed=True,
                message=f"Receta guardada (v{new_version}).",
            )

        connection.execute(
            """
            INSERT INTO source_recipe
                (table_name, mode, config_json, version, created_by, created_at,
                 updated_by, updated_at)
            VALUES (?, ?, ?, 1, ?, ?, ?, ?)
            """,
            (table_name, mode, config_json, user_email, _now(), user_email, _now()),
        )
        _insert_history(connection, table_name, 1, "created", config_json, user_email, note)
        connection.commit()

    return SaveResult(ok=True, version=1, changed=True, message="Receta creada (v1).")


def delete_recipe(table_name: str, user_email: str, note: str | None = None) -> SaveResult:
    """Marca la receta como eliminada sin perder el historial."""
    if not user_email:
        return SaveResult(ok=False, message="Falta el usuario que elimina.")

    with closing(_get_connection()) as connection:
        row = connection.execute(
            "SELECT * FROM source_recipe WHERE table_name = ?", (table_name,)
        ).fetchone()
        if row is None or row["deleted_at"] is not None:
            return SaveResult(ok=True, changed=False, message="La receta ya no estaba activa.")

        now = _now()
        connection.execute(
            "UPDATE source_recipe SET deleted_by = ?, deleted_at = ? WHERE table_name = ?",
            (user_email, now, table_name),
        )
        _insert_history(
            connection, table_name, int(row["version"]), "deleted",
            row["config_json"], user_email, note,
        )
        connection.commit()

    return SaveResult(ok=True, version=int(row["version"]), changed=True, message="Receta eliminada.")


def list_history(table_name: str) -> list:
    with closing(_get_connection()) as connection:
        rows = connection.execute(
            """
            SELECT id, version, action, user_email, created_at, note
            FROM source_recipe_history
            WHERE table_name = ?
            ORDER BY id DESC
            """,
            (table_name,),
        ).fetchall()
    return [dict(row) for row in rows]


def get_version(table_name: str, version: int) -> dict | None:
    with closing(_get_connection()) as connection:
        row = connection.execute(
            """
            SELECT * FROM source_recipe_history
            WHERE table_name = ? AND version = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (table_name, int(version)),
        ).fetchone()
    if row is None:
        return None
    return {
        "version": row["version"],
        "action": row["action"],
        "config": _load(row["config_json"]),
        "user_email": row["user_email"],
        "created_at": row["created_at"],
        "note": row["note"],
    }


def restore_version(
    table_name: str,
    version: int,
    user_email: str,
    note: str | None = None,
    expected_version: int | None = None,
) -> SaveResult:
    """Restaura una version anterior como una modificacion nueva."""
    snapshot = get_version(table_name, version)
    if snapshot is None:
        return SaveResult(ok=False, message=f"No existe la version {version}.")

    config = snapshot["config"]
    mode = config.get("mode") or "mapping"
    restore_note = f"Restaurada v{version}"
    if note:
        restore_note = f"{restore_note}. {note}"

    return save_recipe(
        table_name=table_name,
        mode=mode,
        config=config,
        user_email=user_email,
        note=restore_note,
        expected_version=expected_version,
        action="restored",
    )


def save_reference(name: str, filename: str, content: bytes, user_email: str) -> dict:
    """Guarda un archivo de referencia asociado a un nombre logico."""
    name = (name or "").strip()
    if not REFERENCE_NAME_RE.match(name):
        raise ValueError("El nombre de referencia solo admite letras, numeros, guion y guion bajo.")
    if not content:
        raise ValueError("El archivo de referencia esta vacio.")

    suffix = Path(filename or "").suffix.lower()
    if suffix not in ALLOWED_REFERENCE_SUFFIXES:
        suffix = ".xlsx"

    REFERENCES_DIR.mkdir(parents=True, exist_ok=True)
    for previous in REFERENCES_DIR.glob(f"{name}.*"):
        previous.unlink(missing_ok=True)

    stored_name = f"{name}{suffix}"
    target = REFERENCES_DIR / stored_name
    target.write_bytes(content)

    digest = hashlib.sha256(content).hexdigest()
    now = _now()

    with closing(_get_connection()) as connection:
        connection.execute(
            """
            INSERT INTO reference_file
                (name, filename, stored_name, sha256, size, uploaded_by, uploaded_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                filename = excluded.filename,
                stored_name = excluded.stored_name,
                sha256 = excluded.sha256,
                size = excluded.size,
                uploaded_by = excluded.uploaded_by,
                uploaded_at = excluded.uploaded_at
            """,
            (name, filename or stored_name, stored_name, digest, len(content), user_email, now),
        )
        connection.commit()

    return {
        "name": name,
        "filename": filename or stored_name,
        "stored_name": stored_name,
        "sha256": digest,
        "size": len(content),
        "uploaded_by": user_email,
        "uploaded_at": now,
        "path": str(target),
    }


def get_reference(name: str) -> dict | None:
    with closing(_get_connection()) as connection:
        row = connection.execute(
            "SELECT * FROM reference_file WHERE name = ?", (name,)
        ).fetchone()
    if row is None:
        return None
    return {**dict(row), "path": str(REFERENCES_DIR / row["stored_name"])}


def list_references() -> list:
    with closing(_get_connection()) as connection:
        rows = connection.execute(
            "SELECT * FROM reference_file ORDER BY name"
        ).fetchall()
    return [{**dict(row), "path": str(REFERENCES_DIR / row["stored_name"])} for row in rows]


def delete_reference(name: str) -> bool:
    reference = get_reference(name)
    if reference is None:
        return False
    Path(reference["path"]).unlink(missing_ok=True)
    with closing(_get_connection()) as connection:
        connection.execute("DELETE FROM reference_file WHERE name = ?", (name,))
        connection.commit()
    return True
