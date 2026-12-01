import os
import threading
import time
from save_system import save_game, load_game, save_high_score, load_high_scores

from Playerinit import Player, mage, warrior, tank, healer
from maze import Maze, BOSS_STUN_TURNS
from maze_explorer import Explorer, show_status
from Combat import fight
from PlayerTest import choose_hero
from Server import GameServer
from Client import GameClient
from ScoreClient import sendMessage

CLASSES = {"mage": mage, "warrior": warrior, "tank": tank, "healer": healer}
SAVE_FILE = "savegame.json"
SCORE_FILE = "high_scores.csv"

def submitScore(name, cls, steps, bosses, status): #cls: class
    try:
        sendMessage(f"SUBMIT,{name},{cls},{steps},{bosses},{status}")
    except:
        print("Server is down, saving locally")
        save_high_score(SCORE_FILE, name, cls, steps, bosses, status)


#initializes a maze upon game start
class Play:
    def __init__(self, hero=None, maze=None, row=None, col=None, steps=0, bosses_defeated=0, boss_state=None):
        if hero is None:
            name = input("What is the name of your character? ")
            while True:
                choice = input("What class would you like to be? -help(TBD) for info").lower()
                if choice in CLASSES:
                    self.hero = CLASSES[choice](name)
                    break
                else:
                    print("Invalid, (mage, warrior, tank, healer)")

            self.maze = Maze()
            self.explorer = Explorer(self.maze)
        else:
            # Rebuild state from loaded save file
            self.hero = hero
            self.maze = maze if maze else Maze()
            self.explorer = Explorer(self.maze)
            if row is not None and col is not None:
                self.explorer.row = row
                self.explorer.col = col

        if boss_state:
            self.maze.load_boss_state(boss_state)

        self.exit = self.maze.find_exit()
        self.steps = steps
        self.bosses_defeated = bosses_defeated

    #Fights the boss on the player's cell, clears it on a win and logs the score on a loss
    def boss_fight(self):
        pos = (self.explorer.row, self.explorer.col)
        state = self.maze.get_boss_state(pos)
        enemy = Player("Goblin", state["health"], 10)
        result = fight(self.hero, enemy)

        if result == "win":
            self.maze.clear_boss(*pos)
            self.bosses_defeated += 1
        elif result == "ran away":
            #the boss keeps the damage it took and is frozen for a few steps so the player gets a head start
            state["health"] = enemy.health
            state["stun"] = BOSS_STUN_TURNS
        elif result == "lose":
            submitScore(self.hero.name, self.hero.__class__.__name__, self.steps, self.bosses_defeated, "DEFEATED")
        return result

    def game_loop(self):

        saved = False
        #ensuring that while the player is "alive" the game remains active allowing movement through the maze and engaging with the surroudings
        while self.hero.health > 0:

            #shows a new maze every turn to keep player symbol updated
            draw_maze(self.maze, self.explorer)
            show_status(self.explorer)

            # recieves players input for direction, movement as well as saving and quitting out
            choice = input("F = move, L = left, R = right, S = save, Q = quit: ").lower()

            if choice == "f":
                saved = False

                if self.explorer.move_forward():

                    # seeing if there is a boss, if so it engages the "fight" function from Combat
                    if self.maze.is_boss(
                        self.explorer.row,
                        self.explorer.col
                    ):
                        if self.boss_fight() == "lose":
                            break

                    # bosses then take one step toward the player (greedy), and fight if they reach them
                    elif self.maze.move_bosses((self.explorer.row, self.explorer.col)):
                        print("A boss caught you!")
                        if self.boss_fight() == "lose":
                            break

                    #reaching the exit cell in the right column wins the game
                    if (self.explorer.row, self.explorer.col) == self.exit:
                        draw_maze(self.maze, self.explorer)
                        print("You found the exit. You win!")

                        #Log high score on win
                        submitScore(self.hero.name, self.hero.__class__.__name__, self.steps, self.bosses_defeated, "VICTORY")
                        break

                #running the other possiblities so we dont run into an error and the recursion continues
                else:
                    print("There is a wall!")

            elif choice == "l":
                saved = False
                self.explorer.turn_left()

            elif choice == "r":
                saved = False
                self.explorer.turn_right()

            elif choice == "s":
                try:
                    save_game(SAVE_FILE, self.hero, self.explorer.row, self.explorer.col, self.maze, self.steps, {"bosses_defeated": self.bosses_defeated, "boss_state": self.maze.boss_state_to_list()})
                    saved = True
                    print("Game saved.")
                except (OSError, TypeError) as e:
                    print(f"Could not save: {e}")

            elif choice == "q":

                if not saved:
                    save_quit = input("would you like to save before you quit? ").lower()
                    if save_quit in ["y", "yes"]:
                        try:
                            save_game(SAVE_FILE, self.hero, self.explorer.row, self.explorer.col, self.maze, self.steps, {"bosses_defeated": self.bosses_defeated, "boss_state": self.maze.boss_state_to_list()})
                        except (OSError, TypeError) as e:
                            print(f"Could not save: {e}")
                break

            else:
                print("Invalid input")

        print("Game Over")


