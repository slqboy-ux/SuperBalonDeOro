import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient


def open_group(case, name):
    """Grupo sin contraseña, como el de ejemplo: ya no se pueden crear por la API."""
    with case.backend.get_conn() as conn:
        group_id = conn.execute("INSERT INTO groups (name, password, is_public) VALUES (?, '', 1)", (name,)).lastrowid
        season_id = conn.execute(
            "INSERT INTO seasons (group_id, name) VALUES (?, 'Primer Temporada')", (group_id,)
        ).lastrowid
    return {"id": group_id, "season_id": season_id}


class DeletePlayerEndpointTest(unittest.TestCase):
    def setUp(self):
        self.temp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.temp_db.close()
        os.environ["SUPERBALON_DB_PATH"] = self.temp_db.name

        module_path = Path(__file__).resolve().parents[1] / "backend" / "app.py"
        spec = importlib.util.spec_from_file_location("superbalon_backend", module_path)
        self.backend = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.backend)
        self.backend.init_db()
        self.client = TestClient(self.backend.app)

    def tearDown(self):
        if hasattr(self, "client"):
            self.client.close()
        if "SUPERBALON_DB_PATH" in os.environ:
            del os.environ["SUPERBALON_DB_PATH"]

    @staticmethod
    def _ctx(group_id, season_id=None):
        headers = {"X-Group-Id": str(group_id)}
        if season_id is not None:
            headers["X-Season-Id"] = str(season_id)
        return headers

    def test_two_devices_in_different_groups_do_not_collide(self):
        group_a = open_group(self, "Grupo A")
        group_b = open_group(self, "Grupo B")
        device_a = self._ctx(group_a["id"], group_a["season_id"])
        device_b = self._ctx(group_b["id"], group_b["season_id"])

        # Intercalado: antes, el último en entrar a un grupo cambiaba el contexto de todos.
        self.assertEqual(self.client.post("/players", json={"name": "Ana"}, headers=device_a).status_code, 200)
        self.client.post("/groups/login", json={"group_id": group_b["id"], "password": ""})
        self.assertEqual(self.client.post("/players", json={"name": "Beto"}, headers=device_b).status_code, 200)
        self.assertEqual(self.client.post("/players", json={"name": "Carla"}, headers=device_a).status_code, 200)

        names_a = [p["name"] for p in self.client.get("/players", headers=device_a).json()]
        names_b = [p["name"] for p in self.client.get("/players", headers=device_b).json()]
        self.assertEqual(names_a, ["Ana", "Carla"])
        self.assertEqual(names_b, ["Beto"])

        self.assertEqual(self.client.get("/config", headers=device_a).json()["group_name"], "Grupo A")
        self.assertEqual(self.client.get("/config", headers=device_b).json()["group_name"], "Grupo B")

    def test_season_from_another_group_is_not_used(self):
        group_a = open_group(self, "Grupo A")
        group_b = open_group(self, "Grupo B")
        config = self.client.get("/config", headers=self._ctx(group_a["id"], group_b["season_id"])).json()
        self.assertEqual(config["current_group_id"], group_a["id"])
        self.assertEqual(config["current_season_id"], group_a["season_id"])

    def test_writes_without_group_are_rejected(self):
        response = self.client.post("/players", json={"name": "Ana"})
        self.assertEqual(response.status_code, 400)

    def test_groups_list_does_not_expose_passwords(self):
        self.client.post("/groups", json={"name": "Privado", "password": "clave-secreta", "is_public": True})
        response = self.client.get("/groups")
        self.assertNotIn("clave-secreta", response.text)
        listed = next(g for g in response.json() if g["name"] == "Privado")
        self.assertNotIn("password", listed)
        self.assertTrue(listed["has_password"])

    def test_login_with_wrong_password_is_rejected_and_returns_season(self):
        group = self.client.post("/groups", json={"name": "Privado", "password": "1234"}).json()
        bad = self.client.post("/groups/login", json={"group_id": group["id"], "password": "nope"})
        self.assertEqual(bad.status_code, 403)
        ok = self.client.post("/groups/login", json={"group_id": group["id"], "password": "1234"})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()["season_id"], group["season_id"])

    def test_default_config_requires_explicit_group_and_season_selection(self):
        config_response = self.client.get("/config")
        self.assertEqual(config_response.status_code, 200)
        self.assertEqual(config_response.json()["current_group_id"], 0)
        self.assertEqual(config_response.json()["current_season_id"], 0)

    def test_config_accepts_numeric_group_and_season_selection(self):
        group_response = open_group(self, "Grupo test")
        group_id = group_response["id"]

        season_response = self.client.post("/seasons", json={"group_id": group_id, "name": "Temporada 2026"})
        self.assertEqual(season_response.status_code, 200)
        season_id = season_response.json()["id"]

        config_response = self.client.post(
            "/config",
            json={"current_group_id": group_id, "current_season_id": season_id},
        )
        self.assertEqual(config_response.status_code, 200)
        self.assertEqual(config_response.json()["current_group_id"], group_id)
        self.assertEqual(config_response.json()["current_season_id"], season_id)

    def test_delete_single_player_removes_player_from_group(self):
        group_response = open_group(self, "Grupo test")
        headers = self._ctx(group_response["id"])

        player_response = self.client.post("/players", json={"name": "Ana"}, headers=headers)
        self.assertEqual(player_response.status_code, 200)
        player_id = player_response.json()["id"]

        delete_response = self.client.delete(f"/players/{player_id}", headers=headers)
        self.assertEqual(delete_response.status_code, 200)

        list_response = self.client.get("/players", headers=headers)
        self.assertEqual(list_response.status_code, 200)
        self.assertEqual(list_response.json(), [])

    def test_production_without_database_url_uses_local_fallback(self):
        os.environ["RAILWAY_ENVIRONMENT"] = "production"
        os.environ.pop("DATABASE_URL", None)

        try:
            module_path = Path(__file__).resolve().parents[1] / "backend" / "app.py"
            spec = importlib.util.spec_from_file_location("superbalon_backend_prod", module_path)
            backend = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(backend)
            self.assertFalse(backend.USE_POSTGRES)
        finally:
            os.environ.pop("RAILWAY_ENVIRONMENT", None)

    def test_match_payload_accepts_schedule_location_and_notes(self):
        group_response = open_group(self, "Grupo fixture")
        group_id = group_response["id"]

        season_response = self.client.post("/seasons", json={"group_id": group_id, "name": "Temporada prueba"})
        self.assertEqual(season_response.status_code, 200)
        season_id = season_response.json()["id"]
        headers = self._ctx(group_id, season_id)

        player_a = self.client.post("/players", json={"name": "Ana"}, headers=headers)
        player_b = self.client.post("/players", json={"name": "Beto"}, headers=headers)
        self.assertEqual(player_a.status_code, 200)
        self.assertEqual(player_b.status_code, 200)

        team_response = self.client.post("/teams/generate", json={"team_size": 1}, headers=headers)
        self.assertEqual(team_response.status_code, 200)
        teams = self.client.get("/teams", headers=headers).json()
        self.assertGreaterEqual(len(teams), 2)

        response = self.client.post(
            "/matches",
            json={
                "home_team_id": teams[0]["id"],
                "away_team_id": teams[1]["id"],
                "home_goals": 2,
                "away_goals": 1,
                "match_date": "2026-11-11T20:00",
                "location": "Parque Rivadavia",
                "notes": "Equipo 1 con remera roja",
            },
            headers=headers,
        )
        self.assertEqual(response.status_code, 200)

        matches = self.client.get("/matches", headers=headers).json()
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["location"], "Parque Rivadavia")
        self.assertEqual(matches[0]["notes"], "Equipo 1 con remera roja")

        all_players = matches[0]["home_players"] + matches[0]["away_players"]
        self.assertIn("Ana", all_players)
        self.assertIn("Beto", all_players)


