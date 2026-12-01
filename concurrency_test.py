# Import threading, timing, JSON, and socket modules for multi-client concurrency testing
import threading
import time
import json
import socket
from Server import GameServer

# Use a separate port (5055) so tests do not conflict with a running main server on 5050
HOST, PORT = "127.0.0.1", 5055


# Simulates one player client connecting in its own thread and sending concurrent moves
def bot_player(name, cls, moves):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.connect((HOST, PORT))

        # Helper function to send a JSON request and parse the server's JSON reply
        def req(payload):
            s.sendall(json.dumps(payload).encode())
            raw = s.recv(8192).decode()
            return json.loads(raw) if raw else {}

        # Join the game, execute each move with a small delay so requests overlap, then quit
        pid = req({"cmd": "JOIN", "name": name, "class_type": cls})["pid"]
        for m in moves:
            time.sleep(0.05)
            last = req({"cmd": "MOVE", "pid": pid, "action": m})
        req({"cmd": "QUIT", "pid": pid})

        # Print this simulated player's final position and step count
        print(f"{name}: final pos={last['player']['pos']}, steps={last['player']['steps']}")


if __name__ == "__main__":
    # Start the multi-threaded server in a background daemon thread
    threading.Thread(target=GameServer(HOST, PORT).start, daemon=True).start()
    time.sleep(0.2)

    # Create 4 client threads that connect and move through the dungeon simultaneously
    bots = [
        threading.Thread(target=bot_player, args=(n, c, ["F", "F", "R", "F"]))
        for n, c in [("Player 1", "warrior"), ("Player 2", "mage"), ("Player 3", "tank"), ("Player 4", "healer")]
    ]

    # Start all 4 threads at once and wait until every client finishes
    for b in bots:
        b.start()
    for b in bots:
        b.join()

    print("4 clients finished loading")