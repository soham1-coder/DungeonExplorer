# Import networking, threading, JSON serialization, and randomness modules
import socket
import threading
import json
import random

# Import existing game modules so the server reuses the team's maze, explorer, player, combat, and save logic
from maze import Maze, BOSS_STUN_TURNS
from maze_explorer import Explorer
from Playerinit import Player, mage, warrior, tank, healer
from Combat import apply_damage
from save_system import save_game, save_high_score

# Bind to 0.0.0.0 so players on other laptops on the same network can connect
HOST, PORT = "0.0.0.0", 5050
SAVE_FILE = "savegame.json"
SCORE_FILE = "high_scores.csv"
CLASSES = {"mage": mage, "warrior": warrior, "tank": tank, "healer": healer}


# Finds the hosts local Wi-Fi/LAN IPv4 address so other players know what IP to enter
def get_local_ip():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as temp:
            temp.connect(("8.8.8.8", 80))
            return temp.getsockname()[0]
    except OSError:
        return "127.0.0.1"


# Multi-threaded game server that holds the shared maze and pushes live updates to all connected players
class GameServer:
    def __init__(self, host=HOST, port=PORT):
        # Store network address, detect LAN IP, and create the shared maze and exit coordinates
        self.host, self.port = host, port
        self.local_ip = get_local_ip()
        self.maze = Maze()
        self.exit_pos = self.maze.find_exit()

        # Dictionary storing each connected player's state keyed by their player ID string
        self.players = {}
        # Keeps final scores of players from this match who died or finished when the match ended
        self.finished_players = []
        # Dictionary mapping player ID -> active client socket so the server can push updates live
        self.clients = {}
        self.winner = None

        # Lock ensures only one client thread modifies shared game state at a time (prevents race conditions)
        self.lock = threading.Lock()
        self.next_id = 1

    # Sends one newline-delimited JSON payload to a single client socket
    def _send_to(self, conn, payload):
        try:
            conn.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        except OSError:
            pass

    # Pushes the latest maze and stats to EVERY connected player so all screens refresh automatically
    def _broadcast(self, actor_pid=None, actor_status="OK", actor_msg="", other_msg=""):
        for target_pid, conn in list(self.clients.items()):
            if target_pid == actor_pid:
                state = self._state(target_pid, actor_status, actor_msg)
            else:
                other_status = "GAME_OVER" if self.winner else "OK"
                state = self._state(target_pid, other_status, other_msg)
            self._send_to(conn, state)

    # Formats a single player's current match record for the in-game leaderboard
    def _format_player_score(self, pid, p_data):
        hero = p_data["hero"]
        if self.winner == hero.name and hero.health > 0:
            status = "VICTORY"
        elif hero.health <= 0:
            status = "DEFEATED"
        elif self.winner is not None:
            status = "LOST"
        else:
            status = "IN GAME"

        return {
            "Player Name": hero.name,
            "Class": hero.__class__.__name__,
            "Steps": str(p_data["steps"]),
            "Bosses Defeated": str(p_data["bosses"]),
            "Status": status,
        }

    # Returns leaderboard entries ONLY for players in the current game
    def _get_in_game_scores(self):
        status_rank = {"VICTORY": 0, "IN GAME": 1, "LOST": 2, "DEFEATED": 3}
        entries = list(self.finished_players)
        for pid, p_data in self.players.items():
            entries.append(self._format_player_score(pid, p_data))

        entries.sort(
            key=lambda x: (
                status_rank.get(x["Status"], 9),
                -int(x["Bosses Defeated"]),
                int(x["Steps"]),
            )
        )
        return entries

    # Builds a JSON-ready dictionary containing the updated maze grid, host IP, and this player's stats
    def _state(self, pid, status="OK", msg=""):
        # Copy the base maze grid and place each living player's directional arrow on their cell
        grid = [list(row) for row in self.maze.grid]
        for p in self.players.values():
            if p["hero"].health > 0:
                grid[p["exp"].row][p["exp"].col] = p["exp"].direction.symbol

        # Package this specific player's current health, step count, boss kills, and coordinates
        p = self.players.get(pid)
        p_info = None
        if p:
            p_info = {
                "name": p["hero"].name,
                "hp": p["hero"].health,
                "steps": p["steps"],
                "bosses": p["bosses"],
                "pos": [p["exp"].row, p["exp"].col],
            }

        return {
            "type": "STATE",
            "status": status,
            "msg": msg,
            "pid": pid,
            "host_ip": self.local_ip,
            "player": p_info,
            "grid": ["".join(r) for r in grid],
            "winner": self.winner,
            "count": len(self.players),
        }

    # Registers a new or loaded player in the shared maze, assigns a player ID, and notifies everyone
    def handle_join(self, req, conn):
        with self.lock:
            # If a previous match already ended and everyone left, reset for a fresh match
            if not self.players and self.winner is not None:
                self.maze = Maze()
                self.exit_pos = self.maze.find_exit()
                self.winner = None
                self.finished_players = []

            pid = str(self.next_id)
            self.next_id += 1

            is_first_player = len(self.players) == 0

            # Only the first player can load a saved maze layout into the session
            if is_first_player and req.get("maze_grid"):
                self.maze = Maze(rows=req["maze_grid"])
                self.exit_pos = self.maze.find_exit()

            # Create the hero
            cls_name = req.get("class_type", "warrior").lower()
            cls = CLASSES.get(cls_name, warrior)
            hero = cls(req.get("name", f"Player{pid}"))

            # Explorer(self.maze) always initializes at spawn: (maze.find_entrance(), 0)
            exp = Explorer(self.maze)

            if is_first_player:
                if "health" in req:
                    hero.health = req["health"]
                if "row" in req and "col" in req:
                    exp.row, exp.col = req["row"], req["col"]
                steps = req.get("steps", 0)
                bosses = req.get("bosses", 0)
            else:
                # Any player joining after the first player starts fresh at spawn
                steps = 0
                bosses = 0

            self.players[pid] = {
                "hero": hero,
                "exp": exp,
                "steps": steps,
                "bosses": bosses,
            }
            self.clients[pid] = conn
            self._broadcast(
                actor_pid=pid,
                actor_status="OK",
                actor_msg=f"{hero.name} joined!",
                other_msg=f"{hero.name} joined the dungeon!",
            )
            return pid

    # Handles turning (L/R) or moving forward (F), win checks, boss movement, and live broadcasts
    def handle_move(self, req):
        pid, act = str(req.get("pid")), req.get("action")
        with self.lock:
            conn = self.clients.get(pid)
            if pid not in self.players:
                if conn:
                    self._send_to(conn, {"type": "STATE", "status": "ERROR", "msg": "Unknown player."})
                return
            if self.winner:
                if conn:
                    self._send_to(conn, self._state(pid, "GAME_OVER", f"{self.winner} already won!"))
                return

            p = self.players[pid]
            exp, hero = p["exp"], p["hero"]

            # Rotate the player's facing direction left or right and update all screens
            if act == "L":
                exp.turn_left()
                self._broadcast(pid, "OK", "Turned left.", f"{hero.name} turned left.")
                return
            if act == "R":
                exp.turn_right()
                self._broadcast(pid, "OK", "Turned right.", f"{hero.name} turned right.")
                return

            # Attempt to step one cell forward in the player's facing direction
            if act == "F":
                if not exp.move_forward():
                    if conn:
                        self._send_to(conn, self._state(pid, "OK", "There is a wall!"))
                    return

                p["steps"] += 1
                pos = (exp.row, exp.col)

                # If the player reached the exit cell, record every surviving player's run and end the match
                if pos == self.exit_pos:
                    self.winner = hero.name
                    for p_id, p_data in self.players.items():
                        h = p_data["hero"]
                        if h.health > 0:
                            outcome = "VICTORY" if p_id == pid else "LOST"
                            save_high_score(
                                SCORE_FILE,
                                h.name,
                                h.__class__.__name__,
                                p_data["steps"],
                                p_data["bosses"],
                                outcome,
                            )
                    self._broadcast(
                        pid,
                        "VICTORY",
                        "You escaped first! You win!",
                        f"{hero.name} escaped first and won!",
                    )
                    return

                # Trigger combat if the player stepped onto a boss or if a boss chased onto the player
                if self.maze.is_boss(*pos) or self.maze.move_bosses(pos):
                    hp = self.maze.get_boss_state(pos)["health"]
                    self._broadcast(
                        pid,
                        "COMBAT",
                        f"Boss encounter! ({hp} HP)",
                        f"{hero.name} encountered a boss!",
                    )
                    return

                self._broadcast(pid, "OK", "Moved forward.", f"{hero.name} moved!")
                return

            if conn:
                self._send_to(conn, self._state(pid, "ERROR", "Invalid move."))

    # Processes one round of combat (Attack or Run) when a player shares a cell with a boss
    def handle_combat(self, req):
        pid, act = str(req.get("pid")), req.get("action")
        with self.lock:
            conn = self.clients.get(pid)
            p = self.players.get(pid)
            if not p:
                if conn:
                    self._send_to(conn, {"type": "STATE", "status": "ERROR", "msg": "Unknown player."})
                return

            exp, hero = p["exp"], p["hero"]
            pos = (exp.row, exp.col)

            if not self.maze.is_boss(*pos):
                if conn:
                    self._send_to(conn, self._state(pid, "OK", "No boss here."))
                return

            b_state = self.maze.get_boss_state(pos)
            boss = Player("Goblin", b_state["health"], 10)

            # Action R: 50% chance to escape and stun the boss
            if act == "R" and random.random() < 0.5:
                b_state["stun"] = BOSS_STUN_TURNS
                if conn:
                    self._send_to(conn, self._state(pid, "OK", "Escaped! Boss stunned."))
                return

            # Action A: Player attacks the boss
            if act == "A":
                apply_damage(boss, hero.attack_power)
                b_state["health"] = boss.health
                if boss.health <= 0:
                    self.maze.clear_boss(*pos)
                    p["bosses"] += 1
                    self._broadcast(pid, "OK", "Boss defeated!", f"{hero.name} defeated a boss!")
                    return

            # Boss counter-attacks if still alive or if escape failed
            dmg = apply_damage(hero, boss.attack_power)
            if hero.health <= 0:
                save_high_score(SCORE_FILE, hero.name, hero.__class__.__name__, p["steps"], p["bosses"], "DEFEATED")
                self._broadcast(pid, "DEAD", "You were defeated!", f"{hero.name} was defeated by a boss!")
                return

            if conn:
                self._send_to(conn, self._state(pid, "COMBAT", f"Boss HP: {boss.health} | Boss hit you for {dmg}!"))

    # Saves this player's current progress and maze layout to savegame.json
    def handle_save(self, req):
        pid = str(req.get("pid"))
        with self.lock:
            conn = self.clients.get(pid)
            p = self.players.get(pid)
            if not p:
                if conn:
                    self._send_to(conn, {"type": "STATE", "status": "ERROR", "msg": "Unknown player."})
                return
            save_game(
                SAVE_FILE,
                p["hero"],
                p["exp"].row,
                p["exp"].col,
                self.maze,
                p["steps"],
                {"bosses_defeated": p["bosses"], "boss_state": self.maze.boss_state_to_list()},
            )
            if conn:
                self._send_to(conn, self._state(pid, "OK", "Game saved!"))

    # Removes a disconnecting player from the shared map and preserves their score if they died or finished the match
    def _disconnect_player(self, pid, voluntary_quit=False):
        if pid is None:
            return
        with self.lock:
            self.clients.pop(pid, None)
            removed = self.players.pop(pid, None)
            if not removed:
                return

            # Keep score if the match ended or the player died; drop if they quit early mid-game
            if not voluntary_quit and (self.winner is not None or removed["hero"].health <= 0):
                self.finished_players.append(self._format_player_score(pid, removed))

            if self.clients:
                name = removed["hero"].name
                self._broadcast(other_msg=f"{name} left the dungeon.")

    # Runs in a dedicated thread for each connected client (handles both GameClient JSON and ScoreClient requests)
    def handle_client(self, conn, addr):
        pid = None
        voluntary_quit = False
        buffer = ""
        try:
            while True:
                data = conn.recv(4096)
                if not data:
                    break
                buffer += data.decode("utf-8")

                # Handle plain-text ScoreClient requests ("GET" or "SUBMIT,...") showing only in-game players
                stripped = buffer.strip()
                if stripped == "GET":
                    with self.lock:
                        scores = self._get_in_game_scores()
                    lines = [
                        f"{s['Player Name']},{s['Class']},{s['Steps']},{s['Bosses Defeated']},{s['Status']}"
                        for s in scores
                    ]
                    conn.sendall("\n".join(lines).encode("utf-8"))
                    break
                if stripped.startswith("SUBMIT,"):
                    parts = stripped.split(",")
                    if len(parts) >= 6:
                        with self.lock:
                            save_high_score(SCORE_FILE, parts[1], parts[2], int(parts[3]), int(parts[4]), parts[5])
                        conn.sendall(b"OK")
                    else:
                        conn.sendall(b"Error")
                    break

                # Process newline-delimited JSON commands from GameClient
                while "\n" in buffer:
                    line, buffer = buffer.split("\n", 1)
                    line = line.strip()
                    if not line:
                        continue
                    req = json.loads(line)
                    cmd = req.get("cmd")

                    if cmd == "JOIN":
                        pid = self.handle_join(req, conn)
                    elif cmd == "MOVE":
                        self.handle_move(req)
                    elif cmd == "COMBAT":
                        self.handle_combat(req)
                    elif cmd == "SAVE":
                        self.handle_save(req)
                    elif cmd == "STATE":
                        with self.lock:
                            self._send_to(conn, self._state(str(req.get("pid"))))
                    elif cmd == "SCORES":
                        with self.lock:
                            self._send_to(conn, {"type": "SCORES", "scores": self._get_in_game_scores()})
                    elif cmd == "QUIT":
                        voluntary_quit = True
                        self._send_to(conn, {"type": "BYE", "status": "BYE", "msg": "Disconnected."})
                        return
                    else:
                        self._send_to(conn, {"type": "STATE", "status": "ERROR", "msg": "Unknown command"})
        except (ConnectionResetError, json.JSONDecodeError, OSError):
            pass
        finally:
            self._disconnect_player(pid, voluntary_quit=voluntary_quit)
            conn.close()

    # Opens the server socket and spawns a new background thread for every connecting client
    def start(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind((self.host, self.port))
            s.listen()
            print(f"Server listening on {self.host}:{self.port} (Other players join using IP: {self.local_ip})...")

            while True:
                conn, addr = s.accept()
                threading.Thread(target=self.handle_client, args=(conn, addr), daemon=True).start()


if __name__ == "__main__":
    GameServer().start()