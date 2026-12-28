from __future__ import annotations

import hashlib
import hmac
import os
import random
import secrets
import sqlite3
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover
    psycopg = None
    dict_row = None
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DB_PATH = BASE_DIR / "data.db"
DB_PATH = Path(os.environ.get("SUPERBALON_DB_PATH", str(DEFAULT_DB_PATH)))
DATABASE_URL = os.environ.get("DATABASE_URL")


def _is_production_environment() -> bool:
    return bool(
        os.environ.get("RAILWAY_ENVIRONMENT")
        or os.environ.get("RENDER")
        or os.environ.get("APP_ENV") == "production"
    )


if _is_production_environment() and not DATABASE_URL:
    print(
        "WARNING: DATABASE_URL no está configurada en producción. "
        "La app va a usar SQLite local hasta que la base persistente esté conectada."
    )

if _is_production_environment() and DATABASE_URL and psycopg is None:
    print(
        "WARNING: psycopg no está disponible. "
        "La app va a usar SQLite local aunque el entorno sea de producción."
    )

USE_POSTGRES = bool(DATABASE_URL and psycopg is not None)

frontend_candidates = [
    BASE_DIR / "frontend",
    BASE_DIR.parent / "frontend",
]
FRONTEND_DIR = next((candidate for candidate in frontend_candidates if candidate.exists()), frontend_candidates[0])

if not FRONTEND_DIR.exists():
    raise RuntimeError(f"Frontend directory not found. Checked: {[str(path) for path in frontend_candidates]}")

app = FastAPI(title="SuperBalon MVP", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# Contexto activo (grupo/temporada) POR DISPOSITIVO: el cliente lo guarda en su
# localStorage y lo manda en cada request vía headers. Nunca se guarda global en
# el servidor, así dos grupos usando la app a la vez no se pisan.
GROUP_HEADER = b"x-group-id"
SEASON_HEADER = b"x-season-id"
TOKEN_HEADER = b"x-group-token"
_requested_group_id: ContextVar[int] = ContextVar("requested_group_id", default=0)
_requested_season_id: ContextVar[int] = ContextVar("requested_season_id", default=0)
# Token que entrega el servidor al validar la contraseña del grupo.
_requested_group_token: ContextVar[str] = ContextVar("requested_group_token", default="")
# Sólo lo activa el panel de admin, para leer también los grupos invisibles.
_admin_read: ContextVar[bool] = ContextVar("admin_read", default=False)


def _parse_positive_int(raw: Any) -> int:
    try:
        parsed = int(str(raw).strip())
    except (TypeError, ValueError):
        return 0
    return parsed if parsed > 0 else 0


class DeviceContextMiddleware:
    """ASGI middleware que toma X-Group-Id / X-Season-Id y los deja en ContextVars."""

    def __init__(self, app: Any) -> None:
        self.inner_app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.inner_app(scope, receive, send)
            return
        headers = dict(scope.get("headers") or [])
        group_token = _requested_group_id.set(_parse_positive_int(headers.get(GROUP_HEADER, b"").decode("latin-1")))
        season_token = _requested_season_id.set(_parse_positive_int(headers.get(SEASON_HEADER, b"").decode("latin-1")))
        access_token = _requested_group_token.set(headers.get(TOKEN_HEADER, b"").decode("latin-1").strip())
        try:
            await self.inner_app(scope, receive, send)
        finally:
            _requested_group_id.reset(group_token)
            _requested_season_id.reset(season_token)
            _requested_group_token.reset(access_token)


app.add_middleware(DeviceContextMiddleware)


def normalize_query(query: str, params: Any) -> tuple[str, Any]:
    if not USE_POSTGRES:
        return query, params
    if params is None:
        return query, params
    return query.replace("?", "%s"), params


def get_conn():
    if USE_POSTGRES:
        conn = psycopg.connect(DATABASE_URL, autocommit=False)
        conn.row_factory = dict_row

        original_execute = conn.execute

        def execute(query: str, params: Any = None, *args: Any, **kwargs: Any):
            normalized_query, normalized_params = normalize_query(query, params)
            return original_execute(normalized_query, normalized_params, *args, **kwargs)

        conn.execute = execute
        return conn

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def last_insert_id(cursor: Any) -> Any:
    try:
        row = cursor.fetchone()
    except Exception:
        row = None

    if row is not None:
        if isinstance(row, dict):
            return row.get("id")
        return row[0]

    if hasattr(cursor, "lastrowid") and cursor.lastrowid is not None:
        return cursor.lastrowid
    return None


def ensure_column(table_name: str, column_name: str, column_sql: str, conn: Any | None = None) -> None:
    should_close = conn is None
    conn = conn or get_conn()
    try:
        if USE_POSTGRES:
            existing = conn.execute(
                "SELECT 1 FROM information_schema.columns WHERE table_schema = 'public' AND table_name = %s AND column_name = %s",
                (table_name, column_name),
            ).fetchone()
            if existing is None:
                conn.execute(f'ALTER TABLE "{table_name}" ADD COLUMN "{column_name}" {column_sql}')
            conn.commit()
            return

        columns = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
        if not any(column[1] == column_name for column in columns):
            conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_sql}")
        conn.commit()
    finally:
        if should_close:
            conn.close()