if __name__ == "__main__":
    unittest.main()


class AdminPanelTest(unittest.TestCase):
    ADMIN = {"X-Admin-Token": "secreto-admin"}
    _ctx = staticmethod(DeletePlayerEndpointTest._ctx)

    def setUp(self):
        os.environ["ADMIN_TOKEN"] = "secreto-admin"
        DeletePlayerEndpointTest.setUp(self)

    def tearDown(self):
        os.environ.pop("ADMIN_TOKEN", None)
        DeletePlayerEndpointTest.tearDown(self)

    def _group_with_match(self, name):
        group = self.client.post("/groups", json={"name": name, "password": "clave"}).json()
        headers = {**self._ctx(group["id"], group["season_id"]), "X-Group-Token": group["token"]}
        self.client.post("/players", json={"name": "Ana"}, headers=headers)
        self.client.post("/players", json={"name": "Beto"}, headers=headers)
        self.client.post("/teams/generate", json={"team_size": 1}, headers=headers)
        teams = self.client.get("/teams", headers=headers).json()
        self.client.post(
            "/matches",
            json={"home_team_id": teams[0]["id"], "away_team_id": teams[1]["id"], "home_goals": 3, "away_goals": 0},
            headers=headers,
        )
        return group

    def test_admin_requires_valid_token(self):
        self.assertEqual(self.client.get("/admin/api/groups").status_code, 401)
        self.assertEqual(self.client.get("/admin/api/groups", headers={"X-Admin-Token": "otro"}).status_code, 401)

    def test_admin_disabled_without_env_token(self):
        os.environ.pop("ADMIN_TOKEN", None)
        self.assertEqual(self.client.get("/admin/api/groups", headers=self.ADMIN).status_code, 503)

    def test_admin_lists_groups_and_shows_standings(self):
        group = self._group_with_match("Los del jueves")
        groups = self.client.get("/admin/api/groups", headers=self.ADMIN).json()
        listed = next(g for g in groups if g["id"] == group["id"])
        self.assertEqual(listed["players"], 2)
        self.assertEqual(listed["matches"], 1)
        self.assertEqual(listed["password"], "clave")

        detail = self.client.get(f"/admin/api/groups/{group['id']}", headers=self.ADMIN).json()
        self.assertEqual(detail["group"]["name"], "Los del jueves")
        self.assertEqual(len(detail["players"]), 2)
        self.assertEqual(len(detail["matches"]), 1)
        self.assertEqual(detail["standings"][0]["points"], 3)
        self.assertEqual(detail["standings"][0]["position"], 1)

    def test_admin_detail_unknown_group_is_404(self):
        self.assertEqual(self.client.get("/admin/api/groups/9999", headers=self.ADMIN).status_code, 404)

    def test_admin_page_is_served(self):
        response = self.client.get("/admin/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Hay Equipo · Admin", response.text)


