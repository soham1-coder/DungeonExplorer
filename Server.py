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
from save_system import save_high_score, load_high_scores

# Server host address, port number, high-score file path, and available character classes
HOST, PORT = "127.0.0.1", 5050
SCORE_FILE = "high_scores.csv"
CLASSES = {"mage": mage, "warrior": warrior, "tank": tank, "healer": healer}


# Multi-threaded game server that holds the shared maze and manages all connected players
class GameServer:
    def __init__(self, host=HOST, port=PORT):
        # Store network address and create the shared maze and exit coordinates
        self.host, self.port = host, port
        self.maze = Maze()
        self.exit_pos = self.maze.find_exit()

        # Dictionary storing each connected player's state keyed by their player ID string
        # Format: pid -> {"hero": Player, "exp": Explorer, "steps": int, "bosses": int}
        self.players = {}
        self.winner = None

        # Lock ensures only one client thread modifies shared game state at a time (prevents race conditions)
        self.lock = threading.Lock()
        self.next_id = 1

    # Builds a JSON-ready dictionary containing the updated maze grid and this player's stats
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

        # Return the full state payload to send back to the client
        return {
            "status": status,
            "msg": msg,
            "pid": pid,
            "player": p_info,
            "grid": ["".join(r) for r in grid],
            "winner": self.winner,
            "count": len(self.players),
        }

    # Registers a new player in the shared maze and assigns them a unique player ID
    def handle_join(self, req):
        with self.lock:
            pid = str(self.next_id)
            self.next_id += 1

            # Look up the chosen character class (defaulting to warrior) and spawn an Explorer at the entrance
            cls_name = req.get("class_type", "warrior").lower()
            cls = CLASSES.get(cls_name, warrior)
            self.players[pid] = {
                "hero": cls(req.get("name", f"Player{pid}")),
                "exp": Explorer(self.maze),
                "steps": 0,
                "bosses": 0,
            }
            return self._state(pid, msg=f"{self.players[pid]['hero'].name} joined!")

    # Handles turning (L/R) or moving forward (F), win checks, and boss movement
    def handle_move(self, req):
        pid, act = str(req.get("pid")), req.get("action")
        with self.lock:
            # Reject invalid player IDs or moves after another player has already escaped
            if pid not in self.players:
                return {"status": "ERROR", "msg": "Unknown player."}
            if self.winner:
                return self._state(pid, "GAME_OVER", f"{self.winner} already won!")

            p = self.players[pid]
            exp, hero = p["exp"], p["hero"]

            # Rotate the player's facing direction left or right
            if act == "L":
                exp.turn_left()
                return self._state(pid, msg="Turned left.")
            if act == "R":
                exp.turn_right()
                return self._state(pid, msg="Turned right.")

            # Attempt to step one cell forward in the player's facing direction
            if act == "F":
                if not exp.move_forward():
                    return self._state(pid, msg="There is a wall!")

                p["steps"] += 1
                pos = (exp.row, exp.col)

                # If the player reached the exit cell, record their victory and end the match
                if pos == self.exit_pos:
                    self.winner = hero.name
                    save_high_score(SCORE_FILE, hero.name, hero.__class__.__name__, p["steps"], p["bosses"], "VICTORY")
                    return self._state(pid, "VICTORY", "You escaped first! You win!")

                # Trigger combat if the player stepped onto a boss or if a boss chased onto the player
                if self.maze.is_boss(*pos) or self.maze.move_bosses(pos):
                    hp = self.maze.get_boss_state(pos)["health"]
                    return self._state(pid, "COMBAT", f"Boss encounter! ({hp} HP)")

                return self._state(pid, msg="Moved forward.")

            return self._state(pid, "ERROR", "Invalid move.")

    # Processes one round of combat (Attack or Run) when a player shares a cell with a boss
    def handle_combat(self, req):
        pid, act = str(req.get("pid")), req.get("action")
        with self.lock:
            p = self.players.get(pid)
            if not p:
                return {"status": "ERROR", "msg": "Unknown player."}

            exp, hero = p["exp"], p["hero"]
            pos = (exp.row, exp.col)

            # Ensure there is actually a boss at the player's current cell
            if not self.maze.is_boss(*pos):
                return self._state(pid, msg="No boss here.")

            # Load the boss's current HP into a temporary Player object for damage calculation
            b_state = self.maze.get_boss_state(pos)
            boss = Player("Goblin", b_state["health"], 10)

            # Action R: 50% chance to escape and stun the boss for BOSS_STUN_TURNS steps
            if act == "R" and random.random() < 0.5:
                b_state["stun"] = BOSS_STUN_TURNS
                return self._state(pid, msg="Escaped! Boss stunned.")

            # Action A: Player strikes the boss; if boss HP reaches 0, clear it from the maze
            if act == "A":
                apply_damage(boss, hero.attack_power)
                b_state["health"] = boss.health
                if boss.health <= 0:
                    self.maze.clear_boss(*pos)
                    p["bosses"] += 1
                    return self._state(pid, msg="Boss defeated!")

            # Boss attacks the player if they failed to run or if the boss survived the player's attack
            dmg = apply_damage(hero, boss.attack_power)
            if hero.health <= 0:
                save_high_score(SCORE_FILE, hero.name, hero.__class__.__name__, p["steps"], p["bosses"], "DEFEATED")
                return self._state(pid, "DEAD", "You were defeated!")

            return self._state(pid, "COMBAT", f"Boss HP: {boss.health} | Boss hit you for {dmg}!")

    # Runs in a dedicated thread for each connected client so players never block one another
    def handle_client(self, conn, addr):
        try:
            # Keep reading JSON requests until the client disconnects or sends QUIT
            while data := conn.recv(4096):
                req = json.loads(data.decode())
                cmd = req.get("cmd")

                # Route the incoming command to the matching handler method
                if cmd == "JOIN":
                    resp = self.handle_join(req)
                elif cmd == "MOVE":
                    resp = self.handle_move(req)
                elif cmd == "COMBAT":
                    resp = self.handle_combat(req)
                elif cmd == "STATE":
                    with self.lock:
                        resp = self._state(str(req.get("pid")))
                elif cmd == "SCORES":
                    with self.lock:
                        resp = {"status": "OK", "scores": load_high_scores(SCORE_FILE)}
                elif cmd == "QUIT":
                    # Remove player, send a final JSON acknowledgment, and exit the loop
                    with self.lock:
                        self.players.pop(str(req.get("pid")), None)
                    conn.sendall(json.dumps({"status": "BYE", "msg": "Disconnected."}).encode())
                    break
                else:
                    resp = {"status": "ERROR", "msg": "Unknown command"}

                # Send the JSON response back to this client
                conn.sendall(json.dumps(resp).encode())
        except (ConnectionResetError, json.JSONDecodeError):
            # Ignore abrupt client disconnects or malformed packets without crashing the server
            pass
        finally:
            conn.close()

    # Opens the server socket and spawns a new background thread for every connecting client
    def start(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind((self.host, self.port))
            s.listen()
            print(f"Server listening on {self.host}:{self.port}...")

            # Accept incoming connections indefinitely and handle each concurrently
            while True:
                conn, addr = s.accept()
                threading.Thread(target=self.handle_client, args=(conn, addr), daemon=True).start()


if __name__ == "__main__":
    GameServer().start()