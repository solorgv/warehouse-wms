from app.paths import APP_ROOT, STATIC_ROOT

"""Windows control window. The WMS itself opens in an Edge application window."""
import argparse, os, sys, threading, webbrowser, subprocess, socket, queue
from pathlib import Path
import tkinter as tk
from tkinter import ttk, messagebox
from app.infrastructure.persistence.sqlite import Database
from app.interfaces.http.server import Server
from app.interfaces.cli.seed import seed


def open_app(url, base):
    edge = (
        Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)"))
        / "Microsoft/Edge/Application/msedge.exe"
    )
    if edge.exists():
        subprocess.Popen(
            [
                str(edge),
                "--app=" + url,
                "--user-data-dir=" + str(base / "browser-profile"),
                "--no-first-run",
                "--disable-background-mode",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    else:
        webbrowser.open(url)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int)
    parser.add_argument("--data")
    args = parser.parse_args()
    base = (
        Path(args.data)
        if args.data
        else Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "WarehouseOS"
    )
    base.mkdir(parents=True, exist_ok=True)
    log = (base / "server.log").open("a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = log
    if sys.stderr is None:
        sys.stderr = log
    root = tk.Tk()
    root.title("СкладOS · управление сервером")
    root.geometry("610x440")
    root.resizable(False, False)
    root.configure(bg="#f4f7f6")
    style = ttk.Style()
    style.theme_use("clam")
    style.configure("TButton", font=("Segoe UI", 10), padding=(13, 9))
    style.configure("Green.TButton", background="#137f68", foreground="white")
    style.map("Green.TButton", background=[("active", "#0b6a56")])
    head = tk.Frame(root, bg="#142a37", height=110)
    head.pack(fill="x")
    head.pack_propagate(False)
    tk.Label(head, text="СкладOS", font=("Segoe UI", 26, "bold"), fg="#e7f4ec", bg="#142a37").pack(
        anchor="w", padx=28, pady=(20, 0)
    )
    tk.Label(
        head,
        text="Локальная система управления складом",
        font=("Segoe UI", 10),
        fg="#88aa9f",
        bg="#142a37",
    ).pack(anchor="w", padx=29, pady=(1, 10))
    content = tk.Frame(root, bg="#f4f7f6")
    content.pack(fill="both", expand=True, padx=28, pady=24)
    state = tk.StringVar(value="Подготавливаем базу…")
    urlvar = tk.StringVar()
    tk.Label(
        content,
        textvariable=state,
        font=("Segoe UI", 13, "bold"),
        fg="#426a57",
        bg="#f4f7f6",
    ).pack(anchor="w")
    tk.Label(content, textvariable=urlvar, font=("Consolas", 11), fg="#6d8990", bg="#f4f7f6").pack(
        anchor="w", pady=(9, 14)
    )
    mode = tk.Label(
        content,
        text="Демонстрационные данные" if args.demo else "Рабочая база · отдельная от демонстрации",
        font=("Segoe UI", 10),
        fg="#8d9f9b",
        bg="#f4f7f6",
    )
    mode.pack(anchor="w", pady=(0, 16))
    server = None
    url = ""
    events = queue.Queue()
    started = False

    def launch():
        nonlocal server, url
        try:
            db = Database(base / ("demo.sqlite" if args.demo else "warehouse.sqlite"))
            if args.demo:
                seed(db)
            port = args.port or (8768 if args.demo else 8769)
            url = "http://127.0.0.1:" + str(port)
            static = STATIC_ROOT
            try:
                server = Server((args.host, port), db, static)
            except OSError:
                events.put(("existing", url))
                return
            server.start_worker()
            threading.Thread(target=server.serve_forever, daemon=True).start()
            events.put(("ready", url))
        except Exception as e:
            events.put(("error", str(e)))

    def poll():
        nonlocal started
        try:
            name, message = events.get_nowait()
            if name in ("ready", "existing"):
                started = True
                state.set("Сервер работает" if name == "ready" else "Сервер уже запущен")
                urlvar.set(message)
                open_button.configure(state="normal")
                open_app(message, base)
            else:
                state.set("Не удалось запустить")
                messagebox.showerror("СкладOS", message)
        except queue.Empty:
            pass
        root.after(200, poll)

    buttons = tk.Frame(content, bg="#f4f7f6")
    buttons.pack(fill="x", pady=(0, 18))
    open_button = ttk.Button(
        buttons,
        text="Открыть приложение",
        style="Green.TButton",
        command=lambda: open_app(url, base),
        state="disabled",
    )
    open_button.pack(side="left")
    ttk.Button(buttons, text="Папка базы", command=lambda: os.startfile(base)).pack(
        side="left", padx=10
    )

    def tsd_info():
        host = socket.gethostbyname(socket.gethostname())
        port = args.port or (8768 if args.demo else 8769)
        if args.host == "0.0.0.0":
            messagebox.showinfo(
                "Адрес ТСД",
                f"Откройте на терминале:\nhttp://{host}:{port}/tsd\n\nТерминал должен быть в той же сети.",
            )
        else:
            messagebox.showinfo(
                "ТСД в локальной сети",
                "Для доступа терминалов запустите файл TSD-Network.cmd.\nОн включает сетевой режим. Настройте доступ к порту в сети склада.",
            )

    ttk.Button(content, text="Как подключить ТСД", command=tsd_info).pack(anchor="w")
    tk.Label(
        content,
        text="База: " + str(base),
        font=("Segoe UI", 8),
        fg="#9baaa6",
        bg="#f4f7f6",
        wraplength=540,
        justify="left",
    ).pack(anchor="w", pady=(14, 0))

    def close():
        if server:
            server.shutdown()
            server.server_close()
        root.destroy()
        log.close()

    root.protocol("WM_DELETE_WINDOW", close)
    threading.Thread(target=launch, daemon=True).start()
    root.after(200, poll)
    root.mainloop()
