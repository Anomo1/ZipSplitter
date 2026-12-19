"""The window. All slow work runs on threads, the window only shows where it stands."""

from __future__ import annotations

import ctypes
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from collections.abc import Callable, Sequence
from pathlib import Path
from tkinter import filedialog
from tkinter import font as tkfont
from typing import Any, Literal

from .files import KINDS, Cancelled, ZipSplitterError, format_size, parse_size
from .join import Joiner, JoinResult
from .pack import MIN_LIMIT, ORDERS, Box, Packer, Plan, Result, make_plan
from .sources import archive_ending, is_set_zip, scan_sources

# Spruce and frost, plus one strip of pink tape for the thing to look at.
INK, INK_UP, INK_LINE = "#12352d", "#1d483e", "#5f897d"
FROST, TRACK, LEAF, WHITE = "#e8efee", "#cbd9d5", "#2f7a64", "#ffffff"
TAPE, TAPE_UP = "#ff6fa8", "#ff8dbb"
ON_INK_SOFT, ON_FROST_SOFT = "#b4cdc5", "#46635b"

# Email services promise 20 to 25 MB, but mailing a file makes it a third bigger.
SIZES = [("Email", 18_000_000), ("Discord", 20_000_000), ("Telegram, WhatsApp", 2_000_000_000)]
DEFAULT_SIZE = 2
EVERYTHING = "Everything"
ICON_SIZES = (30, 38, 45, 60, 112, 140, 168, 224)  # in icon-sizes.png


def plural(count: int, word: str) -> str:
    return f"{count:,} {word}" + ("" if count == 1 else "s")


def wants_motion() -> bool:
    if os.name != "nt":
        return True
    on = ctypes.c_int(1)
    ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(on), 0)  # SPI_GETCLIENTAREAANIMATION
    return bool(on.value)


def open_folder(path: str) -> None:
    if not os.path.isdir(path):  # opening a file would run it
        return
    if sys.platform == "win32":
        os.startfile(path)
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path])