def _close_open_groups_once(conn: Any) -> None:
    """Limpieza única de la base de producción (2026-12-28).

    Borra los grupos vacíos sin contraseña y vuelve privado el que era de ejemplo,
    con una contraseña al azar que se consulta en el panel de admin.
    """
    flag = "closed_open_groups_2026_12_28"
    if conn.execute("SELECT 1 FROM settings WHERE key = ?", (flag,)).fetchone() is not None:
        return
    # Sólo la base de producción tiene este grupo con este id.
    if conn.execute("SELECT 1 FROM groups WHERE id = 2 AND name = 'AMIGOS DE SERGINHO'").fetchone() is None:
        return

    for group_id, name in ((1, "Mi grupo"), (4, "Gustavo"), (7, "Mi grupo"), (8, "Mi grupo")):
        empty = conn.execute(
            """
            SELECT 1 FROM groups g
            WHERE g.id = ? AND g.name = ? AND TRIM(COALESCE(g.password, '')) = ''
              AND NOT EXISTS (SELECT 1 FROM players WHERE group_id = g.id)
              AND NOT EXISTS (SELECT 1 FROM teams WHERE group_id = g.id)
              AND NOT EXISTS (SELECT 1 FROM matches WHERE group_id = g.id)
            """,
            (group_id, name),
        ).fetchone()
        if empty is not None:
            conn.execute("DELETE FROM seasons WHERE group_id = ?", (group_id,))
            conn.execute("DELETE FROM groups WHERE id = ?", (group_id,))

    conn.execute(
        "UPDATE groups SET password = ?, is_public = 0 WHERE id = 2 AND TRIM(COALESCE(password, '')) = ''",
        (secrets.token_hex(4),),
    )
    conn.execute("INSERT INTO settings (key, value) VALUES (?, 'done')", (flag,))


