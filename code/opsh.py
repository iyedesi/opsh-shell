#!/usr/bin/env python3
import os
import sys
import subprocess
import signal
import shlex
import readline
import glob

# --- CONFIGURATION GLOBALE ---
HISTORY_FILE = os.path.expanduser("~/.opsh_history")
RC_FILE = os.path.expanduser("~/.opshrc")
LAST_EXIT_CODE = 0
LAST_BG_PID = 0

# Dictionnaire des alias obligatoires (commande opsh -> commande bash réelle)
ALIASES = {
    "list": "ls",
    "show": "cat",
    "copy": "cp",
    "move": "mv",
    "del": "rm",
    "newdir": "mkdir",
    "newfile": "touch"
}

BUILTINS = ["go", "quit", "path", "say", "info", "past", "osinfo", "export"]

# --- GESTION DES SIGNAUX (Jalon 3) ---
def handle_sigint(sig, frame):
    """Empêche Ctrl+C de fermer opsh (reproduit le comportement de Bash)."""
    print("\nopsh> ", end="", flush=True)

def handle_sigchld(sig, frame):
    """Récupère les processus fils terminés en arrière-plan (&) pour éviter les zombies."""
    try:
        while True:
            pid, _ = os.waitpid(-1, os.WNOHANG)
            if pid <= 0:
                break
    except ChildProcessError:
        pass

signal.signal(signal.SIGINT, handle_sigint)
signal.signal(signal.SIGCHLD, handle_sigchld)

# --- AUTO-COMPLÉTION VIA TOUCHE TAB (Jalon 5) ---
def completer(text, state):
    options = [cmd for cmd in list(ALIASES.keys()) + BUILTINS if cmd.startswith(text)]
    options += glob.glob(text + '*')
    return options[state] if state < len(options) else None

readline.set_completer(completer)
readline.parse_and_bind("tab: complete")

# --- EXPANSION DES VARIABLES & SUBSTITUTION (Jalons 4 & 5) ---
def expand_line(line):
    """Remplace $(...), `...`, $?, $!, $VAR et ${VAR}."""
    global LAST_EXIT_CODE, LAST_BG_PID
    
    # 1a. Substitution de commande $(...)
    while "$(" in line and ")" in line:
        start = line.find("$(")
        end = line.find(")", start)
        if end == -1:
            break
        sub_cmd = line[start+2:end]
        try:
            output = subprocess.check_output(sub_cmd, shell=True, text=True).strip()
        except Exception:
            output = ""
        line = line[:start] + output + line[end+1:]

    # 1b. Substitution de commande par backticks `...`
    while "`" in line:
        start = line.find("`")
        end = line.find("`", start + 1)
        if end == -1:
            break
        sub_cmd = line[start+1:end]
        try:
            output = subprocess.check_output(sub_cmd, shell=True, text=True).strip()
        except Exception:
            output = ""
        line = line[:start] + output + line[end+1:]

    # 2. Variables spéciales $? (dernier code de retour) et $! (dernier PID en arrière-plan)
    line = line.replace("$?", str(LAST_EXIT_CODE))
    line = line.replace("$!", str(LAST_BG_PID))

    # 3. Variables d'environnement ($VAR et ${VAR})
    return os.path.expandvars(line)

# --- COMMANDES INTERNES / BUILTINS (Jalon 2) ---
def run_builtin(tokens):
    """Exécute les commandes internes directement dans le processus père (non forkables)."""
    global LAST_EXIT_CODE
    cmd = tokens[0]
    args = tokens[1:]

    if cmd == "go":  # équivalent de cd
        target = args[0] if args else os.path.expanduser("~")
        try:
            os.chdir(target)
            LAST_EXIT_CODE = 0
        except FileNotFoundError:
            print(f"opsh: go: {target}: Aucun fichier ou dossier de ce type")
            LAST_EXIT_CODE = 1
        except NotADirectoryError:
            print(f"opsh: go: {target}: N'est pas un dossier")
            LAST_EXIT_CODE = 1
        return True

    elif cmd == "quit":  # équivalent de exit
        save_history()
        sys.exit(0)

    elif cmd == "path":  # équivalent de pwd
        print(os.getcwd())
        LAST_EXIT_CODE = 0
        return True

    elif cmd == "say":  # équivalent de echo
        print(" ".join(args))
        LAST_EXIT_CODE = 0
        return True

    elif cmd == "info":  # équivalent de help
        print("opsh - Mini-shell UIR/ESIN")
        print("Builtins : go (cd), quit (exit), path (pwd), say (echo), info (help), past (history), osinfo, export")
        print("Alias    : list (ls), show (cat), copy (cp), move (mv), del (rm), newdir (mkdir), newfile (touch)")
        print("Pipe     : utilisez '->' au lieu de '|'")
        LAST_EXIT_CODE = 0
        return True

    elif cmd == "past":  # équivalent de history
        for i in range(1, readline.get_current_history_length() + 1):
            print(f"{i}  {readline.get_history_item(i)}")
        LAST_EXIT_CODE = 0
        return True

    elif cmd == "osinfo":  # builtin obligatoire du sujet
        print("Systèmes d'Exploitation -- UIR/ESIN")
        LAST_EXIT_CODE = 0
        return True

    elif cmd == "export":  # définition de variables d'environnement
        for arg in args:
            if "=" in arg:
                k, v = arg.split("=", 1)
                os.environ[k] = v
        LAST_EXIT_CODE = 0
        return True

    return False

