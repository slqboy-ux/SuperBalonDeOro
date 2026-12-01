from __future__ import annotations

import hmac
import os
import random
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
_requested_group_id: ContextVar[int] = ContextVar("requested_group_id", default=0)
_requested_season_id: ContextVar[int] = ContextVar("requested_season_id", default=0)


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
        try:
            await self.inner_app(scope, receive, send)
        finally:
            _requested_group_id.reset(group_token)
            _requested_season_id.reset(season_token)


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
        ensure_column("players", "group_id", "INTEGER NOT NULL DEFAULT 1", conn)
        ensure_column("teams", "group_id", "INTEGER NOT NULL DEFAULT 1", conn)
        ensure_column("teams", "season_id", "INTEGER NOT NULL DEFAULT 1", conn)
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

        conn.commit()


@app.on_event("startup")
def startup_event() -> None:
    init_db()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


def get_current_group_id() -> int:
    group_id = _requested_group_id.get()
    if group_id <= 0:
        return 0
    with get_conn() as conn:
        row = conn.execute("SELECT id FROM groups WHERE id = ?", (group_id,)).fetchone()
    return group_id if row is not None else 0


def require_group_id() -> int:
    group_id = get_current_group_id()
    if group_id <= 0:
        raise HTTPException(status_code=400, detail="Elegí un grupo y una temporada antes de continuar")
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
def get_config() -> dict[str, str | int]:
    with get_conn() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    data = {row["key"]: row["value"] for row in rows}
    current_group_id = get_current_group_id()
    current_season_id = get_current_season_id()
    return {
        "brand": data.get("brand", "SuperBalon"),
        "season_name": get_season_name(current_season_id),
        "tagline": data.get("tagline", "Liga casual de amigos"),
        "group_name": get_group_name(current_group_id),
        "current_group_id": current_group_id,
        "current_season_id": current_season_id,
    }


@app.post("/config")
def update_config(payload: dict[str, Any]) -> dict[str, str | int]:
    season_name = (payload.get("season_name") or "").strip()
    tagline = (payload.get("tagline") or "").strip()
    brand = (payload.get("brand") or "").strip()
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

    with get_conn() as conn:
        if season_name:
            selected_season_id = get_current_season_id()
            if selected_season_id > 0:
                conn.execute(
                    "UPDATE seasons SET name = ? WHERE id = ? AND group_id = ?",
                    (season_name, selected_season_id, get_current_group_id()),
                )
        if tagline:
            conn.execute(
                "INSERT INTO settings (key, value) VALUES ('tagline', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (tagline,),
            )
        if brand:
            conn.execute(
                "INSERT INTO settings (key, value) VALUES ('brand', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (brand,),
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

    current_group_id = require_group_id()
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
    current_group_id = get_current_group_id()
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
    current_group_id = require_group_id()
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
            "SELECT id, name FROM teams WHERE group_id = ? AND season_id = ? ORDER BY id",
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
    current_group_id = require_group_id()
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

        conn.execute("DELETE FROM team_players WHERE team_id IN (SELECT id FROM teams WHERE group_id = ? AND season_id = ?)", (current_group_id, current_season_id))
        conn.execute("DELETE FROM teams WHERE group_id = ? AND season_id = ?", (current_group_id, current_season_id))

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
    current_group_id = require_group_id()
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
            "SELECT 1 FROM teams WHERE id IN (?, ?) AND group_id = ? AND season_id = ?",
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
    with get_conn() as conn:
        rows = conn.execute("SELECT id, name, password FROM groups ORDER BY id ASC").fetchall()
    result = []
    for row in rows:
        password_value = (row["password"] or "").strip()
        result.append({
            "id": row["id"],
            "name": row["name"],
            "password": password_value,
            "has_password": bool(password_value),
        })
    return result


@app.post("/groups/login")
def login_group(payload: dict[str, Any]) -> dict[str, Any]:
    group_id_raw = payload.get("group_id")
    try:
        group_id = int(group_id_raw) if group_id_raw is not None else 0
    except (TypeError, ValueError):
        group_id = 0
    password = (payload.get("password") or "").strip()
    if group_id <= 0:
        raise HTTPException(status_code=400, detail="Grupo inválido")

    with get_conn() as conn:
        group = conn.execute(
            "SELECT id, password FROM groups WHERE id = ?",
            (group_id,),
        ).fetchone()
        if group is None:
            raise HTTPException(status_code=404, detail="Grupo no encontrado")

        stored_password = (group["password"] or "").strip()
        if stored_password and stored_password != password:
            raise HTTPException(status_code=403, detail="Contraseña incorrecta")

        season = conn.execute(
            "SELECT id FROM seasons WHERE group_id = ? ORDER BY id ASC LIMIT 1",
            (group_id,),
        ).fetchone()

    return {"ok": True, "group_id": group_id, "season_id": int(season["id"]) if season else 0}


@app.post("/groups")
def create_group(payload: dict[str, str]) -> dict[str, Any]:
    name = (payload.get("name") or "").strip() or "Mi grupo"
    password = (payload.get("password") or "").strip()
    with get_conn() as conn:
        cursor = conn.execute(
            "INSERT INTO groups (name, password) VALUES (?, ?)",
            (name, password),
        )
        group_id = last_insert_id(cursor)
        season_name = "Primer Temporada"
        season_cursor = conn.execute(
            "INSERT INTO seasons (group_id, name) VALUES (?, ?)",
            (group_id, season_name),
        )
        conn.commit()
    return {"id": group_id, "name": name, "password": password, "has_password": bool(password), "season_id": last_insert_id(season_cursor)}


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
    group_id = _parse_positive_int(payload.get("group_id")) or get_current_group_id()
    name = (payload.get("name") or "").strip() or "Primer Temporada"
    with get_conn() as conn:
        if group_id <= 0 or conn.execute("SELECT 1 FROM groups WHERE id = ?", (group_id,)).fetchone() is None:
            raise HTTPException(status_code=400, detail="Elegí un grupo antes de crear una temporada")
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
    try:
        yield
    finally:
        _requested_group_id.reset(group_token)
        _requested_season_id.reset(season_token)


@app.get("/admin/api/groups")
def admin_list_groups(x_admin_token: str | None = Header(default=None)) -> list[dict[str, Any]]:
    require_admin(x_admin_token)
    with get_conn() as conn:
        groups = conn.execute("SELECT id, name, password, created_at FROM groups ORDER BY id ASC").fetchall()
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