class GroupAccessTest(unittest.TestCase):
    setUp = DeletePlayerEndpointTest.setUp
    tearDown = DeletePlayerEndpointTest.tearDown
    READS = ("/players", "/teams", "/matches", "/standings", "/seasons")

    def _group(self, name, is_public, password="clave"):
        group = self.client.post(
            "/groups", json={"name": name, "password": password, "is_public": is_public}
        ).json()
        viewer = {"X-Group-Id": str(group["id"]), "X-Season-Id": str(group["season_id"])}
        editor = {**viewer, "X-Group-Token": group["token"]}
        for player in ("Ana", "Beto"):
            self.assertEqual(self.client.post("/players", json={"name": player}, headers=editor).status_code, 200)
        self.assertEqual(self.client.post("/teams/generate", json={"team_size": 1}, headers=editor).status_code, 200)
        return group, viewer, editor

    def _write_attempts(self, headers, group):
        player_id = self.backend.get_conn().execute(
            "SELECT id FROM players WHERE group_id = ? LIMIT 1", (group["id"],)
        ).fetchone()["id"]
        c = self.client
        return {
            "add player": c.post("/players", json={"name": "Intruso"}, headers=headers),
            "delete player": c.delete(f"/players/{player_id}", headers=headers),
            "delete all": c.delete("/players", headers=headers),
            "teams": c.post("/teams/generate", json={"team_size": 1}, headers=headers),
            "match": c.post("/matches", json={"home_team_id": 1, "away_team_id": 2}, headers=headers),
            "season": c.post("/seasons", json={"name": "X"}, headers=headers),
            "season by body": c.post("/seasons", json={"name": "X", "group_id": group["id"]}),
            "rename": c.post("/config", json={"season_name": "X"}, headers=headers),
            "rename by body": c.post("/config", json={"season_name": "X", "current_group_id": group["id"]}),
            "visibility": c.post("/groups/visibility", json={"is_public": True}, headers=headers),
        }

    def test_visible_group_can_be_followed_but_not_modified(self):
        group, viewer, editor = self._group("Visible", True)
        self.assertIn("Visible", [g["name"] for g in self.client.get("/groups").json()])
        self.assertEqual(len(self.client.get("/standings", headers=viewer).json()), 2)
        self.assertFalse(self.client.get("/config", headers=viewer).json()["can_edit"])
        self.assertTrue(self.client.get("/config", headers=editor).json()["can_edit"])
        for action, response in self._write_attempts(viewer, group).items():
            self.assertEqual(response.status_code, 403, action)
        self.assertEqual(len(self.client.get("/players", headers=viewer).json()), 2)
        self.assertEqual(len(self.client.get("/seasons", headers=viewer).json()), 1)

    def test_invisible_group_is_hidden_without_token(self):
        group, viewer, editor = self._group("Oculto", False)
        self.assertNotIn("Oculto", self.client.get("/groups", headers=viewer).text)
        self.assertNotIn("Oculto", self.client.get("/config", headers=viewer).text)
        for path in self.READS:
            self.assertEqual(self.client.get(path, headers=viewer).json(), [], path)
        for action, response in self._write_attempts(viewer, group).items():
            self.assertGreaterEqual(response.status_code, 400, action)
        self.assertEqual(len(self.client.get("/players", headers=editor).json()), 2)
        self.assertIn("Oculto", self.client.get("/groups", headers=editor).text)

    def test_token_of_one_group_does_not_open_another(self):
        _, viewer_a, _ = self._group("A", False)
        _, _, editor_b = self._group("B", False)
        crossed = {**viewer_a, "X-Group-Token": editor_b["X-Group-Token"]}
        self.assertEqual(self.client.get("/players", headers=crossed).json(), [])

    def test_login_by_name_opens_invisible_group(self):
        group, _, _ = self._group("Los Ñandúes", False)
        login = lambda name, pw: self.client.post("/groups/login", json={"group_name": name, "password": pw})
        ok = login(" los ñandúes ", "clave")
        self.assertEqual((ok.status_code, ok.json()["token"]), (200, group["token"]))
        wrong, missing = login("Los Ñandúes", "no"), login("No existe", "no")
        self.assertEqual((wrong.status_code, wrong.json()), (missing.status_code, missing.json()))

    def test_visibility_toggle(self):
        _, viewer, editor = self._group("Cambia", False)
        toggle = lambda value, h: self.client.post("/groups/visibility", json={"is_public": value}, headers=h)
        self.assertEqual(toggle(True, editor).status_code, 200)
        self.assertEqual(len(self.client.get("/players", headers=viewer).json()), 2)
        self.assertEqual(toggle(False, editor).status_code, 200)
        self.assertEqual(self.client.get("/players", headers=viewer).json(), [])

    def test_new_groups_require_password(self):
        for body in ({"name": "Z"}, {"name": "Z", "password": "  "}, {"name": "Z", "is_public": True}):
            self.assertEqual(self.client.post("/groups", json=body).status_code, 400, body)
        self.assertNotIn('"Z"', self.client.get("/groups").text)

    def test_new_groups_are_visible_by_default(self):
        group = self.client.post("/groups", json={"name": "Nuevo", "password": "x"}).json()
        self.assertTrue(group["is_public"])
        self.assertIn("Nuevo", self.client.get("/groups").text)
        config = self.client.get("/config", headers={"X-Group-Id": str(group["id"])}).json()
        self.assertFalse(config["can_edit"])

    def test_open_example_group_stays_editable_but_cannot_be_hidden(self):
        headers = {"X-Group-Id": str(open_group(self, "Ejemplo")["id"])}
        self.assertEqual(self.client.post("/players", json={"name": "Ana"}, headers=headers).status_code, 200)
        hide = self.client.post("/groups/visibility", json={"is_public": False}, headers=headers)
        self.assertEqual(hide.status_code, 400)

    def test_migration_hides_only_groups_with_password_and_runs_once(self):
        with self.backend.get_conn() as conn:
            conn.execute("INSERT INTO groups (name, password) VALUES ('Vieja con clave', 'x')")
            conn.execute("INSERT INTO groups (name, password) VALUES ('Vieja libre', '')")
        self.backend.init_db()
        names = [g["name"] for g in self.client.get("/groups").json()]
        self.assertIn("Vieja libre", names)
        self.assertNotIn("Vieja con clave", names)
        group, viewer, _ = self._group("Elegida visible", True)
        self.backend.init_db()
        self.assertEqual(len(self.client.get("/players", headers=viewer).json()), 2)

    def test_global_brand_cannot_be_changed(self):
        self.client.post("/config", json={"brand": "Hackeado", "tagline": "Hackeado"})
        self.assertNotIn("Hackeado", self.client.get("/config").text)