# --- ANALYSE DES REDIRECTIONS <, >, >> (Jalon 2) ---
def parse_redirections(tokens):
    """Sépare les arguments de commande des opérateurs de redirection."""
    stdin_file, stdout_file = None, None
    clean_tokens = []
    i = 0
    while i < len(tokens):
        if tokens[i] == "<" and i + 1 < len(tokens):
            stdin_file = open(tokens[i+1], "r")
            i += 2
        elif tokens[i] == ">" and i + 1 < len(tokens):
            stdout_file = open(tokens[i+1], "w")
            i += 2
        elif tokens[i] == ">>" and i + 1 < len(tokens):
            stdout_file = open(tokens[i+1], "a")
            i += 2
        else:
            clean_tokens.append(tokens[i])
            i += 1
    return clean_tokens, stdin_file, stdout_file

# --- EXÉCUTION D'UNE LIGNE DE COMMANDE (Jalons 1, 2, 3) ---
def execute_command(line):
    global LAST_EXIT_CODE, LAST_BG_PID
    line = line.strip()
    if not line or line.startswith("#"):
        return

    # 1. Expansion des variables et substitutions
    line = expand_line(line)

    # 2. Détection de l'exécution en arrière-plan (&)
    background = False
    if line.endswith("&"):
        background = True
        line = line[:-1].strip()

    # 3. Découpage par pipe personnalisé '->'
    pipe_segments = [seg.strip() for seg in line.split("->")]

    # --- CAS A : COMMANDE SIMPLE (SANS PIPE) ---
    if len(pipe_segments) == 1:
        try:
            tokens = shlex.split(pipe_segments[0])
        except ValueError as e:
            print(f"opsh: erreur de syntaxe : {e}")
            return
        if not tokens:
            return

        # Traduction des alias
        if tokens[0] in ALIASES:
            tokens[0] = ALIASES[tokens[0]]

        # Extraction des redirections
        try:
            tokens, stdin_f, stdout_f = parse_redirections(tokens)
        except FileNotFoundError as e:
            print(f"opsh: fichier introuvable : {e.filename}")
            LAST_EXIT_CODE = 1
            return

        # Exécution si c'est un builtin
        if tokens[0] in BUILTINS:
            old_stdout = sys.stdout
            if stdout_f:
                sys.stdout = stdout_f
            run_builtin(tokens)
            if stdout_f:
                sys.stdout = old_stdout
                stdout_f.close()
            if stdin_f:
                stdin_f.close()
            return

        # Exécution d'un programme externe via fork/exec (subprocess.Popen)
        try:
            proc = subprocess.Popen(tokens, stdin=stdin_f, stdout=stdout_f)
            if background:
                LAST_BG_PID = proc.pid
                print(f"[BG] PID {proc.pid}")
            else:
                proc.wait()
                LAST_EXIT_CODE = proc.returncode
        except FileNotFoundError:
            print(f"opsh: commande introuvable : {tokens[0]}")
            LAST_EXIT_CODE = 127
        finally:
            if stdin_f:
                stdin_f.close()
            if stdout_f:
                stdout_f.close()

    # --- CAS B : CHAÎNE DE PIPES '->' (ex: show f.txt -> wc -l) ---
    else:
        processes = []
        prev_pipe = None
        for idx, seg in enumerate(pipe_segments):
            tokens = shlex.split(seg)
            if tokens[0] in ALIASES:
                tokens[0] = ALIASES[tokens[0]]
            tokens, stdin_f, stdout_f = parse_redirections(tokens)

            # Support des builtins en entrée de pipe (ex: say bonjour -> wc -c)
            if tokens[0] in ["path", "say", "info", "past", "osinfo"]:
                r, w = os.pipe()
                old_stdout = sys.stdout
                sys.stdout = os.fdopen(w, 'w')
                run_builtin(tokens)
                sys.stdout.close()
                sys.stdout = old_stdout
                prev_pipe = os.fdopen(r, 'r')
                continue

            in_stream = stdin_f if stdin_f else prev_pipe
            out_stream = stdout_f if stdout_f else (subprocess.PIPE if idx < len(pipe_segments) - 1 else None)

            try:
                proc = subprocess.Popen(tokens, stdin=in_stream, stdout=out_stream)
            except FileNotFoundError:
                print(f"opsh: commande introuvable : {tokens[0]}")
                LAST_EXIT_CODE = 127
                return

            if prev_pipe:
                prev_pipe.close()
            prev_pipe = proc.stdout
            processes.append(proc)

        if not background and processes:
            for p in processes:
                p.wait()
            LAST_EXIT_CODE = processes[-1].returncode
        elif background and processes:
            LAST_BG_PID = processes[-1].pid
            print(f"[BG] PID {LAST_BG_PID}")