def init_db() -> None:
    with get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS groups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                password TEXT DEFAULT '',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS seasons (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                group_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(group_id) REFERENCES groups(id) ON DELETE CASCADE
            )
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS players (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                group_id INTEGER NOT NULL DEFAULT 1,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(name, group_id)
            )
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS teams (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                group_id INTEGER NOT NULL DEFAULT 1,
                season_id INTEGER NOT NULL DEFAULT 1,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS team_players (
                team_id INTEGER NOT NULL,
                player_id INTEGER NOT NULL,
                FOREIGN KEY(team_id) REFERENCES teams(id) ON DELETE CASCADE,
                FOREIGN KEY(player_id) REFERENCES players(id) ON DELETE CASCADE,
                UNIQUE(team_id, player_id)
            )
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS matches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                group_id INTEGER NOT NULL DEFAULT 1,
                season_id INTEGER NOT NULL DEFAULT 1,
                home_team_id INTEGER NOT NULL,
                away_team_id INTEGER NOT NULL,
                home_goals INTEGER NOT NULL DEFAULT 0,
                away_goals INTEGER NOT NULL DEFAULT 0,
                played_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(home_team_id) REFERENCES teams(id) ON DELETE CASCADE,
                FOREIGN KEY(away_team_id) REFERENCES teams(id) ON DELETE CASCADE,
                CHECK (home_team_id <> away_team_id)
            )
            """
        )

        defaults = {
            "season_name": "Temporada 2026",
            "tagline": "Pega la lista de amigos, arma equipos y seguí la tabla en segundos.",
            "brand": "SUPERBALON DE ORO",
        }
        for key, value in defaults.items():
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

        group_count = conn.execute("SELECT COUNT(*) AS total FROM groups").fetchone()["total"]
        if group_count == 0:
            group_cursor = conn.execute("INSERT INTO groups (name) VALUES (?) RETURNING id", ("Mi grupo",))
            default_group_id = last_insert_id(group_cursor)
            conn.execute(
                "INSERT INTO seasons (group_id, name) VALUES (?, ?)",
                (default_group_id, "Primer Temporada"),
            )

        if group_count == 0 or conn.execute("SELECT COUNT(*) FROM seasons").fetchone()[0] == 0:
            existing_group = conn.execute("SELECT id FROM groups ORDER BY id ASC LIMIT 1").fetchone()
            if existing_group:
                conn.execute(
                    "INSERT INTO seasons (group_id, name) VALUES (?, ?)",
                    (existing_group["id"], "Primer Temporada"),
                )

        ensure_column("groups", "password", "TEXT DEFAULT ''", conn)
        # NULL = grupo anterior a esta opción. Los que tenían contraseña esperaban
        # ser privados, así que quedan invisibles; el resto sigue visible.
        ensure_column("groups", "is_public", "INTEGER", conn)
        conn.execute(
            "UPDATE groups SET is_public = CASE WHEN TRIM(COALESCE(password, '')) = '' THEN 1 ELSE 0 END WHERE is_public IS NULL"
        )
        conn.execute(
            "INSERT INTO settings (key, value) VALUES ('auth_secret', ?) ON CONFLICT(key) DO NOTHING",
            (secrets.token_hex(32),),
        )
        ensure_column("players", "group_id", "INTEGER NOT NULL DEFAULT 1", conn)
        ensure_column("teams", "group_id", "INTEGER NOT NULL DEFAULT 1", conn)
        ensure_column("teams", "season_id", "INTEGER NOT NULL DEFAULT 1", conn)
        # 0 = equipo de una fecha anterior: no se lista, pero sus partidos siguen sumando.
        ensure_column("teams", "active", "INTEGER NOT NULL DEFAULT 1", conn)
        ensure_column("matches", "group_id", "INTEGER NOT NULL DEFAULT 1", conn)
        ensure_column("matches", "season_id", "INTEGER NOT NULL DEFAULT 1", conn)
        ensure_column("matches", "location", "TEXT DEFAULT ''", conn)
        ensure_column("matches", "notes", "TEXT DEFAULT ''", conn)

        conn.execute(
            "UPDATE players SET group_id = COALESCE(group_id, 1) WHERE group_id IS NULL"
        )
        conn.execute(
            "UPDATE teams SET group_id = COALESCE(group_id, 1), season_id = COALESCE(season_id, 1) WHERE group_id IS NULL OR season_id IS NULL"
        )
        conn.execute(
            "UPDATE matches SET group_id = COALESCE(group_id, 1), season_id = COALESCE(season_id, 1) WHERE group_id IS NULL OR season_id IS NULL"
        )

        _close_open_groups_once(conn)
        conn.commit()


@app.on_event("startup")
def startup_event() -> None:
    init_db()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


def _stored_password(group: Any) -> str:
    return (group["password"] or "").strip()


def _fetch_group(group_id: int) -> Any:
    if group_id <= 0:
        return None
    with get_conn() as conn:
        return conn.execute("SELECT id, name, password, is_public FROM groups WHERE id = ?", (group_id,)).fetchone()


def group_token(group: Any) -> str:
    """Token de acceso del grupo. Depende de la contraseña: si cambia, deja de valer."""
    with get_conn() as conn:
        secret = conn.execute("SELECT value FROM settings WHERE key = 'auth_secret'").fetchone()["value"]
    message = f"{group['id']}:{_stored_password(group)}"
    return hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()


def can_edit_group(group: Any) -> bool:
    if group is None:
        return False
    if not _stored_password(group):
        return True
    return hmac.compare_digest(_requested_group_token.get().encode(), group_token(group).encode())


def can_read_group(group: Any) -> bool:
    if group is None:
        return False
    return bool(group["is_public"]) or _admin_read.get() or can_edit_group(group)


def get_current_group_id() -> int:
    """Grupo del request, o 0 si no existe o es invisible y no trae un token válido."""
    group = _fetch_group(_requested_group_id.get())
    return int(group["id"]) if can_read_group(group) else 0


def require_group_id() -> int:
    group_id = get_current_group_id()
    if group_id <= 0:
        raise HTTPException(status_code=400, detail="Elegí un grupo y una temporada antes de continuar")
    return group_id


def require_editor_group_id() -> int:
    group_id = require_group_id()
    if not can_edit_group(_fetch_group(group_id)):
        raise HTTPException(status_code=403, detail="Para modificar este grupo necesitás la contraseña")
    return group_id


def require_season_id() -> int:
    require_group_id()
    season_id = get_current_season_id()
    if season_id <= 0:
        raise HTTPException(status_code=400, detail="Elegí un grupo y una temporada antes de continuar")
    return season_id


def get_group_name(group_id: int | None = None) -> str:
    current_group_id = group_id if group_id is not None else get_current_group_id()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT name FROM groups WHERE id = ?",
            (current_group_id,),
        ).fetchone()
    return row["name"] if row else "Mi grupo"


def get_current_season_id() -> int:
    current_group_id = get_current_group_id()
    if current_group_id <= 0:
        return 0
    season_id = _requested_season_id.get()
    with get_conn() as conn:
        if season_id > 0:
            season = conn.execute(
                "SELECT id FROM seasons WHERE id = ? AND group_id = ?",
                (season_id, current_group_id),
            ).fetchone()
            if season is not None:
                return int(season["id"])
        # Sin temporada (o una que no es de este grupo): la primera del grupo.
        fallback = conn.execute(
            "SELECT id FROM seasons WHERE group_id = ? ORDER BY id ASC LIMIT 1",
            (current_group_id,),
        ).fetchone()
        if fallback is None:
            return 0
        return int(fallback["id"])


def get_season_name(season_id: int | None = None) -> str:
    current_group_id = get_current_group_id()
    season_value = season_id if season_id is not None else get_current_season_id()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT name FROM seasons WHERE id = ? AND group_id = ?",
            (season_value, current_group_id),
        ).fetchone()
    return row["name"] if row else "Primer Temporada"


@app.get("/config")
def get_config() -> dict[str, Any]:
    with get_conn() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    data = {row["key"]: row["value"] for row in rows}
    current_group_id = get_current_group_id()
    current_season_id = get_current_season_id()
    group = _fetch_group(current_group_id)
    return {
        "brand": data.get("brand", "SuperBalon"),
        "season_name": get_season_name(current_season_id),
        "tagline": data.get("tagline", "Liga casual de amigos"),
        "group_name": get_group_name(current_group_id),
        "current_group_id": current_group_id,
        "current_season_id": current_season_id,
        "can_edit": can_edit_group(group),
        "is_public": bool(group and group["is_public"]),
        "has_password": bool(group and _stored_password(group)),
    }


@app.post("/config")
def update_config(payload: dict[str, Any]) -> dict[str, Any]:
    season_name = (payload.get("season_name") or "").strip()
    current_group_id = payload.get("current_group_id")
    current_season_id = payload.get("current_season_id")

    def parse_non_negative_int(value: Any, field_name: str) -> int:
        if value is None or value == "":
            raise HTTPException(status_code=400, detail=f"{field_name} requerido")
        try:
            parsed = int(value)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=f"{field_name} inválido") from exc
        if parsed < 0:
            raise HTTPException(status_code=400, detail=f"{field_name} inválido")
        return parsed

    # El grupo/temporada activos ya no se guardan en el servidor: si vienen en el
    # body sólo se usan para resolver/validar el contexto de ESTE request (el
    # cliente los guarda en su dispositivo con lo que devuelve la respuesta).
    if current_group_id is not None and current_group_id != "":
        group_id = parse_non_negative_int(current_group_id, "current_group_id")
        _requested_group_id.set(group_id)
        if current_season_id is None or current_season_id == "":
            _requested_season_id.set(0)
    if current_season_id is not None and current_season_id != "":
        season_id = parse_non_negative_int(current_season_id, "current_season_id")
        _requested_season_id.set(season_id)

    # "brand" y "tagline" son globales para todos los grupos: no se editan por API.
    if season_name:
        editor_group_id = require_editor_group_id()
        selected_season_id = get_current_season_id()
        with get_conn() as conn:
            conn.execute(
                "UPDATE seasons SET name = ? WHERE id = ? AND group_id = ?",
                (season_name, selected_season_id, editor_group_id),
            )
            conn.commit()

    return get_config()


@app.get("/players")
def get_players() -> list[dict[str, Any]]:
    current_group_id = get_current_group_id()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, name FROM players WHERE group_id = ? ORDER BY name ASC",
            (current_group_id,),
        ).fetchall()
    return [dict(row) for row in rows]


@app.post("/players")
def create_player(payload: dict[str, str]) -> dict[str, Any]:
    name = (payload.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="El nombre no puede estar vacío")

    current_group_id = require_editor_group_id()
    with get_conn() as conn:
        try:
            cursor = conn.execute(
                "INSERT INTO players (name, group_id) VALUES (?, ?)",
                (name, current_group_id),
            )
            conn.commit()
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=400, detail="Ese jugador ya existe en este grupo") from None
        except Exception as exc:  # pragma: no cover - PostgreSQL path
            if psycopg is not None and isinstance(exc, psycopg.IntegrityError):
                raise HTTPException(status_code=400, detail="Ese jugador ya existe en este grupo") from None
            raise

    return {"id": last_insert_id(cursor), "name": name, "group_id": current_group_id}


@app.delete("/players/{player_id}")
def delete_player(player_id: int) -> dict[str, str | int]:
    current_group_id = require_editor_group_id()
    with get_conn() as conn:
        player = conn.execute(
            "SELECT id FROM players WHERE id = ? AND group_id = ?",
            (player_id, current_group_id),
        ).fetchone()
        if player is None:
            raise HTTPException(status_code=404, detail="Jugador no encontrado")

        conn.execute("DELETE FROM team_players WHERE player_id = ?", (player_id,))
        conn.execute("DELETE FROM players WHERE id = ? AND group_id = ?", (player_id, current_group_id))
        conn.commit()
    return {"status": "player_removed", "player_id": player_id}


@app.delete("/players")
def delete_players() -> dict[str, str]:
    current_group_id = require_editor_group_id()
    with get_conn() as conn:
        team_ids = conn.execute(
            "SELECT id FROM teams WHERE group_id = ?",
            (current_group_id,),
        ).fetchall()
        if team_ids:
            team_ids_list = [row["id"] for row in team_ids]
            placeholders = ", ".join("?" for _ in team_ids_list)
            conn.execute(f"DELETE FROM team_players WHERE team_id IN ({placeholders})", team_ids_list)
            conn.execute(f"DELETE FROM matches WHERE group_id = ?", (current_group_id,))
            conn.execute(f"DELETE FROM teams WHERE group_id = ?", (current_group_id,))
        conn.execute("DELETE FROM players WHERE group_id = ?", (current_group_id,))
        conn.commit()
    return {"status": "all_players_removed"}


@app.get("/teams")
def get_teams() -> list[dict[str, Any]]:
    current_group_id = get_current_group_id()
    current_season_id = get_current_season_id()
    with get_conn() as conn:
        team_rows = conn.execute(
            "SELECT id, name FROM teams WHERE group_id = ? AND season_id = ? AND active = 1 ORDER BY id",
            (current_group_id, current_season_id),
        ).fetchall()

        result: list[dict[str, Any]] = []
        for team in team_rows:
            members = conn.execute(
                """
                SELECT p.id, p.name
                FROM team_players tp
                INNER JOIN players p ON p.id = tp.player_id
                WHERE tp.team_id = ?
                ORDER BY p.name ASC
                """,
                (team["id"],),
            ).fetchall()
            result.append({
                "id": team["id"],
                "name": team["name"],
                "players": [dict(member) for member in members],
            })
    return result


@app.post("/teams/generate")
def generate_teams(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    data = payload or {}
    team_size = int(data.get("team_size") or 2)
    current_group_id = require_editor_group_id()
    current_season_id = require_season_id()
    if team_size < 1:
        raise HTTPException(status_code=400, detail="El tamaño del equipo debe ser mayor a 0")

    with get_conn() as conn:
        players = conn.execute(
            "SELECT id, name FROM players WHERE group_id = ? ORDER BY name ASC",
            (current_group_id,),
        ).fetchall()
        if len(players) < 2:
            raise HTTPException(status_code=400, detail="Necesitás al menos 2 jugadores para armar equipos")

        # Los equipos anteriores que ya jugaron se archivan: la tabla y el historial
        # salen de sus partidos. Sólo se borran los que nunca jugaron.
        season_scope = (current_group_id, current_season_id)
        conn.execute("UPDATE teams SET active = 0 WHERE group_id = ? AND season_id = ?", season_scope)
        unplayed = (
            "SELECT id FROM teams WHERE group_id = ? AND season_id = ? AND active = 0"
            " AND NOT EXISTS (SELECT 1 FROM matches m WHERE m.home_team_id = teams.id OR m.away_team_id = teams.id)"
        )
        conn.execute(f"DELETE FROM team_players WHERE team_id IN ({unplayed})", season_scope)
        conn.execute(f"DELETE FROM teams WHERE id IN ({unplayed})", season_scope)

        shuffled = [row for row in players]
        random.shuffle(shuffled)

        teams: list[dict[str, Any]] = []
        current_team: list[sqlite3.Row] = []
        for player in shuffled:
            current_team.append(player)
            if len(current_team) == team_size:
                teams.append(current_team)
                current_team = []

        if current_team:
            teams.append(current_team)

        if not teams:
            raise HTTPException(status_code=400, detail="No se pudieron generar equipos")

        for index, squad in enumerate(teams, start=1):
            team_name = f"Equipo {index}"
            cursor = conn.execute(
                "INSERT INTO teams (name, group_id, season_id) VALUES (?, ?, ?)",
                (team_name, current_group_id, current_season_id),
            )
            team_id = last_insert_id(cursor)
            for player in squad:
                conn.execute(
                    "INSERT INTO team_players (team_id, player_id) VALUES (?, ?)",
                    (team_id, player["id"]),
                )

        conn.commit()

    return {"status": "teams_generated", "count": len(teams)}


@app.get("/matches")
def get_matches() -> list[dict[str, Any]]:
    current_group_id = get_current_group_id()
    current_season_id = get_current_season_id()
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT m.id, m.home_team_id, m.away_team_id, m.home_goals, m.away_goals,
                   ht.name AS home_name, at.name AS away_name, m.played_at, m.location, m.notes
            FROM matches m
            INNER JOIN teams ht ON ht.id = m.home_team_id
            INNER JOIN teams at ON at.id = m.away_team_id
            WHERE m.group_id = ? AND m.season_id = ?
            ORDER BY m.played_at DESC, m.id DESC
            """,
            (current_group_id, current_season_id),
        ).fetchall()

        result: list[dict[str, Any]] = []
        for row in rows:
            home_players = conn.execute(
                "SELECT p.name FROM team_players tp INNER JOIN players p ON p.id = tp.player_id WHERE tp.team_id = ? ORDER BY p.name ASC",
                (row["home_team_id"],),
            ).fetchall()
            away_players = conn.execute(
                "SELECT p.name FROM team_players tp INNER JOIN players p ON p.id = tp.player_id WHERE tp.team_id = ? ORDER BY p.name ASC",
                (row["away_team_id"],),
            ).fetchall()

            match = dict(row)
            match["home_players"] = [player["name"] for player in home_players]
            match["away_players"] = [player["name"] for player in away_players]
            result.append(match)

    return result