class RedrawTeamsTest(unittest.TestCase):
    setUp = DeletePlayerEndpointTest.setUp
    tearDown = DeletePlayerEndpointTest.tearDown

    def test_redrawing_teams_keeps_points_and_history(self):
        group = open_group(self, "Fechas")
        headers = {"X-Group-Id": str(group["id"]), "X-Season-Id": str(group["season_id"])}
        get = lambda path: self.client.get(path, headers=headers).json()
        post = lambda path, body: self.client.post(path, json=body, headers=headers)
        for name in ("Ana", "Beto", "Caro", "Dani"):
            post("/players", {"name": name})

        expected = {name: 0 for name in ("Ana", "Beto", "Caro", "Dani")}
        previous = None
        for played in range(1, 4):
            post("/teams/generate", {"team_size": 2})
            post("/teams/generate", {"team_size": 2})  # re-sorteo sin jugar: no deja restos
            home, away = get("/teams")
            result = {"home_team_id": home["id"], "away_team_id": away["id"], "home_goals": 1, "away_goals": 0}
            self.assertEqual(post("/matches", result).status_code, 200)
            for player in home["players"]:
                expected[player["name"]] += 3
            if previous:
                self.assertEqual(post("/matches", previous).status_code, 400)
            previous = result

            self.assertEqual({row["player_name"]: row["points"] for row in get("/standings")}, expected)
            matches = get("/matches")
            self.assertEqual(len(matches), played)
            self.assertTrue(all(len(m["home_players"]) == len(m["away_players"]) == 2 for m in matches))

        with self.backend.get_conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM teams").fetchone()[0], 6)


