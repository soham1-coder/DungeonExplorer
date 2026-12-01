# Import os, networking, threading, JSON serialization, and hero selection modules
import os
import socket
import threading
import json
from PlayerTest import choose_hero

# Default server address and port (can be overridden with the host's LAN IP)
HOST, PORT = "127.0.0.1", 5050

# Enable ANSI cursor escape sequences on Windows terminals without clearing the screen
if os.name == "nt":
    os.system("")


# Terminal client with a dedicated listener thread that redraws ONLY the maze block in place
class GameClient:
    def __init__(self, host=HOST, port=PORT):
        # Open a TCP socket and connect to the host machine's IP and port
        self.host = host
        self.port = port
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.connect((host, port))

        # Locks prevent concurrent socket writes or overlapping terminal redraws
        self.send_lock = threading.Lock()
        self.render_lock = threading.Lock()

        self.pid = None
        self.state = {}
        self.scores = []
        self.running = True
        self.in_submenu = False

        # Anchor state so only the maze block below startup text is overwritten without scrolling duplicates
        self.has_anchored = False

        # Events used to wait cleanly for initial JOIN confirmation and SCORES replies
        self.joined_event = threading.Event()
        self.scores_event = threading.Event()

    # Sends one newline-delimited JSON request to the server
    def send(self, payload):
        with self.send_lock:
            self.sock.sendall((json.dumps(payload) + "\n").encode("utf-8"))

    # Overwrites only the maze/leaderboard region below the startup text using a saved ANSI cursor anchor
    def _draw_region(self, lines, trailing_newline=False):
        with self.render_lock:
            body = "\n".join(lines) + ("\n" if trailing_newline else "")
            if not self.has_anchored:
                # Reserve viewport space once so Enter never scrolls the anchor row off-screen
                reserve = len(lines) + 1
                prefix = "\n" * reserve + f"\033[{reserve - 1}F\0337"
                self.has_anchored = True
            else:
                prefix = "\0338\033[J"

            print(prefix + body, end="", flush=True)

    # Redraws only the host IP header, shared maze, stats, message, and active prompt in place
    def render(self):
        server_ip = self.state.get("host_ip")
        display_ip = server_ip if server_ip and server_ip != "127.0.0.1" else self.host

        lines = [
            f"Host IP: {display_ip}",
            "-" * 35,
            *self.state.get("grid", []),
        ]

        p = self.state.get("player") or {}
        lines.append(
            f"{p.get('name')} | HP: {p.get('hp')} | Steps: {p.get('steps')} | Players: {self.state.get('count')}"
        )
        if self.state.get("msg"):
            lines.append(f">> {self.state['msg']}")

        status = self.state.get("status")
        if status in ("VICTORY", "GAME_OVER", "DEAD"):
            lines.append(f"Match ended: {status}")
            self._draw_region(lines, trailing_newline=True)
        elif status == "COMBAT":
            lines.append("Combat [A]ttack / [R]un: ")
            self._draw_region(lines, trailing_newline=False)
        else:
            lines.append("[F]orward [L]eft [R]ight [S]ave [H]igh Scores [Q]uit: ")
            self._draw_region(lines, trailing_newline=False)

    # Background listener thread: receives live state pushes from the server and redraws the maze immediately
    def listen_loop(self):
        try:
            reader = self.sock.makefile("r", encoding="utf-8")
            for line in reader:
                line = line.strip()
                if not line:
                    continue
                msg = json.loads(line)
                msg_type = msg.get("type", "STATE")

                if msg_type == "SCORES":
                    self.scores = msg.get("scores", [])
                    self.scores_event.set()
                elif msg_type == "BYE":
                    self.running = False
                    break
                else:
                    self.state = msg
                    if self.pid is None and msg.get("pid"):
                        self.pid = msg["pid"]
                    self.joined_event.set()

                    if not self.in_submenu:
                        self.render()

                    if msg.get("status") in ("VICTORY", "GAME_OVER", "DEAD"):
                        self.running = False
                        break
        except (OSError, json.JSONDecodeError):
            self.running = False

    # Displays the high score leaderboard in the maze region without erasing startup text above
    def show_scores(self):
        self.in_submenu = True
        try:
            self.scores_event.clear()
            self.send({"cmd": "SCORES"})
            self.scores_event.wait(timeout=3)

            if not self.scores:
                lines = ["No high score records found yet!", "", "Press Enter to return to the game..."]
            else:
                lines = [
                    "High Scores",
                    f"{'Rank':<5} {'Name':<15} {'Class':<10} {'Steps':<8} {'Bosses':<8} {'Status':<10}",
                    "-" * 60,
                ]
                for idx, entry in enumerate(self.scores, 1):
                    lines.append(
                        f"{idx:<5} {entry.get('Player Name', ''):<15} {entry.get('Class', ''):<10} "
                        f"{entry.get('Steps', ''):<8} {entry.get('Bosses Defeated', ''):<8} {entry.get('Status', ''):<10}"
                    )
                lines.extend(["", "Press Enter to return to the game..."])

            self._draw_region(lines, trailing_newline=False)
            input()
        finally:
            self.in_submenu = False
            if self.running:
                self.render()

    # Joins the server (with either a new hero or loaded save data) and processes player commands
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

        # Start the background listener before sending JOIN so the initial maze renders cleanly
        threading.Thread(target=self.listen_loop, daemon=True).start()
        self.send(join_payload)
        self.joined_event.wait(timeout=5)

        try:
            while self.running:
                cmd = input().strip().upper()
                if not self.running:
                    break

                status = self.state.get("status")

                # During combat, only allow Attack or Run commands
                if status == "COMBAT":
                    if cmd in ("A", "R"):
                        self.send({"cmd": "COMBAT", "pid": self.pid, "action": cmd})
                    else:
                        self.render()
                else:
                    # During normal exploration, process movement, save, high score, or quit commands
                    if cmd in ("F", "L", "R"):
                        self.send({"cmd": "MOVE", "pid": self.pid, "action": cmd})
                    elif cmd == "S":
                        self.send({"cmd": "SAVE", "pid": self.pid})
                    elif cmd == "H":
                        self.show_scores()
                    elif cmd == "Q":
                        self.running = False
                        self.send({"cmd": "QUIT", "pid": self.pid})
                        print()
                        break
                    else:
                        self.render()
        finally:
            self.running = False
            self.sock.close()


if __name__ == "__main__":
    target_ip = input("Enter server IP (leave blank for 127.0.0.1): ").strip() or HOST
    GameClient(host=target_ip).run()