@app.post("/matches")
def add_match(payload: dict[str, Any]) -> dict[str, Any]:
    current_group_id = require_editor_group_id()
    current_season_id = require_season_id()
    home_team_id = int(payload.get("home_team_id") or 0)
    away_team_id = int(payload.get("away_team_id") or 0)
    home_goals = int(payload.get("home_goals") or 0)
    away_goals = int(payload.get("away_goals") or 0)
    match_date = (payload.get("match_date") or payload.get("played_at") or "").strip()
    location = (payload.get("location") or "").strip()
    notes = (payload.get("notes") or "").strip()

    if home_team_id == away_team_id:
        raise HTTPException(status_code=400, detail="El equipo local y visitante no pueden ser iguales")
    if home_goals < 0 or away_goals < 0:
        raise HTTPException(status_code=400, detail="Los goles no pueden ser negativos")

    with get_conn() as conn:
        exists = conn.execute(
            "SELECT 1 FROM teams WHERE id IN (?, ?) AND group_id = ? AND season_id = ? AND active = 1",
            (home_team_id, away_team_id, current_group_id, current_season_id),
        ).fetchall()
        if len(exists) != 2:
            raise HTTPException(status_code=400, detail="Uno o ambos equipos no existen en la temporada actual")

        cursor = conn.execute(
            """
            INSERT INTO matches (group_id, season_id, home_team_id, away_team_id, home_goals, away_goals, played_at, location, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (current_group_id, current_season_id, home_team_id, away_team_id, home_goals, away_goals, match_date, location, notes),
        )
        conn.commit()

    return {"id": last_insert_id(cursor), "status": "match_saved"}


@app.get("/standings")
def get_standings() -> list[dict[str, Any]]:
    current_group_id = get_current_group_id()
    current_season_id = get_current_season_id()
    with get_conn() as conn:
        player_rows = conn.execute(
            "SELECT id, name FROM players WHERE group_id = ? ORDER BY name ASC",
            (current_group_id,),
        ).fetchall()
        match_rows = conn.execute(
            """
            SELECT home_team_id, away_team_id, home_goals, away_goals
            FROM matches
            WHERE group_id = ? AND season_id = ?
            ORDER BY id ASC
            """,
            (current_group_id, current_season_id),
        ).fetchall()

        standings: list[dict[str, Any]] = []
        for player in player_rows:
            stats = {
                "player_id": player["id"],
                "player_name": player["name"],
                "played": 0,
                "wins": 0,
                "draws": 0,
                "losses": 0,
                "goals_for": 0,
                "goals_against": 0,
                "goal_difference": 0,
                "points": 0,
            }

            for match in match_rows:
                home_team_id = match["home_team_id"]
                away_team_id = match["away_team_id"]
                home_goals = match["home_goals"]
                away_goals = match["away_goals"]

                home_players = conn.execute(
                    "SELECT player_id FROM team_players WHERE team_id = ?",
                    (home_team_id,),
                ).fetchall()
                away_players = conn.execute(
                    "SELECT player_id FROM team_players WHERE team_id = ?",
                    (away_team_id,),
                ).fetchall()

                home_player_ids = {row["player_id"] for row in home_players}
                away_player_ids = {row["player_id"] for row in away_players}

                if player["id"] in home_player_ids or player["id"] in away_player_ids:
                    stats["played"] += 1

                    if player["id"] in home_player_ids:
                        stats["goals_for"] += home_goals
                        stats["goals_against"] += away_goals
                        if home_goals > away_goals:
                            stats["wins"] += 1
                            stats["points"] += 3
                        elif home_goals < away_goals:
                            stats["losses"] += 1
                        else:
                            stats["draws"] += 1
                            stats["points"] += 1
                    else:
                        stats["goals_for"] += away_goals
                        stats["goals_against"] += home_goals
                        if away_goals > home_goals:
                            stats["wins"] += 1
                            stats["points"] += 3
                        elif away_goals < home_goals:
                            stats["losses"] += 1
                        else:
                            stats["draws"] += 1
                            stats["points"] += 1

            stats["goal_difference"] = stats["goals_for"] - stats["goals_against"]
            standings.append(stats)

        standings.sort(
            key=lambda item: (
                item["points"],
                item["goal_difference"],
                item["goals_for"],
                item["player_name"],
            ),
            reverse=True,
        )

        for index, row in enumerate(standings, start=1):
            row["position"] = index

        return standings


@app.get("/summary")
def get_summary() -> dict[str, Any]:
    standings = get_standings()
    champion = standings[0] if standings else None
    config = get_config()
    return {
        "brand": config["brand"],
        "season_name": config["season_name"],
        "tagline": config["tagline"],
        "total_players": len(get_players()),
        "total_teams": len(get_teams()),
        "total_matches": len(get_matches()),
        "champion": champion,
        "standings": standings,
    }


@app.get("/groups")
def get_groups() -> list[dict[str, Any]]:
    """Grupos visibles, más el del request si es invisible pero trae su token."""
    current_group_id = get_current_group_id()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, name, password, is_public FROM groups WHERE is_public = 1 OR id = ? ORDER BY id ASC",
            (current_group_id,),
        ).fetchall()
    return [
        {
            "id": row["id"],
            "name": row["name"],
            "has_password": bool(_stored_password(row)),
            "is_public": bool(row["is_public"]),
        }
        for row in rows
    ]


@app.post("/groups/login")
def login_group(payload: dict[str, Any]) -> dict[str, Any]:
    """Valida la contraseña y entrega el token. Acepta group_id o, para los grupos
    invisibles (que no se listan), group_name."""
    group_id = _parse_positive_int(payload.get("group_id"))
    group_name = str(payload.get("group_name") or "").strip()
    password = str(payload.get("password") or "").strip()

    if group_id > 0:
        group = _fetch_group(group_id)
        if group is None:
            raise HTTPException(status_code=404, detail="Grupo no encontrado")
        candidates = [group]
        error = "Contraseña incorrecta"
    elif group_name:
        with get_conn() as conn:
            rows = conn.execute("SELECT id, name, password, is_public FROM groups ORDER BY id ASC").fetchall()
        candidates = [row for row in rows if row["name"].strip().casefold() == group_name.casefold()]
        # Mismo mensaje exista o no: no revela qué grupos invisibles hay.
        error = "Nombre o contraseña incorrectos"
    else:
        raise HTTPException(status_code=400, detail="Grupo inválido")

    group = next(
        (
            row
            for row in candidates
            if not _stored_password(row) or hmac.compare_digest(_stored_password(row).encode(), password.encode())
        ),
        None,
    )
    if group is None:
        raise HTTPException(status_code=403, detail=error)

    with get_conn() as conn:
        season = conn.execute(
            "SELECT id FROM seasons WHERE group_id = ? ORDER BY id ASC LIMIT 1",
            (group["id"],),
        ).fetchone()

    return {
        "ok": True,
        "group_id": group["id"],
        "name": group["name"],
        "season_id": int(season["id"]) if season else 0,
        "token": group_token(group),
    }


def _validate_visibility(is_public: Any, has_password: bool) -> bool:
    if not isinstance(is_public, bool):
        raise HTTPException(status_code=400, detail="Visibilidad inválida")
    if not is_public and not has_password:
        raise HTTPException(status_code=400, detail="Un grupo invisible necesita contraseña")
    return is_public


@app.post("/groups")
def create_group(payload: dict[str, Any]) -> dict[str, Any]:
    name = str(payload.get("name") or "").strip() or "Mi grupo"
    password = str(payload.get("password") or "").strip()
    # Sólo quedan sin contraseña los grupos anteriores a esta regla (el de ejemplo).
    if not password:
        raise HTTPException(status_code=400, detail="El grupo necesita una contraseña")
    is_public = _validate_visibility(payload.get("is_public", False), True)
    with get_conn() as conn:
        cursor = conn.execute(
            "INSERT INTO groups (name, password, is_public) VALUES (?, ?, ?)",
            (name, password, int(is_public)),
        )
        group_id = last_insert_id(cursor)
        season_cursor = conn.execute(
            "INSERT INTO seasons (group_id, name) VALUES (?, ?)",
            (group_id, "Primer Temporada"),
        )
        conn.commit()
    return {
        "id": group_id,
        "name": name,
        "has_password": bool(password),
        "is_public": is_public,
        "season_id": last_insert_id(season_cursor),
        "token": group_token(_fetch_group(group_id)),
    }


@app.post("/groups/visibility")
def set_group_visibility(payload: dict[str, Any]) -> dict[str, Any]:
    group_id = require_editor_group_id()
    is_public = _validate_visibility(payload.get("is_public"), bool(_stored_password(_fetch_group(group_id))))
    with get_conn() as conn:
        conn.execute("UPDATE groups SET is_public = ? WHERE id = ?", (int(is_public), group_id))
        conn.commit()
    return {"group_id": group_id, "is_public": is_public}


@app.get("/seasons")
def get_seasons() -> list[dict[str, Any]]:
    current_group_id = get_current_group_id()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, group_id, name FROM seasons WHERE group_id = ? ORDER BY id ASC",
            (current_group_id,),
        ).fetchall()
    return [dict(row) for row in rows]


@app.post("/seasons")
def create_season(payload: dict[str, Any]) -> dict[str, Any]:
    requested_id = _parse_positive_int(payload.get("group_id"))
    if requested_id:
        _requested_group_id.set(requested_id)
    if get_current_group_id() <= 0:
        raise HTTPException(status_code=400, detail="Elegí un grupo antes de crear una temporada")
    group_id = require_editor_group_id()
    name = (payload.get("name") or "").strip() or "Primer Temporada"
    with get_conn() as conn:
        cursor = conn.execute(
            "INSERT INTO seasons (group_id, name) VALUES (?, ?) RETURNING id",
            (group_id, name),
        )
        season_id = last_insert_id(cursor)
        conn.commit()
    return {"id": season_id, "group_id": group_id, "name": name}


# ---------------------------------------------------------------------------
# Panel de admin (solo lectura). Se habilita definiendo ADMIN_TOKEN en el
# entorno; cada request tiene que mandar ese valor en el header X-Admin-Token.
# Reusa los mismos cálculos que ve cada grupo, fijando el contexto a mano.
# ---------------------------------------------------------------------------


def require_admin(x_admin_token: str | None) -> None:
    expected = os.environ.get("ADMIN_TOKEN", "").strip()
    if not expected:
        raise HTTPException(status_code=503, detail="Panel de admin deshabilitado: falta ADMIN_TOKEN en el servidor")
    if not x_admin_token or not hmac.compare_digest(x_admin_token.strip().encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Token de admin inválido")


@contextmanager
def _as_group(group_id: int, season_id: int = 0):
    group_token = _requested_group_id.set(group_id)
    season_token = _requested_season_id.set(season_id)
    admin_token = _admin_read.set(True)
    try:
        yield
    finally:
        _admin_read.reset(admin_token)
        _requested_group_id.reset(group_token)
        _requested_season_id.reset(season_token)


@app.get("/admin/api/groups")
def admin_list_groups(x_admin_token: str | None = Header(default=None)) -> list[dict[str, Any]]:
    require_admin(x_admin_token)
    with get_conn() as conn:
        groups = conn.execute("SELECT id, name, password, is_public, created_at FROM groups ORDER BY id ASC").fetchall()
        result: list[dict[str, Any]] = []
        for group in groups:
            gid = group["id"]
            players = conn.execute("SELECT COUNT(*) AS total FROM players WHERE group_id = ?", (gid,)).fetchone()["total"]
            seasons = conn.execute("SELECT COUNT(*) AS total FROM seasons WHERE group_id = ?", (gid,)).fetchone()["total"]
            match_stats = conn.execute(
                "SELECT COUNT(*) AS total, MAX(played_at) AS last_played FROM matches WHERE group_id = ?",
                (gid,),
            ).fetchone()
            result.append({
                "id": gid,
                "name": group["name"],
                "password": (group["password"] or "").strip(),
                "is_public": bool(group["is_public"]),
                "created_at": str(group["created_at"] or ""),
                "players": players,
                "seasons": seasons,
                "matches": match_stats["total"],
                "last_match": str(match_stats["last_played"] or ""),
            })
    return result


@app.get("/admin/api/groups/{group_id}")
def admin_group_detail(
    group_id: int,
    season_id: int = 0,
    x_admin_token: str | None = Header(default=None),
) -> dict[str, Any]:
    require_admin(x_admin_token)
    with get_conn() as conn:
        group = conn.execute("SELECT id, name, password, created_at FROM groups WHERE id = ?", (group_id,)).fetchone()
        if group is None:
            raise HTTPException(status_code=404, detail="Grupo no encontrado")
        seasons = [
            dict(row)
            for row in conn.execute(
                "SELECT id, name FROM seasons WHERE group_id = ? ORDER BY id ASC", (group_id,)
            ).fetchall()
        ]

    with _as_group(group_id, season_id):
        active_season_id = get_current_season_id()
        players = get_players()
        standings = get_standings()
        teams = get_teams()
        matches = get_matches()

    return {
        "group": {
            "id": group["id"],
            "name": group["name"],
            "password": (group["password"] or "").strip(),
            "created_at": str(group["created_at"] or ""),
        },
        "seasons": seasons,
        "season_id": active_season_id,
        "players": players,
        "standings": standings,
        "teams": teams,
        "matches": matches,
    }


app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="static")