class CloseOpenGroupsTest(unittest.TestCase):
    setUp = DeletePlayerEndpointTest.setUp
    tearDown = DeletePlayerEndpointTest.tearDown

    def _groups(self):
        with self.backend.get_conn() as conn:
            return {row["id"]: dict(row) for row in conn.execute("SELECT * FROM groups").fetchall()}

    def test_cleanup_deletes_only_empty_groups_and_runs_once(self):
        # Mismos ids y nombres que producción; el 7 recibió un jugador a último momento.
        with self.backend.get_conn() as conn:
            for group_id, name, password in (
                (2, "AMIGOS DE SERGINHO", ""), (3, "Con clave", "x"), (4, "Gustavo", ""),
                (7, "Mi grupo", ""), (8, "Mi grupo", ""), (9, "Otro", ""),
            ):
                conn.execute("INSERT INTO groups (id, name, password) VALUES (?, ?, ?)", (group_id, name, password))
                conn.execute("INSERT INTO seasons (group_id, name) VALUES (?, 'T')", (group_id,))
            conn.execute("INSERT INTO players (name, group_id) VALUES ('Ana', 2)")
            conn.execute("INSERT INTO players (name, group_id) VALUES ('Beto', 7)")

        self.backend.init_db()
        groups = self._groups()
        self.assertEqual(set(groups), {2, 3, 7, 9})
        password = groups[2]["password"]
        self.assertEqual((len(password), groups[2]["is_public"]), (8, 0))
        self.assertEqual(groups[3]["password"], "x")

        self.assertEqual(self.client.get("/players", headers={"X-Group-Id": "2"}).json(), [])
        login = self.client.post(
            "/groups/login", json={"group_name": "Amigos de Serginho", "password": password}
        ).json()
        players = self.client.get("/players", headers={"X-Group-Id": "2", "X-Group-Token": login["token"]}).json()
        self.assertEqual([player["name"] for player in players], ["Ana"])

        self.backend.init_db()
        self.assertEqual(self._groups(), groups)

    def test_cleanup_ignores_other_databases(self):
        self.backend.init_db()
        self.assertIn(1, self._groups())