# --- MODE SCRIPT & FICHIER .opshrc (Jalons 5 & 6) ---
def eval_condition(cond_str):
    """Évalue une condition pour if/while (ex: [ -f f.txt ] ou [ $x != 3 ])."""
    cond_str = expand_line(cond_str).strip()
    if cond_str.startswith("[") and cond_str.endswith("]"):
        parts = shlex.split(cond_str[1:-1].strip())
        if len(parts) == 2 and parts[0] == "-f":
            return os.path.isfile(parts[1])
        if len(parts) == 2 and parts[0] == "-d":
            return os.path.isdir(parts[1])
        if len(parts) == 3:
            a, op, b = parts
            if op in ("=", "=="): return a == b
            if op == "!=": return a != b
            if op == "-eq": return int(a) == int(b)
            if op == "-ne": return int(a) != int(b)
            if op == "-lt": return int(a) < int(b)
            if op == "-gt": return int(a) > int(b)
    execute_command(cond_str)
    return LAST_EXIT_CODE == 0

def run_script(filepath):
    """Exécute un script .opsh avec support des structures if, for et while."""
    if not os.path.exists(filepath):
        print(f"opsh: fichier introuvable : {filepath}")
        return
    with open(filepath, "r") as f:
        lines = [l.strip() for l in f.readlines()]

    i = 0
    while i < len(lines):
        line = lines[i]

        # 1. Structure IF ... THEN ... (ELSE) ... FI
        if line.startswith("if "):
            cond = line[3:].split(";")[0].strip()
            then_block, else_block = [], []
            in_else = False
            i += 1
            while i < len(lines) and lines[i] != "fi":
                if lines[i] == "else":
                    in_else = True
                elif lines[i] != "then":
                    (else_block if in_else else then_block).append(lines[i])
                i += 1
            target_block = then_block if eval_condition(cond) else else_block
            for cmd in target_block:
                execute_command(cmd)

        # 2. Boucle FOR x IN ... DO ... DONE
        elif line.startswith("for ") and " in " in line:
            header = line.split(";")[0]
            _, var_name, _, items_str = header.split(" ", 3)
            items = expand_line(items_str).split()
            block = []
            i += 1
            while i < len(lines) and lines[i] != "done":
                if lines[i] != "do":
                    block.append(lines[i])
                i += 1
            for item in items:
                os.environ[var_name] = item
                for cmd in block:
                    execute_command(cmd)

        # 3. Boucle WHILE ... DO ... DONE
        elif line.startswith("while "):
            cond = line[6:].split(";")[0].strip()
            block = []
            i += 1
            while i < len(lines) and lines[i] != "done":
                if lines[i] != "do":
                    block.append(lines[i])
                i += 1
            guard = 0
            while eval_condition(cond) and guard < 1000:
                for cmd in block:
                    execute_command(cmd)
                guard += 1

        else:
            execute_command(line)
        i += 1

def load_history():
    if os.path.exists(HISTORY_FILE):
        readline.read_history_file(HISTORY_FILE)

def save_history():
    readline.write_history_file(HISTORY_FILE)

# --- BOUCLE PRINCIPALE REPL (Jalon 1) ---
def main():
    load_history()
    if os.path.exists(RC_FILE):
        run_script(RC_FILE)

    # Mode script : python3 code/opsh.py script.opsh
    if len(sys.argv) > 1:
        run_script(sys.argv[1])
        sys.exit(0)

    # Mode interactif
    while True:
        try:
            line = input("opsh> ")
            execute_command(line)
        except EOFError:  # Ctrl+D
            print()
            save_history()
            break

if __name__ == "__main__":
    main()