class Look:
    """Fonts and lengths for this screen's scaling."""

    def __init__(self, root: tk.Tk) -> None:
        self.scale = max(1.0, root.winfo_fpixels("1i") / 96)
        families = set(tkfont.families(root))
        plain = next((f for f in ("Bahnschrift", "Avenir Next", "Cantarell") if f in families), "TkDefaultFont")
        strong = next((f for f in ("Bahnschrift SemiBold", "Avenir Next Demi Bold") if f in families), plain)
        weight = "bold" if strong == plain else "normal"

        def make(family: str, size: int, weight: str = "normal") -> tkfont.Font:
            return tkfont.Font(root, family=family, size=-self.px(size), weight=weight)  # type: ignore[arg-type]

        self.small = make(plain, 13)
        self.body = make(plain, 15)
        self.strong = make(strong, 15, weight)
        self.title = make(strong, 20, weight)
        self.huge = make(strong, 46, weight)

    def px(self, length: float) -> int:
        return round(length * self.scale)

    @staticmethod
    def fit(font: tkfont.Font, text: str, width: int) -> str:
        """Shorten in the middle, where names differ least."""
        if font.measure(text) <= width:
            return text
        low, high = 0, len(text)
        while low < high:
            keep = (low + high + 1) // 2
            if font.measure(text[: keep // 2] + "…" + text[len(text) - (keep - keep // 2) :]) <= width:
                low = keep
            else:
                high = keep - 1
        return text[: low // 2] + "…" + text[len(text) - (low - low // 2) :] if low else "…"


class Button(tk.Button):
    def __init__(
        self,
        parent: tk.Misc,
        look: Look,
        text: str,
        command: Callable[[], object],
        colors: tuple[str, str, str],
        font: tkfont.Font | None = None,
        pad: tuple[int, int] = (12, 5),
    ) -> None:
        super().__init__(
            parent,
            text=text,
            command=command,
            font=font or look.body,
            relief="flat",
            overrelief="flat",
            bd=0,
            cursor="hand2",
            padx=look.px(pad[0]),
            pady=look.px(pad[1]),
            highlightthickness=look.px(2),
            highlightbackground=str(parent["bg"]),
        )
        self.paint(colors)
        self.bind("<Return>", lambda _: self.invoke())
        self.bind("<Enter>", lambda _: self._shade(True))
        self.bind("<Leave>", lambda _: self._shade(False))

    def paint(self, colors: tuple[str, str, str]) -> None:
        """(background, background under the mouse, text)"""
        self._colors = colors
        base, up, text = colors
        ring = WHITE if str(self.master["bg"]) == INK else INK
        self.config(bg=base, fg=text, activebackground=up, activeforeground=text, highlightcolor=ring)
        self.config(disabledforeground=ON_INK_SOFT if base in (INK, INK_UP) else ON_FROST_SOFT)

    def _shade(self, up: bool) -> None:
        if self["state"] != "disabled":
            self.config(bg=self._colors[1 if up else 0])


class SizePicker(tk.Frame):
    """One row per size, the last one to type your own."""

    def __init__(self, parent: tk.Misc, look: Look, changed: Callable[[], None]) -> None:
        super().__init__(parent, bg=INK)
        self.look, self.changed = look, changed
        self.choice = tk.IntVar(self, DEFAULT_SIZE)
        self.rows: list[tk.Frame] = []
        self.radios: list[tk.Radiobutton] = []
        self.typed = tk.StringVar(self, "100 MB")
        for number, (name, size) in enumerate([*SIZES, ("My own", 0)]):
            row = tk.Frame(self, bg=INK, highlightthickness=look.px(2), highlightbackground=INK, cursor="hand2")
            row.pack(fill="x")
            radio = tk.Radiobutton(
                row,
                text=name,
                variable=self.choice,
                value=number,
                command=self._picked,
                font=look.body,
                indicatoron=False,
                relief="flat",
                offrelief="flat",
                overrelief="flat",
                bd=0,
                anchor="w",
                padx=look.px(12),
                pady=look.px(6),
                highlightthickness=0,
                cursor="hand2",
            )
            radio.pack(side="left", fill="x", expand=True)
            if size:
                side: tk.Widget = tk.Label(row, text=format_size(size), font=look.body, padx=look.px(12))
                side.bind("<Button-1>", lambda _, r=radio: r.invoke())  # type: ignore[misc]
            else:
                side = self.entry = text_entry(row, look, self.typed, width=9)
                self.entry.config(justify="right")
                self.entry.bind("<FocusIn>", lambda _: self._use_typed())
            side.pack(side="right", fill="y")
            radio.bind("<FocusIn>", lambda _, f=row: f.config(highlightbackground=WHITE))  # type: ignore[misc]
            radio.bind("<FocusOut>", lambda _, f=row: f.config(highlightbackground=INK))  # type: ignore[misc]
            radio.bind("<Up>", lambda _, n=number: self._step(n - 1))  # type: ignore[misc]
            radio.bind("<Down>", lambda _, n=number: self._step(n + 1))  # type: ignore[misc]
            self.rows.append(row)
            self.radios.append(radio)
        self.typed.trace_add("write", lambda *_: self.changed())
        self._paint()

    def value(self) -> int | None:
        number = self.choice.get()
        return SIZES[number][1] if number < len(SIZES) else parse_size(self.typed.get())

    def enable(self, on: bool) -> None:
        for widget in (*self.radios, self.entry):
            widget.configure({"state": "normal" if on else "disabled"})

    def _step(self, number: int) -> str:
        if 0 <= number < len(self.radios):
            self.radios[number].focus_set()
            self.radios[number].invoke()
        return "break"

    def _use_typed(self) -> None:
        if self.choice.get() != len(SIZES):
            self.choice.set(len(SIZES))
            self._paint()
            self.changed()

    def _picked(self) -> None:
        self._paint()
        if self.choice.get() == len(SIZES) and self.focus_get() not in self.radios:
            self.entry.focus_set()
        self.changed()

    def _paint(self) -> None:
        for number, row in enumerate(self.rows):
            on = number == self.choice.get()
            back, text = (FROST, INK) if on else (INK, FROST)
            for widget in row.winfo_children():
                if widget is not self.entry:
                    widget.configure({"bg": back, "fg": text})
            self.radios[number].config(
                selectcolor=back,
                activebackground=back if on else INK_UP,
                activeforeground=text,
                disabledforeground=text,
            )
            row.config(bg=back)


def text_entry(parent: tk.Misc, look: Look, variable: tk.StringVar, width: int = 0) -> tk.Entry:
    return tk.Entry(
        parent,
        textvariable=variable,
        font=look.body,
        bg=INK_UP,
        fg=WHITE,
        disabledbackground=INK_UP,
        disabledforeground=ON_INK_SOFT,
        insertbackground=WHITE,
        selectbackground=TAPE,
        selectforeground=INK,
        relief="flat",
        bd=look.px(5),
        highlightthickness=look.px(1),
        highlightbackground=INK_LINE,
        highlightcolor=WHITE,
        **({"width": width} if width else {}),  # type: ignore[arg-type]
    )


class BoxList(tk.Canvas):
    """The zips as bars that fill up. Draws only the visible rows, so 100,000 files are fine."""

    def __init__(self, parent: tk.Misc, look: Look) -> None:
        super().__init__(parent, bg=FROST, highlightthickness=look.px(2), highlightbackground=FROST, takefocus=1)
        self.config(highlightcolor=LEAF)
        self.look = look
        self.row_height = look.px(34)
        self.boxes: Sequence[Box] = []
        self.left_out: list[tuple[str, str]] = []
        self.busy = False
        self.expanded: set[int] = set()  # index of a box, -1 for what was left out
        self.cursor = 0
        self.top = 0.0  # first visible row
        self.shown: dict[int, float] = {}
        self.motion = wants_motion()
        self._timer: str | None = None
        self.bind("<Configure>", lambda _: self.redraw())
        self.bind("<MouseWheel>", lambda e: self.scroll(-e.delta / 40))
        self.bind("<Button-4>", lambda _: self.scroll(-3))
        self.bind("<Button-5>", lambda _: self.scroll(3))
        self.bind("<Button-1>", self._click)
        self.bind("<B1-Motion>", self._drag)
        self.bind("<FocusIn>", lambda _: self.redraw())
        self.bind("<FocusOut>", lambda _: self.redraw())
        for key, step in (("<Up>", -1), ("<Down>", 1), ("<Prior>", -10), ("<Next>", 10)):
            self.bind(key, lambda _, s=step: self._move(s))  # type: ignore[misc]
        for key in ("<Return>", "<space>"):
            self.bind(key, lambda _: self.toggle(self.cursor))

    def show(self, boxes: Sequence[Box], left_out: list[tuple[str, str]], busy: bool = False) -> None:
        self.boxes, self.left_out, self.busy = boxes, left_out, busy
        first = self._groups()[0] if self._groups() else 0
        self.cursor = max(first, min(self.cursor, len(boxes) - 1))
        self.redraw()

    def reset(self) -> None:
        self.expanded.clear()
        self.cursor, self.top = 0, 0.0

    def _groups(self) -> range:
        return range(-1 if self.left_out else 0, len(self.boxes))

    def _children(self, group: int) -> Sequence[tuple[str, Any]]:
        if group not in self.expanded:
            return ()
        # A copy, because the packer may take the last file out again while it is drawn.
        return self.left_out if group < 0 else list(self.boxes[group].items)

    def _row_count(self) -> int:
        return len(self._groups()) + sum(len(self._children(g)) for g in self.expanded if g in self._groups())

    def _row_of(self, group: int) -> int:
        groups = self._groups()
        return group - groups.start + sum(len(self._children(g)) for g in self.expanded if g in groups and g < group)

    def _visible_rows(self) -> float:
        return self.winfo_height() / self.row_height

    def scroll(self, rows: float) -> None:
        self.top += rows
        self.redraw()

    def _move(self, step: int) -> str:
        groups = self._groups()
        if groups:
            self.cursor = max(groups.start, min(self.cursor + step, groups.stop - 1))
            row = self._row_of(self.cursor)
            self.top = min(max(self.top, row + 1 - int(self._visible_rows())), row)
            self.redraw()
        return "break"

    def toggle(self, group: int) -> None:
        if group in self._groups():
            self.expanded ^= {group}
            self.cursor = group
            self.redraw()

    def _click(self, event: tk.Event) -> None:
        self.focus_set()
        if self._bar_area() and event.x > self.winfo_width() - self.look.px(16):
            self._drag(event)
            return
        row = int(self.top + event.y / self.row_height)
        for group in self._groups():
            if row == 0:
                self.toggle(group)
                return
            row -= 1 + len(self._children(group))
            if row < 0:
                return

    def _bar_area(self) -> bool:
        return self._row_count() > self._visible_rows()

    def _drag(self, event: tk.Event) -> None:
        if self._bar_area() and event.x > self.winfo_width() - self.look.px(40):
            self.top = event.y / self.winfo_height() * self._row_count() - self._visible_rows() / 2
            self.redraw()

    def redraw(self) -> None:
        if self._timer:
            self.after_cancel(self._timer)
            self._timer = None
        self.delete("all")
        px, height, width = self.look.px, self.row_height, self.winfo_width()
        total, fits = self._row_count(), self._visible_rows()
        self.top = max(0.0, min(self.top, total - fits))
        right = width - px(18)
        bar_left, bar_right = px(64), right - px(190)
        moving = False
        focused = self.focus_get() is self
        row = 0
        for group in self._groups():
            children = self._children(group)
            if row > self.top + fits:
                break
            if row + 1 + len(children) < self.top:
                row += 1 + len(children)
                continue
            y = (row - self.top) * height
            middle = y + height / 2
            if group == self.cursor and focused:
                self.create_rectangle(px(2), y + px(2), right + px(4), y + height - px(2), fill=TRACK, width=0)
            a, b = px(3), px(5)
            if group in self.expanded:
                arrow = (px(14) - b, middle - a, px(14) + b, middle - a, px(14), middle + a)
            else:
                arrow = (px(14) - a, middle - b, px(14) - a, middle + b, px(14) + a, middle)
            self.create_polygon(arrow, fill=ON_FROST_SOFT)
            if group < 0:
                text = f"{plural(len(self.left_out), 'item')} left out"
                self.create_rectangle(px(28), middle - px(9), px(32), middle + px(9), fill=TAPE, width=0)
                self.create_text(px(42), middle, text=text, font=self.look.strong, fill=INK, anchor="w")
            else:
                box = self.boxes[group]
                goal = min(1.0, box.used / box.limit)
                fill = self.shown.get(group, 0.0)
                fill = goal if not self.motion or abs(goal - fill) < 0.004 else fill + (goal - fill) * 0.4
                moving |= fill != goal
                self.shown[group] = fill
                self.create_text(px(30), middle, text=f"{group + 1:02}", font=self.look.strong, fill=INK, anchor="w")
                edge = bar_left + (bar_right - bar_left) * fill
                top, bottom = middle - px(7), middle + px(7)
                self.create_rectangle(bar_left, top, bar_right, bottom, fill=TRACK, width=0)
                self.create_rectangle(bar_left, top, edge, bottom, fill=LEAF, width=0)
                if self.busy and 0 < fill < 0.985:
                    self.create_rectangle(edge - px(4), top, edge, bottom, fill=TAPE, width=0)
                size = format_size(box.used) if box.items else ""
                self.create_text(right - px(94), middle, text=size, font=self.look.body, fill=INK, anchor="e")
                count = plural(len(box.items), "file") if box.items else "waiting"
                self.create_text(right, middle, text=count, font=self.look.small, fill=ON_FROST_SOFT, anchor="e")
            row += 1
            first = max(0, int(self.top) - row)
            last = min(len(children), int(self.top + fits) + 2 - row)
            for n in range(first, last):
                name, detail = children[n]
                y = (row + n - self.top + 0.5) * height
                note = format_size(detail) if isinstance(detail, int) else detail
                room = right - bar_left - self.look.small.measure(note) - px(24)
                name = self.look.fit(self.look.small, name.partition("/")[2] or name, room)
                self.create_text(bar_left, y, text=name, font=self.look.small, fill=INK, anchor="w")
                self.create_text(right, y, text=note, font=self.look.small, fill=ON_FROST_SOFT, anchor="e")
            row += len(children)
        if total > fits:
            whole = self.winfo_height()
            length = max(px(28), whole * fits / total)
            y = (whole - length) * self.top / (total - fits)
            self.create_rectangle(width - px(8), y, width - px(3), y + length, fill=ON_FROST_SOFT, width=0)
        if moving:
            self._timer = self.after(16, self.redraw)


class DropZone(tk.Canvas):
    """What fills the window before there is a folder."""

    def __init__(
        self,
        parent: tk.Misc,
        look: Look,
        icon: tk.PhotoImage,
        choose_folder: Callable[[], None],
        choose_files: Callable[[], None],
    ) -> None:
        super().__init__(parent, bg=FROST, highlightthickness=0)
        self.look, self.icon = look, icon
        self.hot = False
        self.config(cursor="hand2")
        self.bind("<Button-1>", lambda _: choose_files() if "files" in self.gettags("current") else choose_folder())
        self.bind("<Configure>", lambda _: self.draw())

    def set_hot(self, hot: bool) -> None:
        if hot != self.hot:
            self.hot = hot
            self.draw()

    def draw(self) -> None:
        self.delete("all")
        px, w, h = self.look.px, self.winfo_width(), self.winfo_height()
        gap, middle = px(28), h / 2 + px(24)
        self.create_rectangle(
            gap, gap, w - gap, h - gap, width=px(2), dash=(8, 6), outline=INK, fill=TAPE if self.hot else FROST
        )
        self.create_image(w / 2, middle - px(78), image=self.icon)
        title = "Let go to add it" if self.hot else "Drop folders, files or archives"
        self.create_text(w / 2, middle + px(18), text=title, font=self.look.title, fill=INK)
        soft = INK if self.hot else ON_FROST_SOFT
        hint = "or click to pick a folder. Archives are opened for you."
        self.create_text(w / 2, middle + px(48), text=hint, font=self.look.body, fill=soft)
        link = self.create_text(
            w / 2, middle + px(84), text="Choose files instead", font=self.look.strong, fill=INK, tags=("files",)
        )
        x0, _, x1, y1 = self.bbox(link)
        self.create_line(x0, y1, x1, y1, fill=INK, width=px(1), tags=("files",))


class App:
    def __init__(self, root: tk.Tk, sources: Sequence[str] = ()) -> None:
        self.root = root
        self.look = look = Look(root)
        self.sources: list[str] = []
        self.output = ""  # empty means next to the folder
        self.state = "empty"
        self.plan: Plan | None = None
        self.job: Packer | Joiner | None = None
        self.finished_folder = ""
        self.ticket = 0  # goes up with every change, older answers are dropped
        self.answers: queue.SimpleQueue[tuple[int, Callable[[Any], None], Any]] = queue.SimpleQueue()
        self.delay: str | None = None
        self.closing = False

        root.title("ZipSplitter")
        root.configure(bg=FROST)
        width, height = look.px(980), min(look.px(700), root.winfo_screenheight() - look.px(90))
        root.geometry(f"{width}x{height}")
        root.minsize(look.px(820), min(height, look.px(620)))
        here = Path(__file__).parent
        self.icon = tk.PhotoImage(master=root, file=str(here / "icon.png"))
        # Tk cannot shrink pictures smoothly, so the sheet holds every size side by side.
        sheet = tk.PhotoImage(master=root, file=str(here / "icon-sizes.png"))
        self.icon_drop, self.icon_mark = (self._from_sheet(sheet, look.px(n)) for n in (112, 30))
        if sys.platform == "win32":
            root.iconbitmap(default=str(here / "icon.ico"))
        else:
            root.iconphoto(True, self.icon)

        self._build_side()
        self._build_main()
        self._accept_drops()
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Escape>", lambda _: self.stop())
        self._show_state()
        self._pump()
        if sources:
            self.add(*sources)

    # Building the window

    def _from_sheet(self, sheet: tk.PhotoImage, wanted: int) -> tk.PhotoImage:
        size = min(ICON_SIZES, key=lambda n: abs(n - wanted))
        x = sum(n for n in ICON_SIZES if n < size)
        picture = tk.PhotoImage(master=self.root, width=size, height=size)
        self.root.tk.call(picture, "copy", sheet, "-from", x, 0, x + size, size)
        return picture

    def _build_side(self) -> None:
        look, px = self.look, self.look.px
        side = tk.Frame(self.root, bg=INK, width=px(318), padx=px(20))
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        quiet = (INK_UP, LEAF, WHITE)

        # From the bottom up first, so a low window hides options and never the button.
        self.join_button = Button(
            side, look, "Put a set back together", self.choose_set, (INK, INK_UP, ON_INK_SOFT), look.small
        )
        self.join_button.pack(side="bottom", fill="x", pady=(0, px(12)))
        self.main_button = Button(side, look, "", self.main_action, (TAPE, TAPE_UP, INK), look.title, (12, 9))
        self.main_button.pack(side="bottom", fill="x", pady=(px(12), px(4)))

        head = tk.Frame(side, bg=INK)
        head.pack(fill="x", pady=(px(18), px(14)))
        tk.Label(head, image=self.icon_mark, bg=INK, bd=0).pack(side="left")
        tk.Label(head, text="ZipSplitter", font=look.title, bg=INK, fg=WHITE).pack(side="left", padx=px(8))

        def line(title: str) -> tk.Frame:
            row = tk.Frame(side, bg=INK)
            row.pack(fill="x", pady=(0, px(8)))
            tk.Label(row, text=title, font=look.small, bg=INK, fg=ON_INK_SOFT, width=9, anchor="w").pack(side="left")
            return row

        def place(title: str, command: Callable[[], None]) -> tuple[tk.Label, Button]:
            row = line(title)
            button = Button(row, look, "Change", command, quiet, look.small, (8, 2))
            button.pack(side="right")
            label = tk.Label(row, font=look.body, bg=INK, fg=WHITE, anchor="w")
            label.pack(side="left", fill="x", expand=True)
            return label, button

        self.folder_label, self.folder_button = place("From", self.choose_source)
        self.output_label, self.output_button = place("Save to", self.choose_output)

        tk.Label(side, text="Every zip stays under", font=look.small, bg=INK, fg=ON_INK_SOFT, anchor="w").pack(
            fill="x", pady=(px(10), px(4))
        )
        self.sizes = SizePicker(side, look, self.changed)
        self.sizes.pack(fill="x", pady=(0, px(16)))

        self.order = tk.StringVar(self.root, next(iter(ORDERS)))
        self.kind = tk.StringVar(self.root, EVERYTHING)
        self.exclude = tk.StringVar(self.root, "")

        def menu(title: str, variable: tk.StringVar, options: list[str]) -> tk.Menubutton:
            button = tk.Menubutton(
                line(title),
                textvariable=variable,
                font=look.body,
                bg=INK_UP,
                fg=WHITE,
                activebackground=LEAF,
                activeforeground=WHITE,
                disabledforeground=ON_INK_SOFT,
                relief="flat",
                anchor="w",
                padx=px(10),
                pady=px(5),
                cursor="hand2",
                takefocus=1,
                highlightthickness=px(1),
                highlightbackground=INK_LINE,
                highlightcolor=WHITE,
            )
            choices = tk.Menu(button, tearoff=False, font=look.body, bg=WHITE, fg=INK, bd=0)
            choices.config(activebackground=INK, activeforeground=WHITE, selectcolor=INK)
            for option in options:
                choices.add_radiobutton(label=option, variable=variable, value=option, command=self.changed)
            button.config(menu=choices)
            button.pack(side="left", fill="x", expand=True)
            return button

        self.order_menu = menu("Order", self.order, list(ORDERS))
        self.kind_menu = menu("Take", self.kind, [EVERYTHING, *KINDS])
        self.exclude_entry = text_entry(line("Leave out"), look, self.exclude)
        self.exclude_entry.pack(side="left", fill="x", expand=True)
        self.exclude.trace_add("write", lambda *_: self.changed())
        tk.Label(
            side, text="For example: node_modules, *.tmp, mp4", font=look.small, bg=INK, fg=ON_INK_SOFT, anchor="e"
        ).pack(fill="x")

    def _build_main(self) -> None:
        look, px = self.look, self.look.px
        self.main = tk.Frame(self.root, bg=FROST)
        self.main.pack(side="left", fill="both", expand=True)
        self.drop = DropZone(self.main, look, self.icon_drop, self.choose_folder, self.choose_files)
        self.work = tk.Frame(self.main, bg=FROST, padx=px(28), pady=px(22))
        self.headline = tk.Label(self.work, font=look.huge, bg=FROST, fg=INK, anchor="w", justify="left")
        self.headline.pack(fill="x")
        self.detail = tk.Label(self.work, font=look.body, bg=FROST, fg=ON_FROST_SOFT, anchor="nw", justify="left")
        self.detail.pack(fill="x", pady=(px(2), px(8)))
        self.progress = tk.Canvas(self.work, height=px(6), bg=FROST, highlightthickness=0)
        self.progress.pack(fill="x", pady=(0, px(14)))
        self.list = BoxList(self.work, look)
        self.list.pack(fill="both", expand=True)
        self.work.bind("<Configure>", lambda e: self._wrap(e.width - px(60)))

    def _wrap(self, width: int) -> None:
        self.headline.config(wraplength=width)
        self.detail.config(wraplength=width)

    def _accept_drops(self) -> None:
        register = getattr(self.root, "drop_target_register", None)
        if not register:
            return
        register("DND_Files")

        def over(event: Any) -> str:
            self.drop.set_hot(event.name != "<<DropLeave>>")
            return "refuse_drop" if self.busy else "copy"

        def dropped(event: Any) -> str:
            self.drop.set_hot(False)
            paths = self.root.tk.splitlist(event.data)
            # Returning first lets Explorer finish its side of the drop.
            self.root.after(10, lambda: self.add(*paths))
            return "copy"

        for name in ("<<DropEnter>>", "<<DropLeave>>"):
            self.root.dnd_bind(name, over)  # type: ignore[attr-defined]
        self.root.dnd_bind("<<Drop>>", dropped)  # type: ignore[attr-defined]

    # Threads

    @property
    def busy(self) -> bool:
        return self.state in ("packing", "joining")

    def _background(self, work: Callable[[], Any], done: Callable[[Any], None]) -> None:
        ticket = self.ticket

        def run() -> None:
            try:
                answer = work()
            except Exception as error:
                answer = error
            self.answers.put((ticket, done, answer))

        threading.Thread(target=run, daemon=True).start()

    def _pump(self) -> None:
        try:
            while not self.answers.empty():
                ticket, done, answer = self.answers.get()
                if ticket == self.ticket:
                    done(answer)
            if self.busy:
                self._show_progress()
        finally:
            if self.closing and not self.busy:
                self.root.destroy()
            else:
                self.root.after(50, self._pump)

    # What the user can do

    def main_action(self) -> None:
        if self.busy:
            self.stop()
        elif self.state == "done":
            open_folder(self.finished_folder)
        elif self.state == "ready":
            self.pack()
        elif self.state in ("empty", "problem"):
            self.choose_folder()

    def add(self, *paths: str) -> None:
        if self.busy:
            return
        paths = tuple(p for p in paths if p)
        if not paths:
            return
        missing = [p for p in paths if not os.path.exists(p)]
        if missing:
            self._problem("Not found", f"{os.path.basename(missing[0]) or missing[0]} does not exist any more.")
        elif all(is_set_zip(p) for p in paths):
            self.join(paths[0])  # zips made by ZipSplitter go back together
        else:
            self.sources = [os.path.abspath(p) for p in paths]
            self.list.reset()
            self.refresh()

    def choose_folder(self) -> None:
        if path := filedialog.askdirectory(parent=self.root, title="Folder to split", mustexist=True):
            self.add(path)

    def choose_files(self) -> None:
        kinds = [
            ("Files and archives", "*.*"),
            ("Archives", "*.zip *.7z *.rar *.tar *.tar.gz *.tgz *.tar.xz *.tar.bz2"),
        ]
        if paths := filedialog.askopenfilenames(parent=self.root, title="Files to split", filetypes=kinds):
            self.add(*self.root.tk.splitlist(paths))

    def choose_source(self) -> None:
        """The Change button: a folder or files, picked from a small menu under it."""
        menu = tk.Menu(self.root, tearoff=False, font=self.look.body, bg=WHITE, fg=INK, bd=0)
        menu.config(activebackground=INK, activeforeground=WHITE)
        menu.add_command(label="A folder", command=self.choose_folder)
        menu.add_command(label="Files or archives", command=self.choose_files)
        button = self.folder_button
        menu.tk_popup(button.winfo_rootx(), button.winfo_rooty() + button.winfo_height())

    def choose_output(self) -> None:
        start = self._output()
        if path := filedialog.askdirectory(parent=self.root, title="Where the zips go", initialdir=start or None):
            self.output = os.path.abspath(path)
            self.changed()

    def choose_set(self) -> None:
        path = filedialog.askopenfilename(
            parent=self.root, title="Pick any zip of the set", filetypes=[("Zip files", "*.zip")]
        )
        if path:
            self.join(path)

    def changed(self) -> None:
        """A setting changed: plan again, after a short pause while typing."""
        if self.busy or not self.sources:
            return
        if self.delay:
            self.root.after_cancel(self.delay)
        self.ticket += 1
        self.plan = None  # what is on screen no longer counts
        self.main_button.config(state="disabled")
        self.delay = self.root.after(180, self.refresh)

    def refresh(self) -> None:
        if self.delay:
            self.root.after_cancel(self.delay)
            self.delay = None
        self.ticket += 1
        ticket = self.ticket
        self.plan = None
        limit = self.sizes.value()
        if limit is None:
            self._problem("What size?", "Type the largest size a zip may have, like 700 MB or 1.5 GB.", "Make zips")
            return
        if limit < MIN_LIMIT:
            self._problem("A bit more", f"The smallest size is {format_size(MIN_LIMIT)}.", "Make zips")
            return
        sources, order = list(self.sources), self.order.get()
        exclude = self.exclude.get().split(",")
        kind = None if self.kind.get() == EVERYTHING else self.kind.get()

        def stale() -> bool:
            return self.ticket != ticket

        self._background(
            lambda: make_plan(scan_sources(sources, exclude, kind, stale), limit, order, stale), self._planned
        )
        self.state = "looking"
        self._show_state()

    def _planned(self, answer: Plan | Exception) -> None:
        if isinstance(answer, Exception):
            self._failed(answer)
            return
        if not answer.jobs:
            what = (
                "Nothing in there matches what you want to take."
                if self._filtered()
                else "There is nothing in there to zip."
            )
            self._problem("No files", what)
            return
        self.plan = answer
        self.state = "ready"
        self._show_state()

    def _filtered(self) -> bool:
        return self.kind.get() != EVERYTHING or bool(self.exclude.get().strip(" ,"))

    def pack(self) -> None:
        if not self.plan:
            return
        self.ticket += 1
        self._start(Packer(self.plan, self._output()), "packing")

    def join(self, path: str) -> None:
        if not self.busy:
            self.ticket += 1
            self._start(Joiner(path), "joining")

    def _start(self, job: Packer | Joiner, state: str) -> None:
        if self.delay:
            self.root.after_cancel(self.delay)
            self.delay = None
        self.job, self.state = job, state
        self.started = time.perf_counter()
        self.list.shown.clear()
        run = (lambda: job.run(look_again=True)) if isinstance(job, Packer) else job.run
        self._background(run, self._finished)
        self._show_state()

    def stop(self) -> None:
        if self.busy and self.job:
            self.job.cancel()
            self.main_button.config(text="Stopping", state="disabled")

    def close(self) -> None:
        self.closing = True
        if self.busy:
            self.stop()  # the pump closes the window once the half made zips are gone
        self.ticket += 0 if self.busy else 1

    def _finished(self, answer: Result | JoinResult | Exception) -> None:
        if isinstance(answer, Exception):
            self.state = "problem"
            self._failed(answer)
            return
        self.result = answer
        self.finished_folder = answer.folder
        self.state = "done"
        self._show_state()

    def _failed(self, error: Exception) -> None:
        if isinstance(error, Cancelled):
            if self.plan:
                self.state = "ready"
                self._show_state()
            else:
                self._problem("Stopped", "Nothing was left behind.")
        elif isinstance(error, ZipSplitterError):
            self._problem("That did not work", str(error))
        else:
            self._problem("That did not work", f"Something unexpected happened: {error!r}")

    # What the user sees

    def _output(self) -> str:
        return self.output or (os.path.dirname(self.sources[0]) if self.sources else "")

    def _problem(self, title: str, text: str, blocked: str = "") -> None:
        """`blocked` names an action that has to wait until this is solved."""
        self.state = "problem"
        self._show_state()
        if blocked:
            self.main_button.config(text=blocked, state="disabled")
        self.headline.config(text=title)
        self.detail.config(text=text)

    def _show_state(self) -> None:
        look, px, state = self.look, self.look.px, self.state
        room = px(318 - 40 - 78 - 78)
        first = self.sources[0] if self.sources else ""
        what = os.path.basename(first) or first or "nothing yet"
        if len(self.sources) > 1:
            what = plural(len(self.sources), "item")
        self.folder_label.config(text=look.fit(look.body, what, room))
        output = self._output()
        self.output_label.config(text=look.fit(look.body, os.path.basename(output) or output or "next to it", room))
        usable: Literal["disabled", "normal"] = "disabled" if self.busy else "normal"
        for widget in (self.folder_button, self.output_button, self.order_menu, self.kind_menu, self.exclude_entry):
            widget.configure({"state": usable})
        self.join_button.config(state=usable)
        self.sizes.enable(not self.busy)

        count = len(self.plan.boxes) if self.plan else 0
        label = {
            "empty": "Choose a folder",
            "problem": "Choose a folder",
            "looking": "Looking",
            "ready": f"Make {plural(count, 'zip')}",
            "done": "Open the folder",
        }.get(state, "Stop")
        self.main_button.config(text=label, state="disabled" if state == "looking" else "normal")
        if self.busy:
            self.main_button.paint((FROST, WHITE, INK))
        else:
            self.main_button.paint((TAPE, TAPE_UP, INK))

        if state == "empty":
            self.work.pack_forget()
            self.drop.pack(fill="both", expand=True)
            return
        self.drop.pack_forget()
        self.work.pack(fill="both", expand=True)
        self._draw_progress(0)
        if state == "looking":
            self.headline.config(text="Looking")
            opening = any(archive_ending(s) for s in self.sources)
            what = "Reading what is inside" if opening else "Reading the files and testing how well they compress."
            self.detail.config(text=what + ("" if not opening else ", archives included."))
        elif state == "ready" and self.plan:
            self._show_plan(self.plan)
        elif state == "done":
            self._show_result()
        elif state == "problem":
            self.list.show([], [])
        if self.busy:
            self._show_progress()

    def _show_plan(self, plan: Plan) -> None:
        count = len(plan.boxes)
        files = sum(not job.item.is_dir for job in plan.jobs)
        about = "" if plan.exact else "about "
        text = f"{plural(files, 'file')}, {format_size(plan.raw_bytes)}. "
        text += f"The {'zips' if count > 1 else 'zip'} will take {about}{format_size(plan.zip_bytes)}. "
        if cut := sum(job.estimate > plan.limit for job in plan.jobs):
            text += f"{plural(cut, 'file')} too big for one zip will be cut into parts that go back together."
        self.headline.config(text=f"{about.capitalize()}{plural(count, 'zip')}")
        self.detail.config(text=text)
        self.list.show(plan.boxes, plan.scan.skipped)

    def _show_result(self) -> None:
        result = self.result
        where = os.path.basename(result.folder)
        seconds = "under a second" if result.seconds < 1 else plural(round(result.seconds), "second")
        if isinstance(result, JoinResult):
            text = f"{plural(result.files, 'file')} checked and back in the folder {where}, in {seconds}."
            if result.rebuilt:
                text += f" {plural(len(result.rebuilt), 'cut file')} made whole again."
            self.headline.config(text="All back")
            self.detail.config(text=text)
            self.list.show([], [])
            return
        text = f"In the folder {where}, {format_size(sum(result.sizes))} in {seconds}. "
        text += f"The biggest is {format_size(max(result.sizes))}."
        if result.skipped:
            text += f" {plural(len(result.skipped), 'item')} could not be read, see the list."
        self.headline.config(text=f"{plural(len(result.zips), 'zip')} ready")
        self.detail.config(text=text)
        assert isinstance(self.job, Packer)
        self.list.show(self.job.shelf.boxes, result.skipped)

    def _show_progress(self) -> None:
        job = self.job
        assert job
        share = min(1.0, job.done_bytes / job.total_bytes) if job.total_bytes else 0.0
        self._draw_progress(share)
        unpacking = isinstance(job, Packer) and job.phase == "unpacking"
        self.headline.config(text=f"Opening {share:.0%}" if unpacking else f"{share:.0%}")
        text = f"{format_size(min(job.done_bytes, job.total_bytes))} of {format_size(job.total_bytes)}"
        seconds = time.perf_counter() - self.started
        if share > 0.03 and seconds > 1:
            left = seconds / share - seconds
            wait = plural(max(1, round(left)), "second") if left < 90 else plural(round(left / 60), "minute")
            text += f", about {wait} left"
        self.detail.config(text=text)
        if unpacking:
            text = f"Opening {job.current}: " + text
            self.detail.config(text=text)
        if isinstance(job, Packer):
            boxes = list(job.shelf.boxes)
            waiting = [Box(job.plan.limit) for _ in range(len(job.plan.boxes) - len(boxes))]
            for box in waiting:
                box.used = 0
            self.list.show(boxes + waiting, [], busy=True)
        else:
            self.list.show([], [])

    def _draw_progress(self, share: float) -> None:
        self.progress.delete("all")
        if self.busy:
            width, height = self.progress.winfo_width(), self.look.px(6)
            self.progress.create_rectangle(0, 0, width, height, fill=TRACK, width=0)
            self.progress.create_rectangle(0, 0, width * share, height, fill=TAPE, width=0)


def start(sources: Sequence[str] = ()) -> None:
    # Every drawing call waits for Python's lock. With 16 busy workers the usual 5 ms turns add up.
    sys.setswitchinterval(0.0005)
    if os.name == "nt":
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Anomo.ZipSplitter")
    try:
        from tkinterdnd2 import TkinterDnD  # type: ignore[import-untyped]

        root = TkinterDnD.Tk()
    except (ImportError, RuntimeError):  # works without it, only dropping is gone
        root = tk.Tk()
    App(root, sources)
    root.mainloop()
