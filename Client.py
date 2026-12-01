# Import networking, threading, JSON serialization, timing, and hero selection modules
import socket
import threading
import json
import time
from PlayerTest import choose_hero

# Server address and port to connect to
HOST, PORT = "127.0.0.1", 5050


# Terminal client that uses two threads: one for user input and one for background map syncing
class GameClient:
    def __init__(self, host=HOST, port=PORT):
        # Open a TCP socket and connect to the game server
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.connect((host, port))

        # Lock prevents the input thread and background sync thread from using the socket at the same time
        self.lock = threading.Lock()
        self.pid = None
        self.state = {}
        self.running = True

    # Sends a JSON request dictionary to the server and returns the decoded JSON reply
    def send(self, payload):
        with self.lock:
            self.sock.sendall(json.dumps(payload).encode())
            raw = self.sock.recv(8192).decode()
            return json.loads(raw) if raw else {}

    # Background thread function: polls the server every 2 seconds so other players' moves appear live
    def sync_loop(self):
        while self.running:
            time.sleep(2)
            if self.running and self.pid:
                try:
                    res = self.send({"cmd": "STATE", "pid": self.pid})
                    if res.get("status") in ("OK", "GAME_OVER"):
                        self.state = res
                except OSError:
                    break

    # Prints the shared maze grid, player stats, active player count, and latest server message
    def render(self):
        print("\n" + "\n".join(self.state.get("grid", [])))
        p = self.state.get("player") or {}
        print(f"{p.get('name')} | HP: {p.get('hp')} | Steps: {p.get('steps')} | Players: {self.state.get('count')}")
        if self.state.get("msg"):
            print(f">> {self.state['msg']}")

    # Joins the server (with either a new hero or loaded save data), starts syncing, and runs the game loop
    def run(self, saved_data=None):
        if saved_data:
            # Unpack loaded save tuple: (hero, row, col, loaded_maze, steps, extra_info)
            hero, row, col, loaded_maze, steps, extra = saved_data
            join_payload = {
                "cmd": "JOIN",
                "name": hero.name,
                "class_type": hero.__class__.__name__,
                "health": hero.health,
                "row": row,
                "col": col,
                "steps": steps,
                "bosses": extra.get("bosses_defeated", 0),
                "maze_grid": ["".join(r) for r in loaded_maze.grid],
            }
        else:
            # Create a brand new hero using PlayerTest.choose_hero()
            hero = choose_hero()
            join_payload = {
                "cmd": "JOIN",
                "name": hero.name,
                "class_type": hero.__class__.__name__,
            }

        self.state = self.send(join_payload)
        self.pid = self.state["pid"]

        # Start the concurrent background thread to keep the map updated while waiting for input
        threading.Thread(target=self.sync_loop, daemon=True).start()

        try:
            while self.running:
                self.render()
                status = self.state.get("status")

                # Exit the game loop if the player won, lost, or another player escaped first
                if status in ("VICTORY", "GAME_OVER", "DEAD"):
                    print(f"Match ended: {status}")
                    break

                # During combat, only allow Attack or Run commands
                if status == "COMBAT":
                    act = input("Combat [A]ttack / [R]un: ").strip().upper()
                    if act in ("A", "R"):
                        self.state = self.send({"cmd": "COMBAT", "pid": self.pid, "action": act})
                else:
                    # During normal exploration, process movement, save, high score, or quit commands
                    cmd = input("[F]orward [L]eft [R]ight [S]ave [H]igh Scores [Q]uit: ").strip().upper()
                    if cmd in ("F", "L", "R"):
                        self.state = self.send({"cmd": "MOVE", "pid": self.pid, "action": cmd})
                    elif cmd == "S":
                        self.state = self.send({"cmd": "SAVE", "pid": self.pid})
                    elif cmd == "H":
                        for s in self.send({"cmd": "SCORES"}).get("scores", []):
                            print(s)
                    elif cmd == "Q":
                        self.send({"cmd": "QUIT", "pid": self.pid})
                        break
        finally:
            self.running = False
            self.sock.close()


if __name__ == "__main__":
    GameClient().run()