#Loops through the maze object to recreate and display it with a player symbol (an arrow) on the player's current position
def draw_maze(maze, explorer):

    print()

    #Checks row and column index(r,c) for each cell:
    #If it equals player position: set the cell to an arrow and append to line.
    #Otherwise appends the character that was already in the maze cell
    for r, row in enumerate(maze.grid):
        line = ""
        for c, cell in enumerate(row):
            if (r, c) == (explorer.row, explorer.col):
                char = explorer.direction.symbol
            else:
                char = cell
            line += char
        print(line)
    print()


def view_leaderboard():

    try:
        leaderboard = sendMessage("GET")
        scores = []
        for i in leaderboard.split("\n"):
            if i:
                name, cls, steps, bosses, status = i.split(",")
                scores.append({"Player Name": name, "Class": cls, "Steps": steps, "Bosses Defeated": bosses, "Status": status})

    except:
        scores = load_high_scores(SCORE_FILE)
    
    if not scores:
        print("\nNo high score records found yet!")
        return
    print("\nhigh scores")
    print(f"{'Rank':<5} {'Name':<15} {'Class':<10} {'Steps':<8} {'Bosses':<8} {'Status':<10}")
    print("-" * 60)
    for idx, entry in enumerate(scores, 1):
        print(
            f"{idx:<5} {entry.get('Player Name',''):<15} {entry.get('Class',''):<10} "
            f"{entry.get('Steps',''):<8} {entry.get('Bosses Defeated',''):<8} {entry.get('Status',''):<10}")


#Asks the player whether to start a new game or load savegame.json before connecting to the server IP
def launch_multiplayer(host="127.0.0.1"):
    while True:
        print("\n1. Start New Game")
        print("2. Load Saved Game")
        sub = input("Select an option (1-2): ").strip()

        if sub == "1":
            GameClient(host=host).run()
            break
        elif sub == "2":
            try:
                saved_data = load_game(SAVE_FILE)
                GameClient(host=host).run(saved_data=saved_data)
                break
            except FileNotFoundError:
                print(f"\nNo save file found at '{SAVE_FILE}'. Please start a new game.")
            except Exception as e:
                print(f"\nError loading save file: {e}")
                break
        else:
            print("Invalid selection! Please enter 1 or 2.")


def main():

    while True:
        print("\nDungeon Explorer")
        print("1. Start New Game (Single-Player)")
        print("2. Load Saved Game")
        print("3. Host Multiplayer Server")
        print("4. Join Multiplayer Game")
        print("5. View Leaderboard")
        print("6. Exit")

        choice = input("\nSelect an option (1-6): ").strip()

        if choice == "1":
            game = Play()
            game.game_loop()

        elif choice == "2":
            try:
                hero, row, col, dungeon, steps, extra = load_game(SAVE_FILE)
                bosses = extra.get("bosses_defeated", 0)
                game = Play(hero=hero, maze=dungeon, row=row, col=col, steps=steps, bosses_defeated=bosses, boss_state=extra.get("boss_state"))
                game.game_loop()
            except FileNotFoundError:
                print(f"\nNo save file found at '{SAVE_FILE}'. Please start a new game ")
            except Exception as e:
                print(f"\nError loading save file: {e}")

        elif choice == "3":
            try:
                #Start the multiplayer server on 0.0.0.0 in a background daemon thread so this terminal can also play
                threading.Thread(target=GameServer().start, daemon=True).start()
                time.sleep(0.2)
                launch_multiplayer(host="127.0.0.1")
            except (ConnectionRefusedError, OSError) as e:
                print(f"\nCould not host/connect to server: {e}")

        elif choice == "4":
            try:
                server_ip = input("Enter host IP address (leave blank for 127.0.0.1): ").strip() or "127.0.0.1"
                launch_multiplayer(host=server_ip)
            except (ConnectionRefusedError, OSError):
                print("\nCould not connect to server. Check the host IP or make sure the server is running.")

        elif choice == "5":
            view_leaderboard()

        elif choice == "6":
            print("Goodbye!")
            break

        else:
            print("Invalid selection! Please enter 1-6.")


if __name__ == '__main__':
    main()