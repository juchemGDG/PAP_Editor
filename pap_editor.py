import base64
import contextlib
import io
import json
import math
import os
import queue
import re
import secrets
import sys
import threading
import time
import tkinter as tk
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import escape
from dataclasses import dataclass, field
from tkinter import filedialog, font as tkfont, messagebox, simpledialog, ttk
from typing import Dict, List, Optional, Set, Tuple

try:
    from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageTk
except ImportError:
    Image = None
    ImageDraw = None
    ImageFont = None
    ImageOps = None
    ImageTk = None

APP_TITLE = "PAP Editor"

# --- Modern flat colour palette ---------------------------------------------
CANVAS_BG = "#f8fafc"          # light slate canvas
SIDEBAR_BG = "#0f172a"         # deep slate sidebar
PALETTE_BG = SIDEBAR_BG        # kept for backwards references
PALETTE_FG = "#f8fafc"
PALETTE_CARD = "#1e293b"
PALETTE_CARD_LINE = "#334155"
PALETTE_MUTED = "#94a3b8"
GRID_COLOR = "#e6ebf2"
ACCENT = "#2563eb"             # selection accent
HIGHLIGHT = ACCENT
ARROW_COLOR = "#111111"
NODE_BORDER = "#111111"
TEXT_COLOR = "#111111"
STATUS_BG = "#e2e8f0"

# fill / border colour per block type (matches the PNGs in /Bilder)
NODE_STYLE = {
    "Start":          ("#b3b3b3", NODE_BORDER),
    "Stop":           ("#b3b3b3", NODE_BORDER),
    "Funktion":       ("#c4606e", NODE_BORDER),
    "Anweisung":      ("#c4606e", NODE_BORDER),
    "Verzweigung":   ("#b9e0c4", NODE_BORDER),
    "Verzweigung zu": ("#ffffff", NODE_BORDER),
    "Schleife":       ("#eed79a", NODE_BORDER),
    "Schleife zu":    ("#eed79a", NODE_BORDER),
    "Infofluss":      ("#c7d7ee", NODE_BORDER),
}
DEFAULT_STYLE = ("#ffffff", NODE_BORDER)

# shape/form per block type (keyed by template label)
NODE_SHAPE = {
    "Start":          "terminator",
    "Stop":           "terminator",
    "Funktion":       "subroutine",
    "Anweisung":      "rect",
    "Verzweigung":   "diamond",
    "Verzweigung zu": "connector",
    "Schleife":       "loop_start",
    "Schleife zu":    "loop_end",
    "Infofluss":      "rect",
}

NODE_TYPES = [
    ("Start", "terminator", "Bilder/Start.png"),
    ("Stop", "terminator", "Bilder/Stop.png"),
    ("Funktion", "subroutine", "Bilder/Funktion.png"),
    ("Anweisung", "rect", "Bilder/Anweisung.png"),
    ("Verzweigung", "diamond", "Bilder/Verzweigung_auf.png"),
    ("Verzweigung zu", "connector", "Bilder/Verzweigung_zu.png"),
    ("Schleife", "loop_start", "Bilder/Schleife_auf.png"),
    ("Schleife zu", "loop_end", "Bilder/Schleife_zu.png"),
    ("Infofluss", "rect", ""),
]

# Infofluss: hellblauer Block links neben dem Start, verweist auf ein
# Informationsfluss-Blockdiagramm (IBD), das im IBD-Editor (Browser) bearbeitet
# wird. Nicht Teil des Ablaufs – die Plausibilitaetspruefung ignoriert ihn.
INFO_LABEL = "Infofluss"

# Kuerzere Zuege vom Verbinder ins Leere gelten als Fehlklick (keine Blockauswahl)
NEW_BLOCK_MIN_DRAG = 24
IBD_ORIGIN = "https://ibd.mint-checker.de"
IBD_URL = IBD_ORIGIN + "/?embed=1"


def is_info(node) -> bool:
    return node is not None and node.template_label == INFO_LABEL


# shapes that never carry a caption
UNLABELED_SHAPES = {"connector", "loop_end"}


def _is_resizable(node) -> bool:
    """Runde Konnektoren behalten ihre Form – alle anderen Bloecke sind breitenverstellbar."""
    return node is not None and shape_of(node) != "connector"


def shape_of(node: "Node") -> str:
    return NODE_SHAPE.get(node.template_label, node.kind or "rect")


def rounded_rect_points(x1: float, y1: float, x2: float, y2: float, r: float) -> List[float]:
    r = max(0.0, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
    return [
        x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
        x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
        x1, y2, x1, y2 - r, x1, y1 + r, x1, y1,
    ]

NODE_W = 104
NODE_H = 44
PALETTE_ITEM_H = 74
PORT_RADIUS = 6
SELECTION_MARGIN = 8
GRID_SIZE = 40

FONT_SIZE = 11        # Standard-Schriftgroesse im Block
FONT_MIN = 7
FONT_MAX = 36
MIN_NODE_W = 60       # kleinste manuell einstellbare Blockbreite
GRIP = 6              # halbe Kantenlänge des Breiten-Anfassers
BEND_RADIUS = 5       # Radius der Knickpunkt-Anfasser

# Export: Hauptprogramm und alle Funktionen nebeneinander, je mit Ueberschrift
EXPORT_PAD = 40       # Rand um jeden Ablaufplan
TITLE_H = 44          # Hoehe der Ueberschriftenzeile
TITLE_SIZE = 18       # Schriftgroesse der Ueberschrift (SVG / Bildschirm)
DIVIDER_COLOR = "#cbd5e1"
APPROACH = 24         # Mindestlänge der Einmündung in einen Port
PALETTE_IMAGE_BOUNDS = (96, 38)
CANVAS_IMAGE_BOUNDS = (104, 44)


def center_of_bbox(bbox: Tuple[float, float, float, float]) -> Tuple[float, float]:
    x1, y1, x2, y2 = bbox
    return (x1 + x2) / 2, (y1 + y2) / 2


def rect_points(x: float, y: float, w: float, h: float) -> List[float]:
    return [x - w / 2, y - h / 2, x + w / 2, y + h / 2]


def diamond_points(x: float, y: float, w: float, h: float) -> List[float]:
    return [x, y - h / 2, x + w / 2, y, x, y + h / 2, x - w / 2, y]


def hex_points(x: float, y: float, w: float, h: float) -> List[float]:
    dx = w * 0.18
    return [x - w / 2 + dx, y - h / 2, x + w / 2 - dx, y - h / 2, x + w / 2, y,
            x + w / 2 - dx, y + h / 2, x - w / 2 + dx, y + h / 2, x - w / 2, y]


def _chamfer(w: float, h: float) -> float:
    return min(w * 0.14, h * 0.5, 16)


def loop_start_points(x: float, y: float, w: float, h: float) -> List[float]:
    # rectangle with the two top corners cut off (Schleife auf)
    x1, y1, x2, y2 = x - w / 2, y - h / 2, x + w / 2, y + h / 2
    c = _chamfer(w, h)
    return [x1 + c, y1, x2 - c, y1, x2, y1 + c, x2, y2, x1, y2, x1, y1 + c]


def loop_end_points(x: float, y: float, w: float, h: float) -> List[float]:
    # rectangle with the two bottom corners cut off (Schleife zu)
    x1, y1, x2, y2 = x - w / 2, y - h / 2, x + w / 2, y + h / 2
    c = _chamfer(w, h)
    return [x1, y1, x2, y1, x2, y2 - c, x2 - c, y2, x1 + c, y2, x1, y2 - c]


PORT_NORMAL = {"top": (0, -1), "bottom": (0, 1), "left": (-1, 0), "right": (1, 0)}


def node_font(node: "Node") -> Tuple[str, int, str]:
    """Schrift eines Blocks – einstellbar ueber „A−“/„A+“ (Feld font_size)."""
    return ("Helvetica", node.font_size or FONT_SIZE, "bold")


def line_height(node: "Node") -> int:
    """Zeilenhoehe passend zur Schriftgroesse (11 → 14 wie bisher)."""
    return round((node.font_size or FONT_SIZE) * 14 / 11)


def wrap_lines(measure, text: str, max_w: float) -> List[str]:
    """Text in Zeilen zerlegen: erst harte Umbrueche (\\n, per Strg/Cmd+Enter
    eingegeben), dann zusaetzlich an Wortgrenzen, wenn die Breite nicht reicht.
    Identisch zu wrapLines() in web/static/pap.js."""
    lines: List[str] = []
    for para in str(text or "").split("\n"):
        current = ""
        for word in para.split(" "):
            candidate = f"{current} {word}" if current else word
            if measure(candidate) <= max_w or not current:
                current = candidate
            else:
                lines.append(current)
                current = word
        lines.append(current)
    return lines


def approach_points(start: Tuple[float, float], waypoints: List[Tuple[float, float]],
                    end: Tuple[float, float], target_port: str) -> List[Tuple[float, float]]:
    """Sorgt dafuer, dass der Pfeil immer aus der zum Ziel-Port passenden
    Richtung einmuendet: oben von oben nach unten, unten von unten nach oben,
    rechts von rechts nach links. Liegt der letzte Knickpunkt auf der falschen
    Seite, wird ein zusaetzlicher (nicht gespeicherter) Umlenkpunkt ergaenzt.
    Identisch zu approachPoints() in web/static/pap.js."""
    points = [(float(px), float(py)) for px, py in waypoints]
    last = points[-1] if points else start
    ex, ey = end
    if target_port == "top" and last[1] <= ey - 1:
        return points
    if target_port == "bottom" and last[1] >= ey + 1:
        return points
    if target_port == "right" and last[0] >= ex + 1:
        return points
    if target_port == "left" and last[0] <= ex - 1:
        return points

    if target_port in ("top", "bottom"):
        direction = -1 if target_port == "top" else 1
        cx = last[0]
        if abs(cx - ex) < 1:                 # sonst liefe der Pfeil auf sich selbst zurueck
            cx = ex + APPROACH * 2
        points.append((cx, ey + direction * APPROACH))
    else:
        direction = 1 if target_port == "right" else -1
        cy = last[1]
        if abs(cy - ey) < 1:
            cy = ey + APPROACH * 2
        points.append((ex + direction * APPROACH, cy))
    return points


def orthogonal_points(start: Tuple[float, float], source_port: str,
                      waypoints: List[Tuple[float, float]],
                      end: Tuple[float, float], target_port: str) -> List[Tuple[float, float]]:
    """Route a connector using only horizontal/vertical segments (90° bends).

    The line leaves the source along its port axis and enters the target along
    its port axis with as few corners as possible: a straight line when the
    ports line up, a single right-angle corner for a side branch, or one Z when
    both ports share the same axis. User waypoints become pass-through corners.
    """
    s_axis = "v" if source_port in ("top", "bottom") else "h"
    t_axis = "v" if target_port in ("top", "bottom") else "h"
    pts: List[Tuple[float, float]] = [start]

    def connect(a: Tuple[float, float], b: Tuple[float, float], lead: str,
                arrive: Optional[str] = None) -> List[Tuple[float, float]]:
        ax, ay = a
        bx, by = b
        if abs(ax - bx) < 1 or abs(ay - by) < 1:
            return [(bx, by)]
        axis = arrive if arrive is not None else lead
        if axis == "v":  # final sub-move vertical → go horizontal first
            return [(bx, ay), (bx, by)]
        return [(ax, by), (bx, by)]  # final sub-move horizontal → go vertical first

    if not waypoints:
        ax, ay = start
        bx, by = end
        if abs(ax - bx) < 1 or abs(ay - by) < 1:
            pts.append(end)
        elif s_axis == t_axis:  # same axis → one Z with a mid line
            if s_axis == "v":
                mid = (ay + by) / 2
                pts += [(ax, mid), (bx, mid), end]
            else:
                mid = (ax + bx) / 2
                # rechts raus und rechts wieder rein (leerer Zweig): aussen herum,
                # sonst liefe die senkrechte Linie mitten durch die Raute
                if source_port == target_port == "right":
                    mid = max(ax, bx) + APPROACH
                elif source_port == target_port == "left":
                    mid = min(ax, bx) - APPROACH
                pts += [(mid, ay), (mid, by), end]
        elif s_axis == "v":  # leave top/bottom, enter a side port
            pts += [(ax, by), end]
        else:                # leave a side port, enter top/bottom
            pts += [(bx, ay), end]
    else:
        anchors = list(waypoints) + [end]
        lead = s_axis
        for i, b in enumerate(anchors):
            arrive = ("v" if t_axis == "v" else "h") if i == len(anchors) - 1 else None
            pts += connect(pts[-1], b, lead, arrive)
            px, py = pts[-2]
            qx, qy = pts[-1]
            lead = "v" if abs(px - qx) < 1 else "h"

    out: List[Tuple[float, float]] = [pts[0]]
    for p in pts[1:]:
        if abs(p[0] - out[-1][0]) > 0.5 or abs(p[1] - out[-1][1]) > 0.5:
            out.append(p)
    return out


def paint_node(canvas: tk.Canvas, node: "Node", outline: str, width: int, hole_bg: str) -> None:
    """Draw a node's shape (colour + form from the /Bilder look) onto any canvas."""
    fill, _ = NODE_STYLE.get(node.template_label, DEFAULT_STYLE)
    x, y, w, h = node.x, node.y, node.width, node.height
    x1, y1, x2, y2 = x - w / 2, y - h / 2, x + w / 2, y + h / 2
    shape = shape_of(node)
    if shape == "terminator":
        canvas.create_polygon(rounded_rect_points(x1, y1, x2, y2, h / 2), fill=fill, outline=outline, width=width, smooth=True)
    elif shape == "diamond":
        canvas.create_polygon(diamond_points(x, y, w, h), fill=fill, outline=outline, width=width)
    elif shape == "connector":
        d = min(w, h)
        canvas.create_oval(x - d / 2, y - d / 2, x + d / 2, y + d / 2, fill=hole_bg, outline=outline, width=max(2, width))
    elif shape == "loop_start":
        canvas.create_polygon(loop_start_points(x, y, w, h), fill=fill, outline=outline, width=width)
    elif shape == "loop_end":
        canvas.create_polygon(loop_end_points(x, y, w, h), fill=fill, outline=outline, width=width)
    elif shape == "subroutine":
        canvas.create_rectangle(x1, y1, x2, y2, fill=fill, outline=outline, width=width)
        canvas.create_line(x1 + 10, y1, x1 + 10, y2, fill=outline, width=width)
        canvas.create_line(x2 - 10, y1, x2 - 10, y2, fill=outline, width=width)
    else:
        canvas.create_rectangle(x1, y1, x2, y2, fill=fill, outline=outline, width=width)
    if shape not in UNLABELED_SHAPES:
        # Tk bricht selbst an \n und – dank width – zusaetzlich an Wortgrenzen um
        canvas.create_text(x, y, text=node.label, fill=TEXT_COLOR, font=node_font(node), width=w - 18)


@dataclass
class Node:
    id: int
    kind: str
    label: str
    x: float
    y: float
    width: float = NODE_W
    height: float = NODE_H
    image_rel: str = ""
    template_label: str = ""
    subdiagram: str = ""
    text_anchor: str = "center"
    manual_width: bool = False      # True: Breite wurde von Hand gesetzt und waechst nicht mehr mit
    font_size: int = FONT_SIZE      # Schriftgroesse des Blocktexts
    ibd: Optional[dict] = None      # Infofluss: IBD-Datei (Format des IBD-Editors)
    ibd_svg: str = ""               # Infofluss: Bild des IBD als SVG
    ibd_png: str = ""               # Infofluss: Bild des IBD als PNG (data:-URL)

    def bbox(self) -> Tuple[float, float, float, float]:
        return (self.x - self.width / 2, self.y - self.height / 2, self.x + self.width / 2, self.y + self.height / 2)

    def ports(self) -> Dict[str, Tuple[float, float]]:
        x1, y1, x2, y2 = self.bbox()
        return {
            "top": ((x1 + x2) / 2, y1),
            "bottom": ((x1 + x2) / 2, y2),
            "left": (x1, (y1 + y2) / 2),
            "right": (x2, (y1 + y2) / 2),
        }

    def shape_points(self) -> List[float]:
        if self.kind == "rect":
            return rect_points(self.x, self.y, self.width, self.height)
        if self.kind == "diamond":
            return diamond_points(self.x, self.y, self.width, self.height)
        if self.kind == "hex":
            return hex_points(self.x, self.y, self.width, self.height)
        return rect_points(self.x, self.y, self.width, self.height)

    def kind_text(self) -> str:
        return self.label or self.kind.capitalize()


@dataclass
class Arrow:
    id: int
    source_id: int
    source_port: str
    target_id: int
    target_port: str
    waypoints: List[Tuple[float, float]] = field(default_factory=list)
    label: str = ""


# ════════════════════════════════════════════════════════════════════════
# Plausibilitätsprüfung (Regelwerk für PAP / DIN 66001)
# ════════════════════════════════════════════════════════════════════════
#
# Jede Regel hat eine ID ("R01" …), einen Schweregrad ("error"/"warning") und
# erzeugt kurze, an die Schülerin/den Schüler gerichtete Meldungen auf
# Deutsch. Die Regeln orientieren sich am allgemeinen PAP-Regelkatalog,
# wurden aber an das Datenmodell dieses Editors angepasst. Folgende Regeln
# des allgemeinen Katalogs entfallen bewusst, weil es im Editor kein
# entsprechendes Konzept gibt:
#   R07  Block-IDs sind über das dict[id]-Modell technisch immer eindeutig.
#   R13  Es gibt keinen eigenständigen Seitenverweis-Konnektor; "Verzweigung
#        zu" übernimmt ausschließlich die Rolle des Verzweigungsendes.
#   (R16 ist umgesetzt: ein von Hand gezeichneter Rücksprung von einem
#    Schleife-zu-Block an einen weiter oben liegenden Schleifenanfang ist
#    erlaubt und wird nur als Hinweis gemeldet – siehe check_geometry_ports.)
#   R21  SESE wird nicht als eigene Prüfung umgesetzt, sondern ergibt sich
#        als Nebenprodukt der Verschachtelungsprüfung (R20/R22/R23): eine
#        Verletzung führt dort zu einer Meldung über nicht passende
#        Verschachtelung.
#   R32  Es gibt keinen eigenen Eingabe/Ausgabe-Blocktyp.
#   R33  Ein-Anweisung-pro-Block (Atomicity) wird bewusst nicht geprüft.
#   R34  Datenfluss-Analyse ("Variable vor Gebrauch zugewiesen") wird bewusst
#        nicht geprüft – zu viele Fehlalarme bei kurzen Schul-Beispielen.
#   R35  Ausgabe-auf-jedem-Pfad wird bewusst nicht geprüft.
#
# Zum Hinzufügen einer neuen Regel: eine Funktion `check_rXX_...(...)`
# schreiben, die eine `List[Finding]` zurückgibt, und den Aufruf in
# `evaluate_chart` ergänzen. Siehe README für Details.

ROLE_BY_TEMPLATE = {
    "Start": "start",
    "Stop": "stop",
    "Anweisung": "process",
    "Funktion": "subprocess",
    "Verzweigung": "decision",
    "Verzweigung zu": "branchEnd",
    "Schleife": "loopStart",
    "Schleife zu": "loopEnd",
}

ROLE_NAMES_DE = {
    "process": "Anweisungs",
    "loopStart": "Schleifen",
    "loopEnd": "Schleife-zu",
    "subprocess": "Funktions",
}

COMPARISON_OPS = ("==", "!=", "<=", ">=", "<", ">")
BOOL_WORDS = ("und", "oder", "nicht", "and", "or", "not", "&&", "||")
YES_WORDS = {"ja", "yes", "j", "y", "true", "wahr"}
NO_WORDS = {"nein", "no", "n", "false", "falsch"}
IDENT_RE = re.compile(r"[A-Za-z_]\w*")
ASSIGN_RE = re.compile(r":=|<-|(?<![=!<>])=(?!=)")
_STRING_LITERAL_RE = re.compile(r"'[^']*'|\"[^\"]*\"")
_STOPWORDS = {
    "und", "oder", "nicht", "and", "or", "not", "true", "false", "wahr", "falsch",
    "then", "dann", "if", "wenn", "sonst", "else", "ausgabe", "eingabe", "print",
    "input", "cout", "system", "out", "write", "gib", "aus", "schreibe", "lies",
    "einlesen",
}


def role_of(node: "Node") -> str:
    return ROLE_BY_TEMPLATE.get(node.template_label, "process")


_UNLABELED_ROLE_NAMES = {"branchEnd": "Verzweigung zu", "loopEnd": "Schleife zu"}


def _display_label(node: "Node") -> str:
    """Label for messages; falls back to a role name for intentionally unlabelled shapes."""
    if node.label and node.label.strip():
        # Zeilenumbrueche im Blocktext fuer Meldungen zu einer Zeile zusammenziehen
        return re.sub(r"\s*\n\s*", " ", node.label)
    return _UNLABELED_ROLE_NAMES.get(role_of(node), node.label or "?")


def split_assignment(text: str) -> Optional[Tuple[str, str]]:
    """Split a block label at its assignment operator (=, :=, <-), ignoring ==, !=, <=, >=."""
    match = ASSIGN_RE.search(text or "")
    if not match:
        return None
    return text[: match.start()], text[match.end() :]


def extract_identifiers(text: str) -> Set[str]:
    """Identifiers referenced in a label; text inside quotes is a literal, not a variable."""
    cleaned = _STRING_LITERAL_RE.sub(" ", text or "")
    return {ident for ident in IDENT_RE.findall(cleaned) if ident.lower() not in _STOPWORDS}


@dataclass
class Finding:
    rule: str
    severity: str  # "error" | "warning"
    message: str
    node_ids: List[int] = field(default_factory=list)
    arrow_ids: List[int] = field(default_factory=list)


def _build_edge_maps(nodes: Dict[int, "Node"], arrows: Dict[int, "Arrow"]) -> Tuple[Dict[int, List["Arrow"]], Dict[int, List["Arrow"]]]:
    outgoing: Dict[int, List[Arrow]] = {}
    incoming: Dict[int, List[Arrow]] = {}
    for arrow in arrows.values():
        if arrow.source_id in nodes and arrow.target_id in nodes:
            outgoing.setdefault(arrow.source_id, []).append(arrow)
            incoming.setdefault(arrow.target_id, []).append(arrow)
    return outgoing, incoming


# ---- A. Globale Struktur --------------------------------------------------

def check_r01_start(nodes: Dict[int, "Node"]) -> List[Finding]:
    starts = [n for n in nodes.values() if role_of(n) == "start"]
    if not starts:
        return [Finding("R01", "error", "Es gibt keinen Start-Block – jeder Ablauf braucht genau einen.", [], [])]
    if len(starts) > 1:
        return [Finding("R01", "error", f"Es gibt {len(starts)} Start-Blöcke – es darf nur genau einen geben.", [n.id for n in starts], [])]
    return []


def check_r02_stop_exists(nodes: Dict[int, "Node"]) -> List[Finding]:
    if not any(role_of(n) == "stop" for n in nodes.values()):
        return [Finding("R02", "error", "Es gibt keinen Stop-Block – jeder Ablauf muss enden.", [], [])]
    return []


def check_r03_multiple_stops(nodes: Dict[int, "Node"]) -> List[Finding]:
    stops = [n for n in nodes.values() if role_of(n) == "stop"]
    if len(stops) > 1:
        return [Finding(
            "R03", "warning",
            f"Es gibt {len(stops)} Stop-Blöcke – meist ist genau ein Stop-Block übersichtlicher.",
            [n.id for n in stops], [],
        )]
    return []


def check_r04_reachable_from_start(nodes: Dict[int, "Node"], outgoing: Dict[int, List["Arrow"]]) -> List[Finding]:
    starts = [n for n in nodes.values() if role_of(n) == "start"]
    if len(starts) != 1:
        return []
    reachable: Set[int] = set()
    stack = [starts[0].id]
    while stack:
        current = stack.pop()
        if current in reachable:
            continue
        reachable.add(current)
        for arrow in outgoing.get(current, []):
            stack.append(arrow.target_id)
    return [
        Finding("R04", "error", f"Der Block »{_display_label(n)}« ist vom Start aus nicht erreichbar.", [n.id], [])
        for n in nodes.values() if n.id not in reachable
    ]


def check_r05_reach_stop(nodes: Dict[int, "Node"], incoming: Dict[int, List["Arrow"]]) -> List[Finding]:
    stops = [n for n in nodes.values() if role_of(n) == "stop"]
    if not stops:
        return []
    can_reach_stop: Set[int] = set()
    stack = [s.id for s in stops]
    while stack:
        current = stack.pop()
        if current in can_reach_stop:
            continue
        can_reach_stop.add(current)
        for arrow in incoming.get(current, []):
            stack.append(arrow.source_id)
    return [
        Finding("R05", "error", f"Vom Block »{_display_label(n)}« aus wird kein Stop-Block mehr erreicht (Sackgasse).", [n.id], [])
        for n in nodes.values() if n.id not in can_reach_stop
    ]


def check_r06_connected(nodes: Dict[int, "Node"], arrows: Dict[int, "Arrow"]) -> List[Finding]:
    if not nodes:
        return []
    adjacency: Dict[int, Set[int]] = {}
    for arrow in arrows.values():
        if arrow.source_id in nodes and arrow.target_id in nodes:
            adjacency.setdefault(arrow.source_id, set()).add(arrow.target_id)
            adjacency.setdefault(arrow.target_id, set()).add(arrow.source_id)
    seen: Set[int] = set()
    stack = [next(iter(nodes))]
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        stack.extend(adjacency.get(current, ()))
    missing = [n for n in nodes.values() if n.id not in seen]
    return [
        Finding("R06", "error", f"Der Block »{_display_label(n)}« gehört zu einem vom restlichen Ablaufplan getrennten Teil.", [n.id], [])
        for n in missing
    ]


# ---- B. Verbindungen und Knotengrade --------------------------------------

def check_r08_dangling_edges(nodes: Dict[int, "Node"], arrows: Dict[int, "Arrow"]) -> List[Finding]:
    findings = []
    for arrow in arrows.values():
        if arrow.source_id not in nodes or arrow.target_id not in nodes:
            findings.append(Finding(
                "R08", "error",
                "Ein Pfeil verweist auf einen nicht (mehr) vorhandenen Block – die Datei scheint beschädigt zu sein.",
                [], [arrow.id],
            ))
    return findings


def check_node_degrees(nodes: Dict[int, "Node"], incoming: Dict[int, List["Arrow"]], outgoing: Dict[int, List["Arrow"]]) -> List[Finding]:
    """R10: Ein- und Ausgangsgrad muss zum Blocktyp passen."""
    findings = []
    for node in nodes.values():
        role = role_of(node)
        label = _display_label(node) or role
        in_count = len(incoming.get(node.id, []))
        out_count = len(outgoing.get(node.id, []))
        if role == "start":
            if in_count > 0:
                findings.append(Finding("R10", "error", f"Der Start-Block »{label}« darf keinen eingehenden Pfeil haben.", [node.id], []))
            if out_count == 0:
                findings.append(Finding("R10", "error", f"Der Start-Block »{label}« hat keinen ausgehenden Pfeil.", [node.id], []))
            elif out_count > 1:
                findings.append(Finding("R10", "error", f"Der Start-Block »{label}« hat {out_count} ausgehende Pfeile – erlaubt ist genau einer.", [node.id], []))
        elif role == "stop":
            if in_count == 0:
                findings.append(Finding("R10", "error", f"Der Stop-Block »{label}« hat keinen eingehenden Pfeil.", [node.id], []))
            if out_count > 0:
                findings.append(Finding("R10", "error", f"Der Stop-Block »{label}« darf keinen ausgehenden Pfeil haben.", [node.id], []))
        elif role == "decision":
            if in_count == 0:
                findings.append(Finding("R10", "error", f"Die Verzweigung »{label}« hat keinen eingehenden Pfeil.", [node.id], []))
            if out_count != 2:
                findings.append(Finding(
                    "R10", "error",
                    f"Die Verzweigung »{label}« hat {out_count} ausgehende Pfeile. Eine Verzweigung braucht genau zwei: Ja und Nein.",
                    [node.id], [],
                ))
        elif role == "branchEnd":
            if in_count != 2:
                findings.append(Finding(
                    "R10", "error",
                    f"Der Verzweigung-zu-Block »{label}« hat {in_count} eingehende Pfeile statt der geforderten zwei (je einer pro Zweig).",
                    [node.id], [],
                ))
            if out_count != 1:
                findings.append(Finding("R10", "error", f"Der Verzweigung-zu-Block »{label}« hat {out_count} ausgehende Pfeile statt genau einem.", [node.id], []))
        else:
            kind = ROLE_NAMES_DE.get(role, role)
            if in_count == 0:
                findings.append(Finding("R10", "error", f"Der {kind}-Block »{label}« ist nicht erreichbar (kein eingehender Pfeil).", [node.id], []))
            if out_count == 0:
                findings.append(Finding("R10", "error", f"Der {kind}-Block »{label}« hat keinen ausgehenden Pfeil.", [node.id], []))
            elif out_count > 1:
                findings.append(Finding("R10", "error", f"Der {kind}-Block »{label}« hat {out_count} ausgehende Pfeile, ist aber kein Verzweigungsblock.", [node.id], []))
    return findings


def check_r11_self_loop(nodes: Dict[int, "Node"], arrows: Dict[int, "Arrow"]) -> List[Finding]:
    findings = []
    for arrow in arrows.values():
        if arrow.source_id == arrow.target_id and arrow.source_id in nodes:
            node = nodes[arrow.source_id]
            findings.append(Finding("R11", "error", f"Der Block »{_display_label(node)}« ist über einen Pfeil mit sich selbst verbunden.", [node.id], [arrow.id]))
    return findings


def check_r12_duplicate_edges(nodes: Dict[int, "Node"], arrows: Dict[int, "Arrow"]) -> List[Finding]:
    findings = []
    seen: Dict[Tuple[int, str, int, str], int] = {}
    for arrow in arrows.values():
        key = (arrow.source_id, arrow.source_port, arrow.target_id, arrow.target_port)
        if key in seen:
            source = nodes.get(arrow.source_id)
            target = nodes.get(arrow.target_id)
            findings.append(Finding(
                "R12", "warning",
                f"Zwischen »{_display_label(source) if source else '?'}« und »{_display_label(target) if target else '?'}« gibt es doppelte Pfeile.",
                [i for i in (arrow.source_id, arrow.target_id) if i in nodes], [seen[key], arrow.id],
            ))
        else:
            seen[key] = arrow.id
    return findings


# ---- C. Geometrie und Zeichenkonventionen ---------------------------------

def check_geometry_ports(nodes: Dict[int, "Node"], arrows: Dict[int, "Arrow"]) -> List[Finding]:
    """R14, R15, R17: Pfeile verlassen unten (Verzweigung zusätzlich rechts) und enden oben (bzw. rechts)."""
    findings = []
    for arrow in arrows.values():
        source = nodes.get(arrow.source_id)
        target = nodes.get(arrow.target_id)
        if not source or not target:
            continue
        is_branch_edge = role_of(source) == "decision" and arrow.source_port == "right"
        if arrow.source_port == "top" or arrow.target_port == "bottom":
            findings.append(Finding(
                "R14", "error",
                f"Der Pfeil von »{_display_label(source)}« nach »{_display_label(target)}« beginnt oder endet an der falschen Seite – "
                f"Pfeile müssen unten beginnen und oben am nächsten Block enden.",
                [source.id, target.id], [arrow.id],
            ))
            continue
        if arrow.source_port == "right" and not is_branch_edge:
            findings.append(Finding(
                "R14", "error",
                f"Der Pfeil von »{_display_label(source)}« verlässt den Block seitlich, obwohl es kein Verzweigungsblock ist – Pfeile müssen unten beginnen.",
                [source.id], [arrow.id],
            ))
        if is_branch_edge and arrow.target_port not in ("right", "top"):
            findings.append(Finding(
                "R15", "error",
                f"Der seitliche Zweig der Verzweigung »{_display_label(source)}« muss rechts oder oben in den nächsten Block münden.",
                [source.id, target.id], [arrow.id],
            ))
        if arrow.source_port != "right" and target.y < source.y:
            # Rücksprung von einem Schleifenende an einen weiter oben liegenden
            # Schleifenanfang ist zulässig – er wird nur als Hinweis gemeldet (R16).
            if role_of(source) == "loopEnd" and role_of(target) == "loopStart" and arrow.target_port == "top":
                findings.append(Finding(
                    "R16", "warning",
                    f"Der Pfeil von »{_display_label(source)}« nach »{_display_label(target)}« ist ein Rücksprung nach oben. "
                    f"Das ist erlaubt – prüfe, ob die Wiederholung so gewollt ist und der Pfeil von oben in die Schleife mündet.",
                    [source.id, target.id], [arrow.id],
                ))
            else:
                findings.append(Finding(
                    "R17", "warning",
                    f"Der Pfeil von »{_display_label(source)}« nach »{_display_label(target)}« führt nach oben statt nach unten.",
                    [source.id, target.id], [arrow.id],
                ))
    for node in nodes.values():
        if role_of(node) != "decision":
            continue
        ports_used = [a.source_port for a in arrows.values() if a.source_id == node.id]
        if len(ports_used) == 2 and ports_used[0] == ports_used[1]:
            findings.append(Finding(
                "R15", "error",
                f"Beide Zweige der Verzweigung »{_display_label(node)}« verlassen den Block an derselben Seite – Ja und Nein sollten unten und rechts herausgeführt werden.",
                [node.id], [],
            ))
    return findings


def check_r19_overlaps(nodes: Dict[int, "Node"]) -> List[Finding]:
    findings = []
    items = list(nodes.values())
    if len(items) > 500:
        return findings
    for i in range(len(items)):
        ax1, ay1, ax2, ay2 = items[i].bbox()
        for j in range(i + 1, len(items)):
            bx1, by1, bx2, by2 = items[j].bbox()
            if ax1 < bx2 and ax2 > bx1 and ay1 < by2 and ay2 > by1:
                findings.append(Finding(
                    "R19", "warning",
                    f"Die Blöcke »{_display_label(items[i])}« und »{_display_label(items[j])}« überlappen sich.",
                    [items[i].id, items[j].id], [],
                ))
    return findings


def _segments_intersect(p1: Tuple[float, float], p2: Tuple[float, float], p3: Tuple[float, float], p4: Tuple[float, float]) -> bool:
    def ccw(a: Tuple[float, float], b: Tuple[float, float], c: Tuple[float, float]) -> bool:
        return (c[1] - a[1]) * (b[0] - a[0]) > (b[1] - a[1]) * (c[0] - a[0])
    return ccw(p1, p3, p4) != ccw(p2, p3, p4) and ccw(p1, p2, p3) != ccw(p1, p2, p4)


def _arrow_polyline(nodes: Dict[int, "Node"], arrow: "Arrow") -> Optional[List[Tuple[float, float]]]:
    source = nodes.get(arrow.source_id)
    target = nodes.get(arrow.target_id)
    if not source or not target:
        return None
    return [source.ports()[arrow.source_port]] + list(arrow.waypoints) + [target.ports()[arrow.target_port]]


def check_r18_crossings(nodes: Dict[int, "Node"], arrows: Dict[int, "Arrow"]) -> List[Finding]:
    """R18: sich kreuzende Pfeile (O(n²), daher bei sehr großen Plänen übersprungen)."""
    if len(nodes) > 500:
        return []
    findings = []
    polylines = {aid: _arrow_polyline(nodes, a) for aid, a in arrows.items()}
    ids = list(arrows.keys())
    for i in range(len(ids)):
        a1 = arrows[ids[i]]
        p1 = polylines[ids[i]]
        if not p1:
            continue
        for j in range(i + 1, len(ids)):
            a2 = arrows[ids[j]]
            if {a1.source_id, a1.target_id} & {a2.source_id, a2.target_id}:
                continue  # gemeinsamer Block ist kein "Kreuzen"
            p2 = polylines[ids[j]]
            if not p2:
                continue
            crossed = False
            for k in range(len(p1) - 1):
                for l in range(len(p2) - 1):
                    if _segments_intersect(p1[k], p1[k + 1], p2[l], p2[l + 1]):
                        crossed = True
                        break
                if crossed:
                    break
            if crossed:
                findings.append(Finding("R18", "warning", "Zwei Pfeile kreuzen sich – das lässt sich meist durch Umsortieren der Blöcke vermeiden.", [], [a1.id, a2.id]))
    return findings


# ---- D. Kontrollstrukturen -------------------------------------------------

def check_r25_empty_bodies(nodes: Dict[int, "Node"], outgoing: Dict[int, List["Arrow"]]) -> List[Finding]:
    findings = []
    for node in nodes.values():
        role = role_of(node)
        if role == "decision":
            for arrow in outgoing.get(node.id, []):
                target = nodes.get(arrow.target_id)
                if target and role_of(target) == "branchEnd":
                    findings.append(Finding(
                        "R25", "warning",
                        f"Ein Zweig der Verzweigung »{_display_label(node)}« ist leer (der Pfeil geht direkt zum Verzweigung-zu-Block).",
                        [node.id, target.id], [arrow.id],
                    ))
        elif role == "loopStart":
            for arrow in outgoing.get(node.id, []):
                target = nodes.get(arrow.target_id)
                if target and role_of(target) == "loopEnd":
                    findings.append(Finding(
                        "R25", "warning",
                        f"Der Rumpf der Schleife »{_display_label(node)}« ist leer (der Pfeil geht direkt zum Schleife-zu-Block).",
                        [node.id, target.id], [arrow.id],
                    ))
    return findings


def analyze_control_structure_nesting(
    nodes: Dict[int, "Node"], outgoing: Dict[int, List["Arrow"]],
) -> Tuple[List[Finding], Dict[int, Set[int]]]:
    """R20, R22, R23: Verzweigung/Schleife müssen passend und geschachtelt geschlossen werden.

    Realisiert als einziger, gedächtnisbasierter Pfad-Durchlauf mit einem Stack aus
    ("DEC", id)/("LOOP", id)-Markierungen: Öffnende Blöcke legen eine Markierung ab,
    schließende Blöcke müssen die oberste Markierung des passenden Typs entfernen.
    Ein nicht passender Zustand (z. B. "Schleife zu" während eine Verzweigung offen
    ist) verletzt die Verschachtelung (R22); ein am Pfadende nicht abgebauter Stack
    verletzt R20; wenn die beiden Zweige einer Verzweigung an unterschiedlichen
    Verzweigung-zu-Blöcken schließen, verletzt das R23.
    """
    findings: List[Finding] = []
    starts = [n for n in nodes.values() if role_of(n) == "start"]
    if not starts:
        return findings, {}

    decision_merges: Dict[int, Set[int]] = {}
    loop_body_nodes: Dict[int, Set[int]] = {}
    reported: Set[Tuple[str, int]] = set()
    seen_states: Set[Tuple[int, Tuple[Tuple[str, int], ...]]] = set()
    MAX_STATES = 50000

    def walk(node_id: int, stack: Tuple[Tuple[str, int], ...]) -> None:
        if len(seen_states) > MAX_STATES:
            return
        key = (node_id, stack)
        if key in seen_states:
            return
        seen_states.add(key)
        node = nodes.get(node_id)
        if node is None:
            return
        for kind, marker_id in stack:
            if kind == "LOOP":
                loop_body_nodes.setdefault(marker_id, set()).add(node_id)

        role = role_of(node)
        new_stack = stack
        if role == "decision":
            new_stack = stack + (("DEC", node_id),)
        elif role == "loopStart":
            new_stack = stack + (("LOOP", node_id),)
        elif role == "branchEnd":
            if stack and stack[-1][0] == "DEC":
                dec_id = stack[-1][1]
                decision_merges.setdefault(dec_id, set()).add(node_id)
                new_stack = stack[:-1]
            elif ("branchEnd", node_id) not in reported:
                reported.add(("branchEnd", node_id))
                findings.append(Finding(
                    "R22", "error",
                    f"Der Verzweigung-zu-Block »{_display_label(node) or node.id}« schließt keine offene Verzweigung an dieser Stelle – "
                    f"Verzweigung und Schleife müssen sauber ineinander verschachtelt sein.",
                    [node_id], [],
                ))
        elif role == "loopEnd":
            if stack and stack[-1][0] == "LOOP":
                new_stack = stack[:-1]
            elif ("loopEnd", node_id) not in reported:
                reported.add(("loopEnd", node_id))
                findings.append(Finding(
                    "R22", "error",
                    f"Der Schleife-zu-Block »{_display_label(node) or node.id}« schließt keine offene Schleife an dieser Stelle – "
                    f"Verzweigung und Schleife müssen sauber ineinander verschachtelt sein.",
                    [node_id], [],
                ))

        outs = outgoing.get(node_id, [])
        if not outs and role == "stop" and new_stack:
            for kind, marker_id in new_stack:
                if (kind, marker_id) in reported:
                    continue
                reported.add((kind, marker_id))
                marker_node = nodes.get(marker_id)
                marker_label = marker_node.label if marker_node else "?"
                if kind == "DEC":
                    findings.append(Finding("R20", "error", f"Die Verzweigung »{marker_label}« wird auf diesem Pfad nie durch einen Verzweigung-zu-Block geschlossen.", [marker_id], []))
                else:
                    findings.append(Finding("R20", "error", f"Die Schleife »{marker_label}« wird auf diesem Pfad nie durch einen Schleife-zu-Block geschlossen.", [marker_id], []))
        for arrow in outs:
            walk(arrow.target_id, new_stack)

    walk(starts[0].id, tuple())

    for dec_id, merges in decision_merges.items():
        if len(merges) > 1:
            dec = nodes.get(dec_id)
            findings.append(Finding(
                "R23", "error",
                f"Die beiden Zweige der Verzweigung »{dec.label if dec else dec_id}« münden an unterschiedlichen "
                f"Verzweigung-zu-Blöcken – beide Zweige müssen im selben Block zusammengeführt werden.",
                [dec_id, *merges], [],
            ))

    return findings, loop_body_nodes


def check_r26_loop_condition(nodes: Dict[int, "Node"], loop_body_nodes: Dict[int, Set[int]]) -> List[Finding]:
    findings = []
    for node in nodes.values():
        if role_of(node) != "loopStart":
            continue
        body = loop_body_nodes.get(node.id, set()) - {node.id}
        condition_vars = extract_identifiers(_display_label(node))
        if not condition_vars:
            continue
        modified: Set[str] = set()
        for body_id in body:
            body_node = nodes.get(body_id)
            if body_node and role_of(body_node) == "process":
                assignment = split_assignment(body_node.label)
                if assignment:
                    modified |= extract_identifiers(assignment[0])
        if not (condition_vars & modified):
            findings.append(Finding(
                "R26", "warning",
                f"Die Bedingung der Schleife »{_display_label(node)}« verwendet nur Variablen, die im Schleifenrumpf nie verändert werden – möglicherweise eine Endlosschleife.",
                [node.id], [],
            ))
    return findings


# ---- E. Kantenbeschriftungen ----------------------------------------------

def check_r27_r28_branch_labels(nodes: Dict[int, "Node"], arrows: Dict[int, "Arrow"], outgoing: Dict[int, List["Arrow"]]) -> List[Finding]:
    findings = []
    for node in nodes.values():
        if role_of(node) != "decision":
            continue
        outs = outgoing.get(node.id, [])
        if len(outs) != 2:
            continue  # bereits durch R10 gemeldet
        labelled = [(a, (a.label or "").strip().lower()) for a in outs]
        kinds = ["yes" if lbl in YES_WORDS else "no" if lbl in NO_WORDS else None for _, lbl in labelled]
        if None in kinds:
            findings.append(Finding(
                "R27", "error",
                f"Beide Pfeile der Verzweigung »{_display_label(node)}« müssen mit »Ja« bzw. »Nein« beschriftet sein.",
                [node.id], [a.id for a, _ in labelled],
            ))
        elif kinds[0] == kinds[1]:
            findings.append(Finding(
                "R27", "error",
                f"Die beiden Pfeile der Verzweigung »{_display_label(node)}« sind beide mit »{labelled[0][1]}« beschriftet – sie müssen sich unterscheiden (Ja/Nein).",
                [node.id], [a.id for a, _ in labelled],
            ))
    for arrow in arrows.values():
        source = nodes.get(arrow.source_id)
        if source and role_of(source) == "decision":
            continue
        label = (arrow.label or "").strip().lower()
        if label in YES_WORDS or label in NO_WORDS:
            findings.append(Finding(
                "R28", "error",
                f"Der Pfeil von »{_display_label(source) if source else '?'}« trägt die Beschriftung »{arrow.label}«, stammt aber nicht von einer Verzweigung.",
                [source.id] if source else [], [arrow.id],
            ))
    return findings


# ---- F. Blockinhalte und Semantik -----------------------------------------

def check_r29_labels(nodes: Dict[int, "Node"]) -> List[Finding]:
    findings = []
    for node in nodes.values():
        role = role_of(node)
        if shape_of(node) in UNLABELED_SHAPES:
            continue  # Verzweigung-zu / Schleife-zu tragen bewusst keinen Text
        label = (_display_label(node) or "").strip()
        if not label:
            findings.append(Finding("R29", "error", "Ein Block ohne Beschriftung wurde gefunden.", [node.id], []))
            continue
        if role == "start" and label.lower() != "start":
            findings.append(Finding("R29", "error", "Der Start-Block muss den Text »Start« tragen.", [node.id], []))
        if role == "stop" and label.lower() != "stop":
            findings.append(Finding("R29", "error", "Der Stop-Block muss den Text »Stop« tragen.", [node.id], []))
    return findings


def check_r30_decision_content(nodes: Dict[int, "Node"]) -> List[Finding]:
    findings = []
    for node in nodes.values():
        if role_of(node) != "decision":
            continue
        label = _display_label(node) or ""
        assignment = split_assignment(label)
        has_comparison = any(op in label for op in COMPARISON_OPS)
        has_bool_word = any(w in label.lower() for w in BOOL_WORDS)
        if assignment:
            findings.append(Finding("R30", "error", f"Die Verzweigung »{label}« enthält eine Zuweisung – eine Verzweigung darf nur eine Ja/Nein-Bedingung enthalten.", [node.id], []))
        elif not has_comparison and not has_bool_word:
            findings.append(Finding("R30", "error", f"Die Verzweigung »{label}« enthält keine erkennbare Ja/Nein-Bedingung (z. B. mit ==, <, >, und, oder).", [node.id], []))
    return findings


def check_r31_process_content(nodes: Dict[int, "Node"]) -> List[Finding]:
    findings = []
    for node in nodes.values():
        if role_of(node) != "process":
            continue
        label = _display_label(node) or ""
        assignment = split_assignment(label)
        has_comparison = any(op in label for op in COMPARISON_OPS)
        if has_comparison and not assignment:
            findings.append(Finding(
                "R31", "error",
                f"Die Anweisung »{label}« enthält einen Vergleich, aber keine Zuweisung – gehört das nicht in einen Verzweigungsblock?",
                [node.id], [],
            ))
    return findings


def check_r36_subprocess(nodes: Dict[int, "Node"]) -> List[Finding]:
    findings = []
    for node in nodes.values():
        if role_of(node) != "subprocess":
            continue
        if not (_display_label(node) or "").strip() or not node.subdiagram:
            continue  # fehlende Beschriftung meldet bereits R29; leeres/unbenutztes subdiagram ist ok
        try:
            payload = json.loads(node.subdiagram)
            sub_nodes = {item["id"]: Node(**item) for item in payload.get("nodes", [])}
            sub_arrows = {item["id"]: Arrow(**item) for item in payload.get("arrows", [])}
        except (ValueError, TypeError, KeyError):
            findings.append(Finding("R36", "error", f"Die Funktion »{_display_label(node)}« enthält einen beschädigten Unterablaufplan.", [node.id], []))
            continue
        if sum(1 for n in sub_nodes.values() if role_of(n) == "start") != 1:
            findings.append(Finding("R36", "error", f"Die Funktion »{_display_label(node)}« hat keinen eindeutigen Start-Block im Unterablaufplan.", [node.id], []))
        for nested in evaluate_chart(sub_nodes, sub_arrows):
            findings.append(Finding(nested.rule, nested.severity, f"In Funktion »{_display_label(node)}«: {nested.message}", [node.id], []))
    return findings


# ---- Zusammenführung -------------------------------------------------------

def evaluate_chart(nodes: Dict[int, "Node"], arrows: Dict[int, "Arrow"], disabled_rules: Optional[Set[str]] = None) -> List[Finding]:
    """Run the full rule catalogue against a chart and return all findings.

    Pure function: does not modify `nodes`/`arrows`, has no side effects, and
    never raises on malformed input.
    """
    disabled_rules = disabled_rules or set()
    # Infofluss-Bloecke gehoeren nicht zum Ablauf: samt ihrer Pfeile ausblenden
    info_ids = {nid for nid, n in nodes.items() if is_info(n)}
    if info_ids:
        nodes = {nid: n for nid, n in nodes.items() if nid not in info_ids}
        arrows = {aid: a for aid, a in arrows.items()
                  if a.source_id not in info_ids and a.target_id not in info_ids}
    outgoing, incoming = _build_edge_maps(nodes, arrows)

    findings: List[Finding] = []
    findings += check_r01_start(nodes)
    findings += check_r02_stop_exists(nodes)
    findings += check_r03_multiple_stops(nodes)
    findings += check_r04_reachable_from_start(nodes, outgoing)
    findings += check_r05_reach_stop(nodes, incoming)
    findings += check_r06_connected(nodes, arrows)
    findings += check_r08_dangling_edges(nodes, arrows)
    findings += check_node_degrees(nodes, incoming, outgoing)
    findings += check_r11_self_loop(nodes, arrows)
    findings += check_r12_duplicate_edges(nodes, arrows)
    findings += check_geometry_ports(nodes, arrows)
    findings += check_r19_overlaps(nodes)
    findings += check_r18_crossings(nodes, arrows)
    findings += check_r25_empty_bodies(nodes, outgoing)
    nesting_findings, loop_body_nodes = analyze_control_structure_nesting(nodes, outgoing)
    findings += nesting_findings
    findings += check_r26_loop_condition(nodes, loop_body_nodes)
    findings += check_r27_r28_branch_labels(nodes, arrows, outgoing)
    findings += check_r29_labels(nodes)
    findings += check_r30_decision_content(nodes)
    findings += check_r31_process_content(nodes)
    findings += check_r36_subprocess(nodes)

    if disabled_rules:
        findings = [f for f in findings if f.rule not in disabled_rules]
    findings.sort(key=lambda f: (0 if f.severity == "error" else 1, f.rule))
    return findings


# Metadata for a future rule-settings UI: id -> (severity, short German title).
RULES: Dict[str, Tuple[str, str]] = {
    "R01": ("error", "Genau ein Start-Block"),
    "R02": ("error", "Mindestens ein Stop-Block"),
    "R03": ("warning", "Mehrere Stop-Blöcke"),
    "R04": ("error", "Erreichbarkeit vom Start"),
    "R05": ("error", "Jeder Block erreicht ein Stop"),
    "R06": ("error", "Ablaufplan zusammenhängend"),
    "R08": ("error", "Keine hängenden Pfeile"),
    "R10": ("error", "Ein-/Ausgangsgrad passt zum Blocktyp"),
    "R11": ("error", "Kein Selbstbezug"),
    "R12": ("warning", "Keine doppelten Pfeile"),
    "R14": ("error", "Pfeile unten raus, oben rein"),
    "R15": ("error", "Verzweigungszweige sauber getrennt"),
    "R16": ("warning", "Rücksprung zu einer Schleife nur als Hinweis"),
    "R17": ("warning", "Fluss von oben nach unten"),
    "R18": ("warning", "Keine Pfeilkreuzungen"),
    "R19": ("warning", "Keine überlappenden Blöcke"),
    "R20": ("error", "Kontrollstrukturen werden geschlossen"),
    "R22": ("error", "Saubere Verschachtelung"),
    "R23": ("error", "Beide Zweige treffen sich im selben Block"),
    "R25": ("warning", "Kein leerer Zweig/Rumpf"),
    "R26": ("warning", "Schleifenbedingung wird verändert"),
    "R27": ("error", "Ja/Nein-Beschriftung an Verzweigungen"),
    "R28": ("error", "Ja/Nein nur an Verzweigungen"),
    "R29": ("error", "Jeder Block ist beschriftet"),
    "R30": ("error", "Verzweigung enthält eine Bedingung"),
    "R31": ("error", "Anweisung enthält keinen Vergleich"),
    "R36": ("error", "Funktion referenziert gültigen Unterablaufplan"),
}


# Inhalt des Hilfe-Fensters (Web-Version: Abschnitt #help-modal in web/static/index.html)
HELP_TEXT: List[Tuple[str, str]] = [
    ("title", "Hilfe & Bedienung"),
    ("h", "Bausteine"),
    ("li", "Baustein aus der linken Leiste auf die Fläche ziehen – oder in der Leiste doppelklicken, dann erscheint er in der Mitte."),
    ("li", "Text ändern: Doppelklick auf den Baustein."),
    ("li", "Zeilenumbruch im Text: ⌘/Strg+Enter oder Shift+Enter. Enter allein bestätigt."),
    ("li", "Schriftgröße: Blöcke markieren, dann „A−“ / „A+“ in der Menüleiste. Für alle Blöcke vorher ⌘/Strg+A."),
    ("li", "Breite: Block markieren und den Griff rechts unten ziehen. Mehrere Blöcke auf gleiche Breite: "
           "markieren und „Breite angleichen“ bzw. ⌘/Strg+B. Automatische Breite: ⌘/Strg+Shift+B."),
    ("h", "Pfeile"),
    ("li", "Pfeil zeichnen: an einem blauen Anschlusspunkt anfassen und auf den Zielblock ziehen."),
    ("li", "Neuer Block am Pfeil: den Pfeil auf eine freie Stelle ziehen und loslassen – im Menü den Baustein "
           "wählen, er wird dort angelegt und gleich verbunden."),
    ("li", "Verzweigung schließen: Der rechte Zweig mündet von rechts in „Verzweigung zu“ – auch ein leerer Zweig "
           "direkt aus der Raute. Beim Loslassen auf dem rechten bzw. oberen Anschlusspunkt wird genau dieser verwendet."),
    ("li", "Knickpunkt: markierten Pfeil noch einmal anklicken setzt einen Knick, Ziehen verschiebt ihn, "
           "Doppelklick oder Rechtsklick entfernt ihn."),
    ("li", "Beschriften (z. B. Ja/Nein): Doppelklick auf den Pfeil."),
    ("li", "Rücksprung zu einer Schleife weiter oben ist erlaubt; der Pfeil mündet dann von oben ein."),
    ("h", "Auswählen & Bearbeiten"),
    ("li", "Mehrfachauswahl: Rahmen aufziehen oder Shift-Klick."),
    ("li", "Kopieren ⌘/Strg+C · Einfügen ⌘/Strg+V · Alles markieren ⌘/Strg+A · SVG kopieren ⌘/Strg+Shift+C"),
    ("li", "Rückgängig ⌘/Strg+Z · Wiederholen ⌘/Strg+Y"),
    ("li", "Löschen: Entf / Rückschritt-Taste oder der 🗑-Button."),
    ("h", "Funktionen (Unterprogramme)"),
    ("li", "Rechtsklick auf einen Funktionsblock → „Funktion öffnen …“."),
    ("li", "Oben links steht, wo du gerade bist (z. B. „Hauptprogramm › Funktion: berechne“). "
           "Zurück mit „← Zurück“ oder Esc."),
    ("h", "Informationsfluss"),
    ("li", "Den hellblauen Baustein „Infofluss“ links neben den Start setzen und von seinem rechten "
           "Anschlusspunkt einen Pfeil auf den Start ziehen."),
    ("li", "Doppelklick auf den Infofluss (oder Rechtsklick → „Informationsfluss öffnen …“) öffnet den "
           "IBD-Editor im Browser (Internetverbindung nötig). Mit „In Projekt übernehmen“ landet das "
           "Blockdiagramm im PAP."),
    ("li", "Text des Infofluss-Bausteins ändern: Rechtsklick → „Text ändern …“."),
    ("li", "Speichern legt zusätzlich die IBD-Datei (…_ibd.json) ab, PNG/JPG/SVG export zusätzlich das "
           "Bild des Informationsflusses (…_ibd.png usw.)."),
    ("li", "Die Prüfung ignoriert den Infofluss – er gehört nicht zum Ablauf."),
    ("h", "Prüfen, Speichern, Export"),
    ("li", "„Diagramm prüfen“ kontrolliert den Plan nach den PAP-Regeln (DIN 66001) und markiert die betroffenen Blöcke."),
    ("li", "Speichern/Laden als JSON-Datei – kompatibel mit der Web-Version."),
    ("li", "Export als PNG, JPG oder SVG. Das Bild enthält immer den ganzen PAP: Hauptprogramm und alle "
           "Funktionen nebeneinander, jeweils mit ihrem Namen als Überschrift."),
    ("li", "Raster ein/aus und Rasterweite unten in der linken Leiste."),
]


# ════════════════════════════════════════════════════════════════════════
# Informationsfluss: IBD-Editor im Browser
# ════════════════════════════════════════════════════════════════════════
#
# Tkinter kann keine Webseite anzeigen. Deshalb startet der Editor einen
# kleinen Webserver auf 127.0.0.1 und oeffnet im Standardbrowser eine Seite,
# die den IBD-Editor (ibd.mint-checker.de, ?embed=1) per iframe einbettet und
# dasselbe postMessage-Protokoll spricht wie die Web-Version. "In Projekt
# uebernehmen" schickt IBD-Datei, SVG und PNG per POST zurueck; der Editor holt
# die Ereignisse im Tk-Thread aus einer Queue. Jede Sitzung hat ein zufaelliges
# Token im Pfad, damit fremde Seiten nichts einschleusen koennen.

IBD_HOST_PAGE = """<!DOCTYPE html>
<html lang="de">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Informationsfluss – PAP Editor</title>
<style>
  html, body { margin: 0; height: 100%; font-family: Helvetica, Arial, sans-serif; }
  iframe { display: block; width: 100%; height: 100%; border: 0; }
  #done { display: none; position: fixed; inset: 0; background: #f8fafc; color: #0f172a;
          align-items: center; justify-content: center; text-align: center; font-size: 20px; padding: 24px; }
</style>
</head>
<body>
<iframe id="ibd" src="__IBD_URL__" title="Informationsfluss bearbeiten"></iframe>
<div id="done"></div>
<script>
const IBD_ORIGIN = "__IBD_ORIGIN__";
const BASE = "/ibd/__TOKEN__/";
const frame = document.getElementById("ibd");

function done(text) {
  frame.remove();
  const box = document.getElementById("done");
  box.textContent = text + " Dieses Fenster kann geschlossen werden.";
  box.style.display = "flex";
  window.close();   // klappt nur, wenn der Browser es erlaubt
}

function svgToPng(svg) {
  return new Promise(resolve => {
    if (!svg) { resolve(""); return; }
    const img = new Image();
    img.onload = () => {
      const c = document.createElement("canvas");
      c.width = Math.max(1, img.naturalWidth * 2);
      c.height = Math.max(1, img.naturalHeight * 2);
      c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
      resolve(c.toDataURL("image/png"));
    };
    img.onerror = () => resolve("");
    img.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(svg);
  });
}

window.addEventListener("message", async e => {
  if (e.source !== frame.contentWindow || e.origin !== IBD_ORIGIN) return;
  const m = e.data;
  if (!m || typeof m !== "object" || m.source !== "ibd-editor") return;
  if (m.event === "ready") {
    const r = await fetch(BASE + "load");
    if (!r.ok) { done("Die Sitzung ist beendet."); return; }
    const d = await r.json();
    frame.contentWindow.postMessage({ target: "ibd-editor", action: "load", diagram: d.diagram,
                                      title: d.title, downloads: true }, IBD_ORIGIN);
  } else if (m.event === "save") {
    const png = await svgToPng(m.svg);
    const r = await fetch(BASE + "save", { method: "POST", headers: { "Content-Type": "application/json" },
                                           body: JSON.stringify({ diagram: m.diagram, svg: m.svg || "", png }) });
    if (r.ok) done("Der Informationsfluss wurde in den PAP Editor übernommen.");
    else alert("Übernehmen fehlgeschlagen – ist der PAP Editor noch geöffnet?");
  } else if (m.event === "exit") {
    fetch(BASE + "exit", { method: "POST" }).catch(() => {});
    done("Bearbeitung beendet.");
  } else if (m.event === "download" && m.blob instanceof Blob) {
    const url = URL.createObjectURL(m.blob);
    const a = Object.assign(document.createElement("a"), { href: url, download: m.name || "informationsfluss" });
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
  }
});
</script>
</body>
</html>
"""


class IbdBridge:
    """Lokaler Webserver, ueber den der IBD-Editor im Browser mit dem PAP Editor spricht."""

    MAX_BODY = 32 * 1024 * 1024

    def __init__(self) -> None:
        self.sessions: Dict[str, dict] = {}
        self.events: "queue.Queue[Tuple[str, str, Optional[dict]]]" = queue.Queue()
        self.lock = threading.Lock()
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:   # keine Ausgaben auf der Konsole
                pass

            def _route(self) -> Tuple[Optional[str], Optional[dict], str]:
                parts = self.path.split("?", 1)[0].strip("/").split("/")
                if len(parts) < 2 or parts[0] != "ibd":
                    return None, None, ""
                with bridge.lock:
                    session = bridge.sessions.get(parts[1])
                return (parts[1] if session else None), session, (parts[2] if len(parts) > 2 else "")

            def _send(self, code: int, body: bytes = b"", ctype: str = "text/plain; charset=utf-8") -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def do_GET(self) -> None:
                token, session, action = self._route()
                if token is None:
                    self._send(404, "Diese Sitzung ist beendet.".encode("utf-8"))
                elif action == "":
                    page = (IBD_HOST_PAGE.replace("__IBD_URL__", IBD_URL)
                            .replace("__IBD_ORIGIN__", IBD_ORIGIN).replace("__TOKEN__", token))
                    self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
                elif action == "load":
                    body = json.dumps({"diagram": session["diagram"], "title": session["title"]}, ensure_ascii=False)
                    self._send(200, body.encode("utf-8"), "application/json; charset=utf-8")
                else:
                    self._send(404)

            def do_POST(self) -> None:
                token, _, action = self._route()
                if token is None or action not in ("save", "exit"):
                    self._send(404)
                    return
                length = int(self.headers.get("Content-Length") or 0)
                if length > IbdBridge.MAX_BODY:
                    self._send(413)
                    return
                raw = self.rfile.read(length) if length else b""
                data = None
                if action == "save":
                    try:
                        data = json.loads(raw.decode("utf-8"))
                    except (ValueError, UnicodeDecodeError):
                        self._send(400)
                        return
                    if not isinstance(data, dict) or not isinstance(data.get("diagram"), dict):
                        self._send(400)
                        return
                bridge.events.put((token, action, data))
                self._send(204)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def open_session(self, diagram: Optional[dict], title: str) -> str:
        token = secrets.token_urlsafe(16)
        with self.lock:
            self.sessions[token] = {"diagram": diagram, "title": title}
        return token

    def close_session(self, token: str) -> None:
        with self.lock:
            self.sessions.pop(token, None)

    def url(self, token: str) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/ibd/{token}/"

    def take_events(self, token: str) -> List[Tuple[str, Optional[dict]]]:
        found = []
        while True:
            try:
                event_token, action, data = self.events.get_nowait()
            except queue.Empty:
                return found
            if event_token == token:
                found.append((action, data))


def collect_ibds(items: List[dict]) -> List[dict]:
    """Infofluss-Bloecke mit Inhalt (als dict), auch aus den Unterablaufplaenen der Funktionen."""
    found: List[dict] = []
    for item in items:
        label = item.get("template_label", item.get("templateLabel"))
        if label == INFO_LABEL and item.get("ibd"):
            found.append(item)
        elif label == "Funktion" and item.get("subdiagram"):
            try:
                found += collect_ibds(json.loads(item["subdiagram"]).get("nodes", []))
            except (ValueError, TypeError, AttributeError):
                pass    # beschaedigt: meldet R36
    return found


def is_ibd_file(payload) -> bool:
    """Datei des IBD-Editors (…_ibd.json) statt eines Ablaufplans?"""
    if not isinstance(payload, dict):
        return False
    if payload.get("format") == "ibd-editor":
        return True
    items = payload.get("nodes") if isinstance(payload.get("nodes"), list) else []
    return bool(items) and not any(isinstance(n, dict) and (n.get("template_label") or n.get("templateLabel"))
                                   for n in items)


IBD_FILE_HINT = ("Das ist die Datei eines Informationsflusses (IBD), kein Ablaufplan.\n\n"
                 "Bitte die PAP-Datei laden (z. B. „%s“). Den Informationsfluss öffnest du danach "
                 "per Doppelklick auf den Infofluss-Block – er ist in der PAP-Datei enthalten.")


def ibd_path(path: str, index: int, count: int, ext: str) -> str:
    """diagramm.png -> diagramm_ibd.png (bei mehreren: _ibd_2, _ibd_3 …)."""
    stem = os.path.splitext(path)[0]
    return f"{stem}_ibd{'_' + str(index + 1) if count > 1 else ''}{ext}"


class PapEditor(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(APP_TITLE)
        self.geometry("1400x900")
        self.minsize(1180, 760)

        self._node_fonts: Dict[int, tkfont.Font] = {}    # Messschriften je Schriftgroesse

        self.nodes: Dict[int, Node] = {}
        self.arrows: Dict[int, Arrow] = {}
        self.selected_node_ids: Set[int] = set()
        self.selected_arrow_id: Optional[int] = None
        self.drag_node_id: Optional[int] = None
        self.drag_bend: Optional[Tuple[int, int]] = None    # (arrow_id, index) beim Verschieben eines Knickpunkts
        self.drag_width_node: Optional[int] = None          # Block, dessen Breite gerade gezogen wird
        self.last_bend: Optional[Tuple[int, int, float]] = None  # zuletzt per Klick gesetzter Knickpunkt (+ Zeitpunkt)
        self.drag_offset: Tuple[float, float] = (0, 0)
        self.drag_snapshot: Optional[str] = None
        self.drag_moved = False
        self.rubber_band: Optional[Tuple[float, float, float, float]] = None
        self.connection_source: Optional[Tuple[int, str]] = None
        self.temp_arrow_id: Optional[int] = None
        self.temp_arrow_target: Optional[Tuple[float, float]] = None
        # Pfeil ins Leere, waehrend die Blockauswahl offen ist: (Quelle, Port, Spitze)
        self.pending_connection: Optional[Tuple[int, str, Tuple[float, float]]] = None
        self._swatch_cache: Dict[str, tk.PhotoImage] = {}
        self.palette_drag_kind: Optional[Tuple[str, str, str]] = None
        self.palette_preview_id: Optional[int] = None
        self.palette_preview_label_id: Optional[int] = None
        self._context_menu: Optional[tk.Menu] = None    # Kontextmenue eines Funktions-/Infofluss-Blocks
        self._ibd_bridge: Optional[IbdBridge] = None     # lokaler Webserver fuer den IBD-Editor
        self._ibd_dialog: Optional[tk.Toplevel] = None   # Hinweisfenster, solange der IBD-Editor offen ist
        self.next_node_id = 1
        self.next_arrow_id = 1
        self.current_file: Optional[str] = None
        self.grid_size = GRID_SIZE
        self.undo_stack: List[str] = []
        self.redo_stack: List[str] = []
        self.context_stack: List[dict] = []      # geöffnete Funktionen (Drill-in)
        self.context_title = "Hauptprogramm"
        self.palette_images: Dict[str, tk.PhotoImage] = {}
        self.canvas_images: Dict[str, tk.PhotoImage] = {}
        self.export_images: Dict[str, object] = {}
        self.image_sizes: Dict[str, Tuple[int, int]] = {}
        # bei einer mit PyInstaller gepackten App liegen die Ressourcen in sys._MEIPASS
        self.base_dir = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))

        self._set_app_icon()
        self._load_images()
        self._build_ui()
        self._bind_events()
        self._redraw()

    def _set_app_icon(self) -> None:
        """Logo fuer Fenster und Taskleiste (unter macOS kommt das Dock-Icon aus der .app)."""
        path = os.path.join(self.base_dir, "assets", "icon.png")
        try:
            self._app_icon = tk.PhotoImage(file=path)
            self.iconphoto(True, self._app_icon)
        except tk.TclError:
            pass    # Icon fehlt: Standard-Icon ist kein Beinbruch

    def _load_images(self) -> None:
        for label, _, rel in NODE_TYPES:
            path = os.path.join(self.base_dir, rel)
            if rel and os.path.isfile(path):
                try:
                    if Image is not None and ImageTk is not None:
                        source = Image.open(path).convert("RGBA")
                        self.export_images[rel] = source
                        palette_image = ImageOps.contain(source.copy(), PALETTE_IMAGE_BOUNDS, method=Image.Resampling.LANCZOS)
                        canvas_image = ImageOps.contain(source.copy(), CANVAS_IMAGE_BOUNDS, method=Image.Resampling.LANCZOS)
                        self.palette_images[label] = ImageTk.PhotoImage(palette_image)
                        self.canvas_images[label] = ImageTk.PhotoImage(canvas_image)
                        self.image_sizes[rel] = canvas_image.size
                    else:
                        self.palette_images[label] = tk.PhotoImage(file=path)
                        self.canvas_images[label] = tk.PhotoImage(file=path)
                        self.image_sizes[rel] = (NODE_W, NODE_H)
                except tk.TclError:
                    pass

    def _build_ui(self) -> None:
        self.columnconfigure(1, weight=1)
        self.rowconfigure(0, weight=1)

        self.left = tk.Frame(self, bg=SIDEBAR_BG, width=252)
        self.left.grid(row=0, column=0, sticky="nsew")
        self.left.grid_propagate(False)

        self.right = tk.Frame(self, bg=CANVAS_BG)
        self.right.grid(row=0, column=1, sticky="nsew")
        self.right.rowconfigure(1, weight=1)
        self.right.columnconfigure(0, weight=1)

        title = tk.Label(self.left, text="PAP Editor", bg=SIDEBAR_BG, fg=PALETTE_FG, font=("Helvetica", 19, "bold"))
        title.pack(anchor="w", padx=18, pady=(20, 2))
        subtitle = tk.Label(self.left, text="Programmablaufplan-Designer", bg=SIDEBAR_BG, fg=PALETTE_MUTED, font=("Helvetica", 9))
        subtitle.pack(anchor="w", padx=18, pady=(0, 14))

        section = tk.Label(self.left, text="BAUSTEINE", bg=SIDEBAR_BG, fg=PALETTE_MUTED, font=("Helvetica", 9, "bold"))
        section.pack(anchor="w", padx=18, pady=(0, 6))

        palette_frame = tk.Frame(self.left, bg=SIDEBAR_BG)
        palette_frame.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        self.palette = tk.Canvas(palette_frame, bg=SIDEBAR_BG, highlightthickness=0, width=236)
        palette_scrollbar = tk.Scrollbar(palette_frame, orient="vertical", command=self.palette.yview)
        self.palette.configure(yscrollcommand=palette_scrollbar.set)
        self.palette.pack(side="left", fill="both", expand=True)
        palette_scrollbar.pack(side="right", fill="y")
        self.palette.bind("<MouseWheel>", lambda e: self.palette.yview_scroll(int(-e.delta / 40) or (-1 if e.delta > 0 else 1), "units"))
        self.palette.bind("<Button-4>", lambda e: self.palette.yview_scroll(-1, "units"))
        self.palette.bind("<Button-5>", lambda e: self.palette.yview_scroll(1, "units"))

        grid_frame = tk.Frame(self.left, bg=SIDEBAR_BG)
        grid_frame.pack(fill="x", padx=16, pady=(6, 4))
        self.show_grid = tk.BooleanVar(value=True)
        tk.Checkbutton(
            grid_frame, text="Raster", variable=self.show_grid, command=self._redraw,
            bg=SIDEBAR_BG, fg=PALETTE_FG, selectcolor=SIDEBAR_BG, activebackground=SIDEBAR_BG,
            activeforeground=PALETTE_FG, highlightthickness=0, bd=0, font=("Helvetica", 10, "bold"),
        ).pack(side="left")
        self.grid_size_var = tk.IntVar(value=self.grid_size)
        tk.Spinbox(
            grid_frame, from_=10, to=100, increment=5, width=4, textvariable=self.grid_size_var,
            command=self._on_grid_size_change, justify="center",
        ).pack(side="right")
        tk.Label(grid_frame, text="px", bg=SIDEBAR_BG, fg=PALETTE_MUTED, font=("Helvetica", 9)).pack(side="right", padx=(0, 4))

        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Sidebar.TButton", padding=(9, 6), font=("Helvetica", 10), relief="flat",
                        background="#334155", foreground=PALETTE_FG, borderwidth=0)
        style.map("Sidebar.TButton", background=[("active", "#475569")])
        style.configure("Accent.TButton", padding=(9, 6), font=("Helvetica", 10, "bold"), relief="flat",
                        background=ACCENT, foreground="#ffffff", borderwidth=0)
        style.map("Accent.TButton", background=[("active", "#4f46e5")])
        style.configure("Danger.TButton", padding=(9, 6), font=("Helvetica", 10, "bold"), relief="flat",
                        background="#dc2626", foreground="#ffffff", borderwidth=0)
        style.map("Danger.TButton",
                  background=[("disabled", "#e2e8f0"), ("active", "#b91c1c")],
                  foreground=[("disabled", "#94a3b8")])
        style.configure("SideHelp.TButton", padding=(10, 9), font=("Helvetica", 12, "bold"), relief="flat",
                        background=PALETTE_CARD, foreground=PALETTE_FG, borderwidth=0)
        style.map("SideHelp.TButton", background=[("active", "#2d3f55")])

        # Die fruehere Mini-Beschreibung ist in das Hilfe-Fenster gewandert
        ttk.Button(self.left, text="Hilfe & Bedienung", command=self.show_help,
                   style="SideHelp.TButton").pack(fill="x", padx=16, pady=(4, 16))

        # Kopfleiste in zwei Zeilen, damit der Ebenen-Name nie von den Knoepfen
        # verdraengt wird:  Zurück · Hauptprogramm/Funktion (wächst) · Status
        #                   Menüleiste (bricht bei schmalem Fenster um)
        topbar = tk.Frame(self.right, bg=STATUS_BG)
        topbar.grid(row=0, column=0, columnspan=2, sticky="ew")
        topbar.columnconfigure(1, weight=1)

        self.back_button = ttk.Button(topbar, text="← Zurück", command=self.close_function, style="Sidebar.TButton")
        self.breadcrumb = tk.StringVar(value=self.context_title)
        tk.Label(topbar, textvariable=self.breadcrumb, bg=STATUS_BG, fg="#0f172a", anchor="w",
                 padx=12, pady=5, font=("Helvetica", 14, "bold")).grid(row=0, column=1, sticky="ew")

        self.status = tk.StringVar(value="Bereit")
        self._status_hold_until = 0.0
        self.status_label = tk.Label(topbar, textvariable=self.status, anchor="e", bg=STATUS_BG, fg="#475569",
                                     padx=12, pady=5, font=("Helvetica", 10))
        self.status_label.grid(row=0, column=2, sticky="e")

        self.menubar = tk.Frame(topbar, bg=STATUS_BG)
        self.menubar.grid(row=1, column=0, columnspan=3, sticky="ew", padx=(8, 8), pady=(0, 4))
        self.menu_buttons: List[ttk.Button] = []
        for text, command, kind in [
            ("Diagramm prüfen", self.check_diagram, "Accent.TButton"),
            ("Breite angleichen", self.equalize_width, "Sidebar.TButton"),
            ("A−", lambda: self.change_font_size(-1), "Sidebar.TButton"),
            ("A+", lambda: self.change_font_size(+1), "Sidebar.TButton"),
            ("Neu", self.new_diagram, "Sidebar.TButton"),
            ("Laden", self.load_diagram, "Sidebar.TButton"),
            ("Speichern", self.save_diagram, "Sidebar.TButton"),
            ("PNG export", self.export_png, "Sidebar.TButton"),
            ("JPG export", self.export_jpg, "Sidebar.TButton"),
            ("SVG kopieren", self.copy_svg, "Sidebar.TButton"),
            ("SVG export", self.export_svg, "Sidebar.TButton"),
        ]:
            self.menu_buttons.append(ttk.Button(self.menubar, text=text, command=command, style=kind))
        self.delete_button = ttk.Button(self.menubar, text="🗑 Löschen", command=self.delete_selected,
                                        style="Danger.TButton", state="disabled")
        self.menu_buttons.append(self.delete_button)
        self.menubar.bind("<Configure>", self._layout_menubar)
        self._menubar_width = 0

        self.canvas = tk.Canvas(self.right, bg=CANVAS_BG, highlightthickness=0, scrollregion=(0, 0, 5000, 5000))
        self.canvas.grid(row=1, column=0, sticky="nsew")
        xbar = tk.Scrollbar(self.right, orient="horizontal", command=self.canvas.xview)
        ybar = tk.Scrollbar(self.right, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(xscrollcommand=xbar.set, yscrollcommand=ybar.set)
        xbar.grid(row=2, column=0, sticky="ew")
        ybar.grid(row=1, column=1, sticky="ns")

        self._draw_palette()

    def _layout_menubar(self, event: Optional[tk.Event] = None) -> None:
        """Knoepfe der Menueleiste zeilenweise anordnen (umbrechen wie Text)."""
        width = event.width if event is not None else self.menubar.winfo_width()
        if width <= 1 or width == self._menubar_width:
            return
        self._menubar_width = width
        # place statt grid: jede Zeile behaelt die natuerlichen Knopfbreiten
        x = y = row_h = 0
        for button in self.menu_buttons:
            bw, bh = button.winfo_reqwidth(), button.winfo_reqheight()
            if x and x + bw > width:
                x, y, row_h = 0, y + row_h + 4, 0
            button.place(x=x, y=y + 2)
            x += bw + 4
            row_h = max(row_h, bh)
        self.menubar.configure(height=y + row_h + 4)

    def show_help(self) -> None:
        """Hilfe-Fenster mit der Bedienung in gut lesbarer Schrift."""
        existing = getattr(self, "_help_window", None)
        if existing is not None and existing.winfo_exists():
            existing.deiconify()
            existing.lift()
            existing.focus_set()
            return
        win = tk.Toplevel(self)
        win.title("Hilfe & Bedienung – PAP Editor")
        win.geometry("720x640")
        win.transient(self)
        self._help_window = win

        frame = tk.Frame(win, bg="#ffffff")
        frame.pack(fill="both", expand=True)
        text = tk.Text(frame, wrap="word", bg="#ffffff", fg="#1e293b", relief="flat",
                       padx=22, pady=14, font=("Helvetica", 14), spacing1=2, spacing3=4,
                       highlightthickness=0, cursor="arrow")
        scroll = tk.Scrollbar(frame, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        text.pack(side="left", fill="both", expand=True)
        text.tag_configure("title", font=("Helvetica", 20, "bold"), foreground="#0f172a", spacing3=8)
        text.tag_configure("h", font=("Helvetica", 16, "bold"), foreground=ACCENT, spacing1=14, spacing3=4)
        text.tag_configure("li", lmargin1=8, lmargin2=26)
        for kind, content in HELP_TEXT:
            if kind == "li":
                text.insert("end", "•  " + content + "\n", "li")
            else:
                text.insert("end", content + "\n", kind)
        text.configure(state="disabled")

        bar = tk.Frame(win, bg="#f1f5f9")
        bar.pack(fill="x")
        ttk.Button(bar, text="Schließen", command=win.destroy, style="Accent.TButton").pack(side="right", padx=14, pady=10)
        win.bind("<Escape>", lambda e: (win.destroy(), "break")[1])
        win.focus_set()

    def _bind_events(self) -> None:
        self.canvas.bind("<Button-1>", self.on_canvas_click)
        self.canvas.bind("<B1-Motion>", self.on_canvas_drag)
        self.canvas.bind("<ButtonRelease-1>", self.on_canvas_release)
        self.canvas.bind("<Double-Button-1>", self.on_canvas_double_click)
        self.canvas.bind("<Button-3>", self.on_canvas_right_click)
        if sys.platform == "darwin":                 # Sekundaerklick auf dem Mac
            self.canvas.bind("<Button-2>", self.on_canvas_right_click)
            self.canvas.bind("<Control-Button-1>", self.on_canvas_right_click)
        self.canvas.bind("<Motion>", self.on_canvas_motion)
        # bind_all: Buttons und Dialoge ziehen den Fokus vom Canvas weg
        self.bind_all("<Delete>", self._on_delete_key)
        self.bind_all("<BackSpace>", self._on_delete_key)
        self.canvas.focus_set()
        self.bind_all("<B1-Motion>", self.on_global_drag, add="+")
        self.bind_all("<ButtonRelease-1>", self.on_global_release, add="+")

        for seq in ("<Control-c>", "<Command-c>"):
            self.bind_all(seq, self.copy_selection)
        for seq in ("<Control-v>", "<Command-v>"):
            self.bind_all(seq, self.paste_selection)
        for seq in ("<Control-z>", "<Command-z>"):
            self.bind_all(seq, self.undo)
        for seq in ("<Control-y>", "<Command-y>", "<Control-Shift-z>", "<Command-Shift-z>"):
            self.bind_all(seq, self.redo)
        for seq in ("<Control-a>", "<Command-a>"):
            self.bind_all(seq, self.select_all)
        for seq in ("<Control-Shift-C>", "<Command-Shift-C>"):
            self.bind_all(seq, self.copy_svg)
        for seq in ("<Control-b>", "<Command-b>"):
            self.bind_all(seq, self.equalize_width)
        for seq in ("<Control-Shift-B>", "<Command-Shift-B>"):
            self.bind_all(seq, self.reset_width)
        self.bind_all("<Escape>", self.close_function)

        self.palette.bind("<Button-1>", self.on_palette_click)
        self.palette.bind("<B1-Motion>", self.on_palette_drag)
        self.palette.bind("<ButtonRelease-1>", self.on_palette_release)
        self.palette.bind("<Double-Button-1>", self.on_palette_double_click)

    def _create_start_scene(self) -> None:
        start = self.add_node("Start", "terminator", "Start", 350, 120, image_rel="Bilder/Start.png")
        middle = self.add_node("Funktion", "subroutine", "Schritt 1", 350, 280, image_rel="Bilder/Funktion.png")
        stop = self.add_node("Stop", "terminator", "Stop", 350, 440, image_rel="Bilder/Stop.png")
        self.add_arrow_between(start.id, "bottom", middle.id, "top")
        self.add_arrow_between(middle.id, "bottom", stop.id, "top")

    def _draw_palette(self) -> None:
        self.palette.delete("all")
        y = 12
        card_h = 62
        self.palette_items: List[Tuple[float, float, float, float, Tuple[str, str, str]]] = []
        for label, kind, rel in NODE_TYPES:
            x1, y1, x2, y2 = 12, y, 224, y + card_h
            self.palette.create_polygon(rounded_rect_points(x1, y1, x2, y2, 10), fill=PALETTE_CARD, outline=PALETTE_CARD_LINE, width=1, smooth=True)
            self._draw_palette_shape(kind, label, 44, (y1 + y2) / 2)
            self.palette.create_text(84, (y1 + y2) / 2 - 8, anchor="w", fill=PALETTE_FG, font=("Helvetica", 11, "bold"), text=label)
            self.palette.create_text(84, (y1 + y2) / 2 + 10, anchor="w", fill=PALETTE_MUTED, font=("Helvetica", 8), text="ziehen · doppelklick")
            self.palette_items.append((x1, y1, x2, y2, (label, kind, rel)))
            y += card_h + 8
        self.palette.config(scrollregion=(0, 0, 236, max(y, 500)))

    def _draw_palette_shape(self, kind: str, label: str, cx: float, cy: float) -> None:
        fill, border = NODE_STYLE.get(label, DEFAULT_STYLE)
        shape = NODE_SHAPE.get(label, kind)
        w, h = 48, 26
        x1, y1, x2, y2 = cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2
        if shape == "terminator":
            self.palette.create_polygon(rounded_rect_points(x1, y1, x2, y2, h / 2), fill=fill, outline=border, width=2, smooth=True)
        elif shape == "diamond":
            self.palette.create_polygon(diamond_points(cx, cy, w, h + 8), fill=fill, outline=border, width=2)
        elif shape == "connector":
            d = 20
            self.palette.create_oval(cx - d / 2, cy - d / 2, cx + d / 2, cy + d / 2, fill=PALETTE_CARD, outline="#e5e7eb", width=2)
        elif shape == "loop_start":
            self.palette.create_polygon(loop_start_points(cx, cy, w, h), fill=fill, outline=border, width=2)
        elif shape == "loop_end":
            self.palette.create_polygon(loop_end_points(cx, cy, w, h), fill=fill, outline=border, width=2)
        elif shape == "subroutine":
            self.palette.create_rectangle(x1, y1, x2, y2, fill=fill, outline=border, width=2)
            self.palette.create_line(x1 + 6, y1, x1 + 6, y2, fill=border, width=2)
            self.palette.create_line(x2 - 6, y1, x2 - 6, y2, fill=border, width=2)
        else:
            self.palette.create_rectangle(x1, y1, x2, y2, fill=fill, outline=border, width=2)

    def _redraw(self) -> None:
        self.canvas.delete("all")
        self._occupied = self._occupied_ports()
        self._draw_grid()
        for arrow in self.arrows.values():
            if arrow.id == -1:
                continue
            self._draw_arrow(arrow)
        for node in self.nodes.values():
            self._draw_node(node)
        self._draw_temp_arrow()
        if self.rubber_band:
            x1, y1, x2, y2 = self.rubber_band
            self.canvas.create_rectangle(x1, y1, x2, y2, outline=ACCENT, width=1, dash=(3, 3), fill="")
        has_selection = bool(self.selected_node_ids) or self.selected_arrow_id is not None
        self.delete_button.state(["!disabled"] if has_selection else ["disabled"])
        self._update_status()

    def _flash_status(self, message: str, ms: int = 3000) -> None:
        self._status_hold_until = time.monotonic() + ms / 1000
        self.status.set(message)
        self.status_label.configure(fg="#15803d")
        self.after(ms, self._end_flash)

    def _end_flash(self) -> None:
        if time.monotonic() >= self._status_hold_until:
            self.status_label.configure(fg="#475569")
            self._update_status()

    def _update_status(self) -> None:
        if time.monotonic() < self._status_hold_until:
            return
        self.status.set(f"Knoten: {len(self.nodes)}   Verbindungen: {len(self.arrows)}   Datei: {os.path.basename(self.current_file) if self.current_file else 'unbenannt'}")

    def _draw_node(self, node: Node) -> None:
        _, border = NODE_STYLE.get(node.template_label, DEFAULT_STYLE)
        selected = node.id in self.selected_node_ids
        outline = ACCENT if selected else border
        width = 3 if selected else 2
        if selected:
            x1, y1, x2, y2 = node.bbox()
            self.canvas.create_rectangle(x1 - 6, y1 - 6, x2 + 6, y2 + 6, outline=ACCENT, width=1, dash=(3, 3))
        paint_node(self.canvas, node, outline, width, CANVAS_BG)
        self._draw_ports(node)
        if selected and len(self.selected_node_ids) == 1:
            self._draw_width_grip(node)

    def _width_grip_pos(self, node: Node) -> Tuple[float, float]:
        _, _, x2, y2 = node.bbox()
        return x2 + GRIP, y2 + GRIP

    def _draw_width_grip(self, node: Node) -> None:
        """Anfasser rechts unten an der Auswahl – zieht die Blockbreite auf."""
        if not _is_resizable(node):
            return
        gx, gy = self._width_grip_pos(node)
        self.canvas.create_rectangle(gx - GRIP, gy - GRIP, gx + GRIP, gy + GRIP,
                                     fill="#ffffff", outline=ACCENT, width=2)
        self.canvas.create_line(gx - 3, gy - 1, gx + 3, gy - 1, fill=ACCENT)
        self.canvas.create_line(gx - 3, gy + 2, gx + 3, gy + 2, fill=ACCENT)

    def _allowed_ports(self, node: Node) -> List[str]:
        if is_info(node):                            # fuehrt nur nach rechts zum Start
            return ["right"]
        # Verzweigung auf/zu verzweigen bzw. führen nur nach rechts zusammen
        if shape_of(node) in ("diamond", "connector"):
            ports = ["top", "bottom", "right"]
        else:
            ports = ["top", "bottom"]
        if node.template_label == "Start":          # Programmstart: kein Eingang oben
            ports = [p for p in ports if p != "top"]
        elif node.template_label == "Stop":         # Programmende: kein Ausgang unten
            ports = [p for p in ports if p != "bottom"]
        return ports

    def _occupied_ports(self) -> Set[Tuple[int, str]]:
        occ: Set[Tuple[int, str]] = set()
        for arrow in self.arrows.values():
            occ.add((arrow.source_id, arrow.source_port))
            occ.add((arrow.target_id, arrow.target_port))
        return occ

    def _draw_grid(self) -> None:
        if not self.show_grid.get():
            return
        step = self.grid_size
        x1 = int(self.canvas.canvasx(0))
        y1 = int(self.canvas.canvasy(0))
        x2 = int(self.canvas.canvasx(self.canvas.winfo_width()))
        y2 = int(self.canvas.canvasy(self.canvas.winfo_height()))
        start_x = x1 - (x1 % step)
        start_y = y1 - (y1 % step)
        for x in range(start_x, x2 + step, step):
            self.canvas.create_line(x, y1, x, y2, fill=GRID_COLOR)
        for y in range(start_y, y2 + step, step):
            self.canvas.create_line(x1, y, x2, y, fill=GRID_COLOR)

    def _draw_ports(self, node: Node) -> None:
        ports = node.ports()
        occupied = getattr(self, "_occupied", set())
        for name in self._allowed_ports(node):
            if (node.id, name) in occupied:      # verbundene Ports ausblenden
                continue
            px, py = ports[name]
            self.canvas.create_oval(px - PORT_RADIUS, py - PORT_RADIUS, px + PORT_RADIUS, py + PORT_RADIUS, fill="#ffffff", outline=ACCENT, width=1)

    def _arrow_route(self, arrow: Arrow) -> Optional[List[Tuple[float, float]]]:
        source = self.nodes.get(arrow.source_id)
        target = self.nodes.get(arrow.target_id)
        if not source or not target:
            return None
        start = source.ports()[arrow.source_port]
        end = target.ports()[arrow.target_port]
        points = approach_points(start, list(arrow.waypoints), end, arrow.target_port)
        return orthogonal_points(start, arrow.source_port, points, end, arrow.target_port)

    def _arrow_label_pos(self, route: List[Tuple[float, float]], arrow: Optional[Arrow] = None) -> Tuple[float, float]:
        # Ja/Nein einer Verzweigung steht neben der Raute, nicht im Pfeil
        source = self.nodes.get(arrow.source_id) if arrow else None
        if source is not None and source.template_label == "Verzweigung" and len(route) >= 2:
            sx, sy = route[0]
            if arrow.source_port == "right":
                return sx + 8, sy - 10
            if arrow.source_port == "bottom":
                return sx + 6, sy + 16
        # midpoint of the longest segment reads best for a right-angled path
        best_len, best = -1.0, route[len(route) // 2]
        for (ax, ay), (bx, by) in zip(route, route[1:]):
            seg = abs(bx - ax) + abs(by - ay)
            if seg > best_len:
                best_len, best = seg, ((ax + bx) / 2, (ay + by) / 2)
        return best

    def _arrow_in_selection(self, arrow: Arrow) -> bool:
        return arrow.source_id in self.selected_node_ids and arrow.target_id in self.selected_node_ids

    def _draw_arrow(self, arrow: Arrow, dashed: bool = False) -> None:
        route = self._arrow_route(arrow)
        if not route:
            return
        color = HIGHLIGHT if arrow.id == self.selected_arrow_id or self._arrow_in_selection(arrow) else ARROW_COLOR
        flat = [coord for point in route for coord in point]
        self.canvas.create_line(*flat, fill=color, width=2, arrow="last", smooth=False, dash=(5, 4) if dashed else None)
        if arrow.label:
            mx, my = self._arrow_label_pos(route, arrow)
            self.canvas.create_rectangle(mx - 3, my - 9, mx + 6 + 7 * len(arrow.label), my + 9, fill=CANVAS_BG, outline="")
            self.canvas.create_text(mx, my, text=arrow.label, fill=TEXT_COLOR, font=("Helvetica", 10, "bold"), anchor="w")
        if arrow.id == self.selected_arrow_id:
            self._draw_bends(arrow)

    def _draw_bends(self, arrow: Arrow) -> None:
        """Knickpunkte des markierten Pfeils als verschiebbare Griffe zeichnen."""
        for wx, wy in arrow.waypoints:
            self.canvas.create_oval(wx - BEND_RADIUS, wy - BEND_RADIUS, wx + BEND_RADIUS, wy + BEND_RADIUS,
                                    fill="#ffffff", outline=ACCENT, width=2)

    def _draw_temp_arrow(self) -> None:
        # Waehrend die Blockauswahl offen ist, bleibt der Pfeil ins Leere stehen.
        if self.connection_source and self.temp_arrow_target:
            source_id, source_port = self.connection_source
            tip = self.temp_arrow_target
        elif self.pending_connection:
            source_id, source_port, tip = self.pending_connection
        else:
            return
        source = self.nodes.get(source_id)
        if not source:
            return
        start = source.ports()[source_port]
        # Ueber einem moeglichen Ziel schon am spaeteren Anschluss andocken
        end, target_port = tip, "top"
        target_id = self._hit_test_node(*tip)
        if target_id and target_id != source_id:
            target = self.nodes[target_id]
            target_port = self._best_target_port(source_port, source, target, *tip)
            end = target.ports()[target_port]
        points = approach_points(start, [], end, target_port)
        route = orthogonal_points(start, source_port, points, end, target_port)
        flat = [coord for point in route for coord in point]
        self.canvas.create_line(*flat, fill="#7c3aed", width=2, arrow="last", dash=(4, 4))

    def add_node(self, label: str, kind: str, text: str, x: float, y: float, image_rel: str = "") -> Node:
        x = self.snap(x)
        y = self.snap(y)
        width, height = self._image_size_for_rel(image_rel)
        node = Node(self.next_node_id, kind, text or label, x, y, width=width, height=height, image_rel=image_rel, template_label=label)
        self._fit_node_size(node)
        self.nodes[node.id] = node
        self.next_node_id += 1
        return node

    def _measurer(self, node: Node):
        """Messfunktion fuer den Text eines Blocks (abhaengig von seiner Schriftgroesse)."""
        size = node.font_size or FONT_SIZE
        font = self._node_fonts.get(size)
        if font is None:
            font = self._node_fonts[size] = tkfont.Font(family="Helvetica", size=size, weight="bold")
        return font.measure

    def _fit_node_size(self, node: Node) -> None:
        """Grow the block so its label fits the shape (diamonds taper, connectors are round).

        Bloecke mit manuell gesetzter Breite wachsen nicht mehr in die Breite –
        der Text bricht dann um und die Hoehe waechst."""
        shape = shape_of(node)
        if shape == "connector":
            node.width = node.height = 26
            return
        if shape in UNLABELED_SHAPES:
            return
        label = node.label or ""
        measure = self._measurer(node)
        if not node.manual_width:
            text_w = max((measure(para) for para in label.split("\n")), default=0) + 24
            if shape == "diamond":
                node.width = max(node.width, self.snap(text_w * 1.7))
            else:
                node.width = max(node.width, self.snap(text_w))
        node.width = max(MIN_NODE_W, node.width)
        lines = len(wrap_lines(measure, label, max(20, node.width - 18)))
        need_h = lines * line_height(node) + (40 if shape == "diamond" else 22)
        node.height = max(88 if shape == "diamond" else NODE_H, need_h)

    def set_node_width(self, node: Node, width: float) -> None:
        """Breite von Hand festlegen (rastet aufs Raster, Hoehe folgt dem Text)."""
        if not _is_resizable(node):
            return
        node.width = max(MIN_NODE_W, self.snap(width))
        node.manual_width = True
        self._fit_node_size(node)

    def _resizable_nodes(self) -> List[Node]:
        return [node for node in (self.nodes.get(nid) for nid in self.selected_node_ids)
                if _is_resizable(node)]

    def _is_typing(self) -> bool:
        """Waehrend einer Texteingabe duerfen die Tastenkuerzel nicht zuschlagen."""
        try:
            return isinstance(self.focus_get(), (tk.Text, tk.Entry, ttk.Entry))
        except KeyError:
            return False

    def equalize_width(self, event: Optional[tk.Event] = None) -> str:
        """Alle markierten Bloecke auf die Breite des breitesten bringen."""
        if event is not None and self._is_typing():
            return ""
        selection = self._resizable_nodes()
        if len(selection) < 2:
            self.status.set("Mindestens zwei Bloecke markieren, um die Breite anzugleichen.")
            return "break"
        width = max(node.width for node in selection)
        self._push_undo()
        for node in selection:
            self.set_node_width(node, width)
        self._redraw()
        self.status.set(f"{len(selection)} Bloecke auf {int(width)} px Breite gebracht")
        return "break"

    def change_font_size(self, delta: int) -> None:
        """Schrift der markierten Bloecke vergroessern (+1) / verkleinern (−1)."""
        nodes = [self.nodes[i] for i in self.selected_node_ids
                 if i in self.nodes and shape_of(self.nodes[i]) not in UNLABELED_SHAPES]
        if not nodes:
            self.status.set("Erst einen oder mehrere Blöcke markieren (alle: ⌘/Strg+A), dann A− / A+.")
            return
        self._push_undo()
        for node in nodes:
            node.font_size = max(FONT_MIN, min(FONT_MAX, (node.font_size or FONT_SIZE) + delta))
            # automatische Breite darf beim Verkleinern auch wieder schrumpfen
            if not node.manual_width:
                node.width = NODE_W
            node.height = NODE_H
            self._fit_node_size(node)
        self._redraw()
        sizes = " / ".join(str(s) for s in sorted({n.font_size for n in nodes}))
        self.status.set(f"Schriftgröße: {sizes} pt ({len(nodes)} Block/Blöcke)")

    def reset_width(self, event: Optional[tk.Event] = None) -> str:
        """Automatische Breite wiederherstellen."""
        if event is not None and self._is_typing():
            return ""
        selection = self._resizable_nodes()
        if not selection:
            return "break"
        self._push_undo()
        for node in selection:
            node.manual_width = False
            node.width = NODE_W
            self._fit_node_size(node)
        self._redraw()
        self.status.set(f"{len(selection)} Block/Bloecke auf automatische Breite zurueckgesetzt")
        return "break"

    def _node_image_key(self, node: Node) -> str:
        for label, _, rel in NODE_TYPES:
            if rel == node.image_rel:
                return label
        return ""

    def _image_size_for_rel(self, image_rel: str) -> Tuple[float, float]:
        return NODE_W, NODE_H

    def add_arrow_between(self, source_id: int, source_port: str, target_id: int, target_port: str) -> Optional[Arrow]:
        if source_id == target_id:
            return None
        source = self.nodes.get(source_id)
        target = self.nodes.get(target_id)
        if not source or not target:
            return None
        if source_port == "top" or target_port == "bottom":
            return None
        # Infofluss nur von rechts an die linke Seite des Start-Blocks
        if is_info(source) or is_info(target) or target_port == "left":
            if not is_info(source) or target.template_label != "Start" or target_port != "left":
                return None
        if self._has_path(target_id, source_id):
            return None
        arrow = Arrow(self.next_arrow_id, source_id, source_port, target_id, target_port)
        if source.template_label == "Verzweigung":
            arrow.label = {"right": "Ja", "bottom": "Nein"}.get(source_port, "")
        # Liegt das Ziel weiter oben, wird ein Weg aussen herum vorbelegt; die
        # Knickpunkte lassen sich anschliessend am Raster verschieben.
        if target.y < source.y:
            arrow.waypoints = self._back_jump_waypoints(source, source_port, target, target_port)
        self.arrows[arrow.id] = arrow
        self.next_arrow_id += 1
        return arrow

    def _back_jump_waypoints(self, source: Node, source_port: str,
                             target: Node, target_port: str) -> List[Tuple[float, float]]:
        """Vorschlag fuer den Umweg eines Pfeils, der zu einem hoeher liegenden Block fuehrt."""
        if source_port != "bottom" or target_port != "top":
            return []
        lane = self.snap(max(source.x + source.width / 2, target.x + target.width / 2) + self.grid_size)
        below = self.snap(source.y + source.height / 2 + self.grid_size)
        above = self.snap(target.y - target.height / 2 - self.grid_size)
        return [(self.snap(source.x), below), (lane, below), (lane, above)]

    def _has_path(self, start_id: int, target_id: int) -> bool:
        seen = set()
        stack = [start_id]
        while stack:
            current = stack.pop()
            if current == target_id:
                return True
            if current in seen:
                continue
            seen.add(current)
            for arrow in self.arrows.values():
                if arrow.source_id == current:
                    stack.append(arrow.target_id)
        return False

    def _canvas_coords(self, event: tk.Event) -> Tuple[float, float]:
        return self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)

    def _on_grid_size_change(self) -> None:
        try:
            value = int(self.grid_size_var.get())
        except (tk.TclError, ValueError):
            return
        self.grid_size = max(5, min(200, value))
        for node in self.nodes.values():
            node.x = self.snap(node.x)
            node.y = self.snap(node.y)
        self._redraw()

    def snap(self, value: float) -> float:
        return round(value / self.grid_size) * self.grid_size

    def _overlaps_any(self, x: float, y: float, width: float, height: float, margin: float = 10) -> bool:
        x1, y1, x2, y2 = x - width / 2 - margin, y - height / 2 - margin, x + width / 2 + margin, y + height / 2 + margin
        for node in self.nodes.values():
            nx1, ny1, nx2, ny2 = node.bbox()
            if x1 < nx2 and x2 > nx1 and y1 < ny2 and y2 > ny1:
                return True
        return False

    def _find_free_spot(self, x: float, y: float, width: float, height: float) -> Tuple[float, float]:
        x, y = self.snap(x), self.snap(y)
        start_x = x
        row, col = 0, 0
        while self._overlaps_any(x, y, width, height):
            row += 1
            y += max(self.grid_size * 2, 80)
            if row % 8 == 0:
                col += 1
                row = 0
                x = self.snap(start_x + col * (width + self.grid_size * 2))
        return x, y

    def _hit_test_node(self, x: float, y: float) -> Optional[int]:
        for node in reversed(list(self.nodes.values())):
            x1, y1, x2, y2 = node.bbox()
            if x1 - SELECTION_MARGIN <= x <= x2 + SELECTION_MARGIN and y1 - SELECTION_MARGIN <= y <= y2 + SELECTION_MARGIN:
                return node.id
        return None

    def _nodes_in_rect(self, x0: float, y0: float, x1: float, y1: float) -> Set[int]:
        left, right = min(x0, x1), max(x0, x1)
        top, bottom = min(y0, y1), max(y0, y1)
        found: Set[int] = set()
        for node in self.nodes.values():
            nx1, ny1, nx2, ny2 = node.bbox()
            if left < nx2 and right > nx1 and top < ny2 and bottom > ny1:
                found.add(node.id)
        return found

    def _hit_test_port(self, node: Node, x: float, y: float) -> Optional[str]:
        ports = node.ports()
        for name in self._allowed_ports(node):
            px, py = ports[name]
            if math.hypot(px - x, py - y) <= 14:
                return name
        return None

    def _hit_test_arrow(self, x: float, y: float) -> Optional[int]:
        for arrow in reversed(list(self.arrows.values())):
            if self._distance_to_arrow(arrow, x, y) <= 8:
                return arrow.id
        return None

    def _distance_to_arrow(self, arrow: Arrow, x: float, y: float) -> float:
        route = self._arrow_route(arrow)
        if not route:
            return float("inf")
        best = float("inf")
        for (ax, ay), (bx, by) in zip(route, route[1:]):
            best = min(best, self._distance_to_segment(x, y, ax, ay, bx, by))
        return best

    def _distance_to_segment(self, px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
        dx = x2 - x1
        dy = y2 - y1
        if dx == 0 and dy == 0:
            return math.hypot(px - x1, py - y1)
        projection = ((px - x1) * dx + (py - y1) * dy) / (dx * dx + dy * dy)
        projection = max(0.0, min(1.0, projection))
        closest_x = x1 + projection * dx
        closest_y = y1 + projection * dy
        return math.hypot(px - closest_x, py - closest_y)

    def on_canvas_click(self, event: tk.Event) -> None:
        x, y = self._canvas_coords(event)
        shift = bool(event.state & 0x0001)

        # Knickpunkt des markierten Pfeils verschieben
        bend = self._hit_test_bend(x, y)
        if bend is not None:
            self.drag_bend = (self.selected_arrow_id, bend)
            self.drag_snapshot = self._serialize()
            self.drag_moved = False
            return

        # Breiten-Anfasser des markierten Blocks ziehen
        grip_id = self._hit_test_width_grip(x, y)
        if grip_id is not None:
            self.drag_width_node = grip_id
            self.drag_snapshot = self._serialize()
            self.drag_moved = False
            return

        if shift:
            arrow_id = self._hit_test_arrow(x, y)
            if arrow_id is not None:
                self._insert_bend_point(arrow_id, x, y)
                return
        node_id = self._hit_test_node(x, y)
        if node_id:
            self.selected_arrow_id = None
            node = self.nodes[node_id]
            port = self._hit_test_port(node, x, y)
            if port and not shift:
                self.selected_node_ids = {node_id}
                self.connection_source = (node_id, port)
                self._ensure_temp_arrow(node_id, port)
            else:
                if shift:
                    self.selected_node_ids ^= {node_id}
                elif node_id not in self.selected_node_ids:
                    self.selected_node_ids = {node_id}
                if node_id in self.selected_node_ids:
                    self.drag_node_id = node_id
                    self.drag_offset = (x - node.x, y - node.y)
                    self.drag_snapshot = self._serialize()
                    self.drag_moved = False
            self._redraw()
        else:
            if not shift:
                self.selected_node_ids = set()
            arrow_id = self._hit_test_arrow(x, y)
            self.connection_source = None
            # Zweiter Klick auf denselben Pfeil setzt einen Knickpunkt
            if arrow_id is not None and arrow_id == self.selected_arrow_id:
                self._insert_bend_point(arrow_id, x, y)
            self.selected_arrow_id = arrow_id
            if arrow_id is None:
                self.rubber_band = (x, y, x, y)
            self._redraw()

    def on_canvas_drag(self, event: tk.Event) -> None:
        x, y = self._canvas_coords(event)
        if self.drag_bend is not None:
            arrow_id, index = self.drag_bend
            arrow = self.arrows.get(arrow_id)
            if not arrow or index >= len(arrow.waypoints):
                self.drag_bend = None
                return
            nx, ny = self.snap(x), self.snap(y)
            if (nx, ny) != tuple(arrow.waypoints[index]):
                arrow.waypoints[index] = (nx, ny)
                self.drag_moved = True
            self._redraw()
        elif self.drag_width_node is not None:
            node = self.nodes.get(self.drag_width_node)
            if not node:
                self.drag_width_node = None
                return
            new_width = max(MIN_NODE_W, self.snap(2 * (x - node.x - GRIP)))
            if new_width != node.width:
                self.set_node_width(node, new_width)
                self.drag_moved = True
            self._redraw()
        elif self.drag_node_id and self.drag_node_id in self.nodes:
            node = self.nodes[self.drag_node_id]
            nx = self.snap(x - self.drag_offset[0])
            ny = self.snap(y - self.drag_offset[1])
            dx, dy = nx - node.x, ny - node.y
            if dx or dy:
                self.drag_moved = True
                for nid in self.selected_node_ids:
                    if nid in self.nodes:
                        self.nodes[nid].x += dx
                        self.nodes[nid].y += dy
                for arrow in self.arrows.values():
                    if self._arrow_in_selection(arrow):
                        arrow.waypoints = [(wx + dx, wy + dy) for wx, wy in arrow.waypoints]
            self._redraw()
        elif self.connection_source:
            self._update_temp_arrow(event)
        elif self.rubber_band:
            x0, y0, _, _ = self.rubber_band
            self.rubber_band = (x0, y0, x, y)
            self.selected_node_ids = self._nodes_in_rect(x0, y0, x, y)
            self._redraw()

    def on_canvas_release(self, event: tk.Event) -> None:
        if self.drag_bend is not None or self.drag_width_node is not None:
            if self.drag_moved and self.drag_snapshot is not None:
                self.undo_stack.append(self.drag_snapshot)
                if len(self.undo_stack) > 100:
                    self.undo_stack.pop(0)
                self.redo_stack.clear()
            self.drag_bend = None
            self.drag_width_node = None
            self.drag_snapshot = None
            self.drag_moved = False
            self._redraw()
            return
        if self.rubber_band:
            x0, y0, x1, y1 = self.rubber_band
            self.selected_node_ids = self._nodes_in_rect(x0, y0, x1, y1)
            self.rubber_band = None
            self._redraw()
        if self.drag_node_id:
            if self.drag_moved and self.drag_snapshot is not None:
                self.undo_stack.append(self.drag_snapshot)
                if len(self.undo_stack) > 100:
                    self.undo_stack.pop(0)
                self.redo_stack.clear()
            self.drag_node_id = None
            self.drag_snapshot = None
        if self.connection_source:
            x, y = self._canvas_coords(event)
            source_id, source_port = self.connection_source
            target_id = self._hit_test_node(x, y)
            if target_id and target_id != source_id:
                target = self.nodes[target_id]
                target_port = self._best_target_port(source_port, self.nodes[source_id], target, x, y)
                self._push_undo()
                created = self.add_arrow_between(source_id, source_port, target_id, target_port)
                if created is None:
                    self.undo_stack.pop()
                    if is_info(self.nodes[source_id]) or is_info(target):
                        messagebox.showwarning("Verbindung abgelehnt", "Ein Infofluss-Block wird nur mit dem Start-Block verbunden (Pfeil vom Infofluss nach rechts zum Start).")
                    else:
                        messagebox.showwarning("Verbindung abgelehnt", "Diese Verbindung würde die Flussrichtung verletzen oder einen Zyklus erzeugen.")
            self.connection_source = None
            self.temp_arrow_id = None
            self.temp_arrow_target = None
            self._redraw()
            if not target_id:
                self._offer_new_block(source_id, source_port, x, y, event)

    # ---- Pfeil ins Leere: neuen Block direkt anhaengen -------------------
    def _offer_new_block(self, source_id: int, source_port: str, x: float, y: float, event: tk.Event) -> None:
        """Der Verbinder wurde auf freier Flaeche losgelassen: Blockauswahl
        oeffnen und den gewaehlten Block dort anlegen, wo der Pfeil endet."""
        source = self.nodes.get(source_id)
        if not source or is_info(source) or source_port == "top":
            return
        px, py = source.ports()[source_port]
        if math.hypot(x - px, y - py) < NEW_BLOCK_MIN_DRAG:
            return

        self.pending_connection = (source_id, source_port, (x, y))
        self._redraw()

        def clear_pending(_event=None) -> None:
            if self.pending_connection is not None:
                self.pending_connection = None
                self._redraw()

        if getattr(self, "_context_menu", None) is not None:
            self._context_menu.destroy()
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label="Neuer Block", state="disabled")
        menu.add_separator()
        for label, kind, image_rel in NODE_TYPES:
            if label in ("Start", INFO_LABEL):
                continue
            menu.add_command(
                label=label, image=self._block_swatch(label), compound="left",
                command=lambda l=label, k=kind, r=image_rel: self._append_block(source_id, source_port, l, k, r, x, y))
        self._context_menu = menu
        # Unter X11 kehrt tk_popup sofort zurueck; dort raeumt <Unmap> auf.
        menu.bind("<Unmap>", clear_pending)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        if self.tk.call("tk", "windowingsystem") != "x11":
            # macOS/Windows: tk_popup blockiert, bis das Menue zu ist
            self.after_idle(clear_pending)

    def _block_swatch(self, label: str) -> tk.PhotoImage:
        """Kleines Farbfeld eines Blocktyps fuer die Blockauswahl (zwischengespeichert)."""
        cache = self._swatch_cache
        if label not in cache:
            fill, border = NODE_STYLE.get(label, DEFAULT_STYLE)
            img = tk.PhotoImage(width=14, height=14)
            img.put(border, to=(0, 0, 14, 14))
            img.put(fill, to=(2, 2, 12, 12))
            cache[label] = img
        return cache[label]

    def _append_block(self, source_id: int, source_port: str, label: str, kind: str, image_rel: str, x: float, y: float) -> None:
        self.pending_connection = None
        source = self.nodes.get(source_id)
        if not source:
            self._redraw()
            return
        # Nach unten gezogen und kaum seitlich versetzt: genau unter die Quelle setzen
        if source_port == "bottom" and abs(x - source.x) < source.width / 2:
            x = source.x
        self._push_undo()
        node = self.add_node(label, kind, label, x, y, image_rel=image_rel)
        # Der Pfeil endet oben am neuen Block; der Block selbst zaehlt bei der
        # Platzsuche nicht als Hindernis.
        del self.nodes[node.id]
        node.x, node.y = self._find_free_spot(x, y + node.height / 2, node.width, node.height)
        self.nodes[node.id] = node
        if self.add_arrow_between(source_id, source_port, node.id, "top") is None:
            self._remove_node(node.id)
            self.undo_stack.pop()
            self._redraw()
            messagebox.showwarning("Verbindung abgelehnt", "Diese Verbindung würde die Flussrichtung verletzen oder einen Zyklus erzeugen.")
            return
        self.selected_node_ids = {node.id}
        self.selected_arrow_id = None
        self._redraw()

    # ---- Funktionen als Unter-PAP (Drill-in im selben Editor) ----------
    def _update_context_ui(self) -> None:
        if not hasattr(self, "breadcrumb"):
            return
        crumbs = " › ".join([c["title"] for c in self.context_stack] + [self.context_title])
        self.breadcrumb.set(crumbs)
        if self.context_stack:
            self.back_button.grid(row=0, column=0, padx=(8, 0), pady=4)
        else:
            self.back_button.grid_remove()

    def _create_function_scene(self) -> None:
        start = self.add_node("Start", "terminator", "Start", 360, 120, image_rel="")
        stop = self.add_node("Stop", "terminator", "Stop", 360, 320, image_rel="")
        self.add_arrow_between(start.id, "bottom", stop.id, "top")

    def open_function(self, node: Node) -> None:
        self.context_stack.append({
            "nodes": self.nodes, "arrows": self.arrows,
            "next_node_id": self.next_node_id, "next_arrow_id": self.next_arrow_id,
            "node": node, "title": self.context_title,
        })
        self.nodes = {}
        self.arrows = {}
        self.next_node_id = 1
        self.next_arrow_id = 1
        if node.subdiagram:
            try:
                self._load_payload(json.loads(node.subdiagram))
            except (ValueError, TypeError):
                pass
        if not self.nodes:
            self._create_function_scene()
        self.context_title = f"Funktion: {node.label or 'unbenannt'}"
        self.selected_node_ids = set()
        self.selected_arrow_id = None
        self.undo_stack.clear()
        self.redo_stack.clear()
        self._update_context_ui()
        self._redraw()

    def close_function(self, event: Optional[tk.Event] = None) -> str:
        if not self.context_stack:
            return "break"
        parent = self.context_stack.pop()
        parent["node"].subdiagram = json.dumps(self._state_payload(), ensure_ascii=False)
        self.nodes = parent["nodes"]
        self.arrows = parent["arrows"]
        self.next_node_id = parent["next_node_id"]
        self.next_arrow_id = parent["next_arrow_id"]
        self.context_title = parent["title"]
        self.selected_node_ids = set()
        self.selected_arrow_id = None
        self.undo_stack.clear()
        self.redo_stack.clear()
        self._update_context_ui()
        self._redraw()
        return "break"

    def _return_to_root(self) -> None:
        while self.context_stack:
            self.close_function()

    def on_canvas_double_click(self, event: tk.Event) -> None:
        x, y = self._canvas_coords(event)

        # Doppelklick auf einen Knickpunkt entfernt ihn
        bend = self._hit_test_bend(x, y)
        if bend is not None:
            self._remove_bend_point(self.selected_arrow_id, bend)
            return

        # Der erste Klick eines Doppelklicks auf einen markierten Pfeil hat
        # gerade einen Knickpunkt gesetzt – der war nicht gemeint.
        if (self.last_bend is not None and time.monotonic() - self.last_bend[2] < 0.6
                and self._hit_test_arrow(x, y) == self.last_bend[0]):
            arrow_id, index, _ = self.last_bend
            arrow = self.arrows.get(arrow_id)
            if arrow and index < len(arrow.waypoints):
                arrow.waypoints.pop(index)
                if self.undo_stack:
                    self.undo_stack.pop()
            self.last_bend = None

        node_id = self._hit_test_node(x, y)
        if node_id:
            node = self.nodes[node_id]
            if shape_of(node) in UNLABELED_SHAPES:
                return
            if is_info(node):
                self.open_ibd(node)
                return
            self._edit_label(node)
            return
        arrow_id = self._hit_test_arrow(x, y)
        if arrow_id is not None:
            arrow = self.arrows[arrow_id]
            new_label = simpledialog.askstring("Verbindung beschriften", "Beschriftung der Verbindung:", initialvalue=arrow.label, parent=self)
            if new_label is not None:
                self._push_undo()
                arrow.label = new_label.strip()
                self._redraw()

    def _edit_label(self, node: Node) -> None:
        new_label = self._ask_multiline("Symbol bearbeiten", "Inhalt des Symbols:", node.label)
        if new_label is not None:
            self._push_undo()
            node.label = new_label.strip() or node.label
            self._fit_node_size(node)
            self._redraw()

    def _ask_multiline(self, title: str, prompt: str, initial: str) -> Optional[str]:
        """Mehrzeiliger Eingabedialog.

        Enter schliesst den Dialog, Strg/Cmd+Enter bzw. Shift+Enter fuegen einen
        Zeilenumbruch in den Blocktext ein."""
        dialog = tk.Toplevel(self)
        dialog.title(title)
        dialog.transient(self)
        dialog.resizable(False, False)
        result: Dict[str, Optional[str]] = {"value": None}

        tk.Label(dialog, text=prompt, anchor="w", font=("Helvetica", 11)).pack(fill="x", padx=14, pady=(14, 6))
        text = tk.Text(dialog, width=46, height=4, font=("Helvetica", 12), wrap="word",
                       relief="solid", borderwidth=1, highlightthickness=0)
        text.pack(fill="both", expand=True, padx=14)
        text.insert("1.0", initial or "")
        tk.Label(dialog, text="Strg/⌘+Enter oder Shift+Enter = Zeilenumbruch · Enter = OK",
                 fg="#64748b", font=("Helvetica", 9)).pack(anchor="w", padx=14, pady=(6, 0))

        def confirm(event: Optional[tk.Event] = None) -> str:
            result["value"] = text.get("1.0", "end-1c")
            dialog.destroy()
            return "break"

        def cancel(event: Optional[tk.Event] = None) -> str:
            dialog.destroy()
            return "break"

        def newline(event: Optional[tk.Event] = None) -> str:
            text.insert("insert", "\n")
            return "break"

        buttons = tk.Frame(dialog)
        buttons.pack(fill="x", padx=14, pady=12)
        ttk.Button(buttons, text="OK", command=confirm).pack(side="right")
        ttk.Button(buttons, text="Abbrechen", command=cancel).pack(side="right", padx=(0, 6))

        for seq in ("<Control-Return>", "<Command-Return>", "<Shift-Return>"):
            text.bind(seq, newline)
        text.bind("<Return>", confirm)          # muss nach den Kombinationen kommen
        dialog.bind("<Escape>", cancel)
        dialog.protocol("WM_DELETE_WINDOW", cancel)

        text.focus_set()
        text.mark_set("insert", "end-1c")
        dialog.grab_set()
        self.wait_window(dialog)
        return result["value"]

    def on_canvas_right_click(self, event: tk.Event) -> None:
        x, y = self._canvas_coords(event)
        bend = self._hit_test_bend(x, y)
        if bend is not None:
            self._remove_bend_point(self.selected_arrow_id, bend)
            return
        node_id = self._hit_test_node(x, y)
        if node_id:
            node = self.nodes[node_id]
            if node.template_label == "Funktion":
                self._show_function_menu(node, event)
                return
            if is_info(node):
                self._show_info_menu(node, event)
                return
            self.delete_node(node_id)
            return
        arrow_id = self._hit_test_arrow(x, y)
        if arrow_id is not None:
            self._edit_arrow_waypoints(arrow_id, x, y)

    def _show_function_menu(self, node: Node, event: tk.Event) -> None:
        """Kontextmenue eines Funktionsblocks.

        Der Doppelklick bearbeitet wie bei allen anderen Bloecken den Text,
        deshalb fuehrt nur noch dieses Menue in den Unterablaufplan."""
        self.selected_node_ids = {node.id}
        self.selected_arrow_id = None
        self._redraw()

        if getattr(self, "_context_menu", None) is not None:
            self._context_menu.destroy()
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label="Funktion öffnen …", command=lambda: self.open_function(node))
        menu.add_separator()
        menu.add_command(label="Löschen", command=lambda: self.delete_node(node.id))
        self._context_menu = menu
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _show_info_menu(self, node: Node, event: tk.Event) -> None:
        """Kontextmenue eines Infofluss-Blocks (Doppelklick oeffnet direkt den IBD-Editor)."""
        self.selected_node_ids = {node.id}
        self.selected_arrow_id = None
        self._redraw()

        if getattr(self, "_context_menu", None) is not None:
            self._context_menu.destroy()
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label="Informationsfluss öffnen …", command=lambda: self.open_ibd(node))
        menu.add_command(label="Text ändern …", command=lambda: self._edit_label(node))
        menu.add_separator()
        menu.add_command(label="Löschen", command=lambda: self.delete_node(node.id))
        self._context_menu = menu
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    # ---- Informationsfluss (IBD-Editor im Browser) ----------------------
    def open_ibd(self, node: Node) -> None:
        if self._ibd_dialog is not None and self._ibd_dialog.winfo_exists():
            self._ibd_dialog.lift()
            return
        try:
            if self._ibd_bridge is None:
                self._ibd_bridge = IbdBridge()
        except OSError as err:
            messagebox.showerror("Informationsfluss", f"Der IBD-Editor konnte nicht gestartet werden:\n{err}")
            return
        bridge = self._ibd_bridge
        stem = os.path.splitext(os.path.basename(self.current_file))[0] if self.current_file else "diagramm"
        token = bridge.open_session(node.ibd, f"{stem}_ibd")
        url = bridge.url(token)
        nodes_ref, node_id = self.nodes, node.id

        dialog = tk.Toplevel(self)
        dialog.title("Informationsfluss")
        dialog.transient(self)
        dialog.resizable(False, False)
        self._ibd_dialog = dialog
        tk.Label(dialog, text="Der Informationsfluss ist im Browser geöffnet.", font=("Helvetica", 13, "bold"),
                 anchor="w").pack(fill="x", padx=16, pady=(16, 4))
        tk.Label(dialog, text="Dort mit „In Projekt übernehmen“ in den PAP übernehmen\n"
                              "oder mit „Schließen“ ohne Änderung beenden.",
                 justify="left", anchor="w", font=("Helvetica", 11)).pack(fill="x", padx=16)
        link = tk.Entry(dialog, width=52, font=("Helvetica", 10), relief="flat", readonlybackground="#f1f5f9")
        link.insert(0, url)
        link.configure(state="readonly")
        link.pack(fill="x", padx=16, pady=(10, 0))

        def finish(event: Optional[tk.Event] = None) -> str:
            bridge.close_session(token)
            if dialog.winfo_exists():
                dialog.destroy()
            self._ibd_dialog = None
            return "break"

        def poll() -> None:
            if not dialog.winfo_exists():
                return
            for action, data in bridge.take_events(token):
                if action == "save" and data:
                    self._apply_ibd(nodes_ref, node_id, data)
                finish()
                return
            dialog.after(250, poll)

        buttons = tk.Frame(dialog)
        buttons.pack(fill="x", padx=16, pady=14)
        ttk.Button(buttons, text="Abbrechen", command=finish).pack(side="right")
        ttk.Button(buttons, text="Im Browser erneut öffnen",
                   command=lambda: webbrowser.open(url)).pack(side="right", padx=(0, 6))
        dialog.protocol("WM_DELETE_WINDOW", finish)
        dialog.bind("<Escape>", finish)
        try:
            dialog.grab_set()      # PAP sperren, bis der IBD-Editor fertig ist
        except tk.TclError:
            pass
        webbrowser.open(url)
        poll()

    def _apply_ibd(self, nodes_ref: Dict[int, Node], node_id: int, data: dict) -> None:
        """Ergebnis des IBD-Editors am Infofluss-Block speichern."""
        node = self.nodes.get(node_id)
        if nodes_ref is not self.nodes or not is_info(node):
            messagebox.showwarning("Informationsfluss", "Der Infofluss-Block ist nicht mehr vorhanden – "
                                                        "der Informationsfluss wurde nicht übernommen.")
            return
        svg, png = data.get("svg"), data.get("png")
        self._push_undo()
        node.ibd = data["diagram"]
        node.ibd_svg = svg if isinstance(svg, str) else ""
        node.ibd_png = png if isinstance(png, str) and png.startswith("data:image/png;base64,") else ""
        self._redraw()
        self._flash_status("✓ Informationsfluss übernommen")

    def _write_ibd_images(self, path: str, fmt: str) -> None:
        """Zu jedem Infofluss der aktuellen Ebene das IBD als eigene Bilddatei neben path."""
        infos = [n for n in self.nodes.values() if is_info(n) and (n.ibd_png if fmt != "svg" else n.ibd_svg)]
        failed = []
        for i, node in enumerate(infos):
            target = ibd_path(path, i, len(infos), ".svg" if fmt == "svg" else os.path.splitext(path)[1] or f".{fmt}")
            try:
                if fmt == "svg":
                    with open(target, "w", encoding="utf-8") as handle:
                        handle.write(node.ibd_svg)
                    continue
                image = Image.open(io.BytesIO(base64.b64decode(node.ibd_png.split(",", 1)[1])))
                if fmt == "jpeg":
                    flat = Image.new("RGB", image.size, (255, 255, 255))
                    image = image.convert("RGBA")
                    flat.paste(image, mask=image.getchannel("A"))
                    flat.save(target, quality=95)
                else:
                    image.save(target)
            except (OSError, ValueError, IndexError) as err:
                failed.append(f"{os.path.basename(target)}: {err}")
        if failed:
            messagebox.showerror("Informationsfluss", "Bild des Informationsflusses nicht gespeichert:\n" + "\n".join(failed))

    def on_canvas_motion(self, event: tk.Event) -> None:
        if self.connection_source:
            self._update_temp_arrow(event)

    def _ensure_temp_arrow(self, node_id: int, port: str) -> None:
        self.temp_arrow_id = -1
        self.temp_arrow_target = self.nodes[node_id].ports()[port]
        self._redraw()

    def _update_temp_arrow(self, event: tk.Event) -> None:
        if not self.connection_source:
            return
        x, y = self._canvas_coords(event)
        self.temp_arrow_target = (x, y)
        self._redraw()

    def _best_target_port(self, source_port: str, source: Node, target: Node,
                          x: Optional[float] = None, y: Optional[float] = None) -> str:
        """Ziel-Anschluss fuer einen neuen Pfeil. Verzweigung auf/zu lassen sich
        auch von rechts erreichen (rechter Zweig, auch ein leerer Zweig direkt aus
        der Raute). Reihenfolge: Anschluss unter dem Zeiger → Pfeil kommt aus
        einem seitlichen Anschluss → Quelle liegt rechts vom Ziel → oben belegt.
        Identisch zu bestTgtPort() in web/static/pap.js."""
        if is_info(source):
            return "left"
        if shape_of(target) not in ("diamond", "connector"):
            return "top"
        occupied = self._occupied_ports()

        def free(port: str) -> bool:
            return (target.id, port) not in occupied

        if x is not None and y is not None:
            # nur eindeutig: der kleine Verzweigung-zu-Kreis liegt sonst mit dem
            # Mittelpunkt gleich weit von beiden Anschluessen entfernt
            ports = target.ports()
            d_top = math.hypot(ports["top"][0] - x, ports["top"][1] - y)
            d_right = math.hypot(ports["right"][0] - x, ports["right"][1] - y)
            if d_right < 14 and d_right + 4 < d_top:
                return "right"
            if d_top < 14 and d_top + 4 < d_right:
                return "top"
        source_x = source.ports()[source_port][0]
        if source_port == "right" or source_x > target.x + target.width / 2 + 4:
            return "right" if free("right") or not free("top") else "top"
        return "right" if not free("top") and free("right") else "top"

    def _insert_bend_point(self, arrow_id: int, x: float, y: float) -> None:
        arrow = self.arrows.get(arrow_id)
        if not arrow:
            return
        index = self._bend_insert_index(arrow, x, y)
        self._push_undo()
        arrow.waypoints.insert(index, (self.snap(x), self.snap(y)))
        self.last_bend = (arrow_id, index, time.monotonic())
        self.selected_arrow_id = arrow_id
        self._redraw()

    def _bend_insert_index(self, arrow: Arrow, x: float, y: float) -> int:
        """An welcher Stelle der Knickpunkt-Liste liegt der angeklickte Abschnitt?"""
        route = self._arrow_route(arrow)
        if not route:
            return len(arrow.waypoints)
        best, segment = float("inf"), 0
        for i, ((ax, ay), (bx, by)) in enumerate(zip(route, route[1:])):
            distance = self._distance_to_segment(x, y, ax, ay, bx, by)
            if distance < best:
                best, segment = distance, i
        index, ri = 0, 0
        for k, (wx, wy) in enumerate(arrow.waypoints):
            while ri < len(route) and not (abs(route[ri][0] - wx) < 0.5 and abs(route[ri][1] - wy) < 0.5):
                ri += 1
            if ri > segment:
                break
            index, ri = k + 1, ri + 1
        return index

    def _remove_bend_point(self, arrow_id: int, index: int) -> None:
        arrow = self.arrows.get(arrow_id)
        if not arrow or index >= len(arrow.waypoints):
            return
        self._push_undo()
        arrow.waypoints.pop(index)
        self.last_bend = None
        self._redraw()

    def _hit_test_bend(self, x: float, y: float) -> Optional[int]:
        """Knickpunkt des markierten Pfeils treffen? -> Index oder None"""
        if self.selected_arrow_id is None:
            return None
        arrow = self.arrows.get(self.selected_arrow_id)
        if not arrow:
            return None
        for index in range(len(arrow.waypoints) - 1, -1, -1):
            wx, wy = arrow.waypoints[index]
            if math.hypot(wx - x, wy - y) <= BEND_RADIUS + 6:
                return index
        return None

    def _hit_test_width_grip(self, x: float, y: float) -> Optional[int]:
        """Breiten-Anfasser des einzeln markierten Blocks treffen?"""
        if len(self.selected_node_ids) != 1:
            return None
        node = self.nodes.get(next(iter(self.selected_node_ids)))
        if not node:
            return None
        if not _is_resizable(node):
            return None
        gx, gy = self._width_grip_pos(node)
        if abs(x - gx) <= GRIP + 4 and abs(y - gy) <= GRIP + 4:
            return node.id
        return None

    def _edit_arrow_waypoints(self, arrow_id: int, default_x: float, default_y: float) -> None:
        arrow = self.arrows.get(arrow_id)
        if not arrow:
            return
        editor = tk.Toplevel(self)
        editor.title("Pfeil bearbeiten")
        editor.transient(self)
        editor.grab_set()
        editor.geometry("320x260")
        tk.Label(editor, text="Knickpunkte", font=("Helvetica", 12, "bold")).pack(anchor="w", padx=12, pady=(12, 6))
        listbox = tk.Listbox(editor)
        listbox.pack(fill="both", expand=True, padx=12, pady=(0, 8))

        def refresh() -> None:
            listbox.delete(0, tk.END)
            for index, waypoint in enumerate(arrow.waypoints, start=1):
                listbox.insert(tk.END, f"{index}: {int(waypoint[0])}, {int(waypoint[1])}")

        def remove_selected() -> None:
            selection = listbox.curselection()
            if not selection:
                return
            arrow.waypoints.pop(selection[0])
            refresh()
            self._redraw()

        def add_here() -> None:
            arrow.waypoints.append((self.snap(default_x), self.snap(default_y)))
            refresh()
            self._redraw()

        button_bar = tk.Frame(editor)
        button_bar.pack(fill="x", padx=12, pady=(0, 12))
        tk.Button(button_bar, text="Punkt hinzufügen", command=add_here).pack(side="left", expand=True, fill="x", padx=(0, 6))
        tk.Button(button_bar, text="Punkt entfernen", command=remove_selected).pack(side="left", expand=True, fill="x")
        refresh()

    def on_global_drag(self, event: tk.Event) -> None:
        if not self.palette_drag_kind:
            return
        widget = self.winfo_containing(event.x_root, event.y_root)
        if widget is not self.canvas:
            return
        canvas_x = self.canvas.canvasx(event.x_root - self.canvas.winfo_rootx())
        canvas_y = self.canvas.canvasy(event.y_root - self.canvas.winfo_rooty())
        self.canvas.delete("drop_preview")
        self.canvas.create_rectangle(canvas_x - 60, canvas_y - 30, canvas_x + 60, canvas_y + 30, outline="#60a5fa", width=2, dash=(4, 3), tags=("drop_preview",))

    def on_global_release(self, event: tk.Event) -> None:
        if not self.palette_drag_kind:
            return
        widget = self.winfo_containing(event.x_root, event.y_root)
        if widget is self.canvas:
            canvas_x = self.canvas.canvasx(event.x_root - self.canvas.winfo_rootx())
            canvas_y = self.canvas.canvasy(event.y_root - self.canvas.winfo_rooty())
            width, height = self._image_size_for_rel(self.palette_drag_kind[2])
            x, y = self._find_free_spot(canvas_x, canvas_y, width, height)
            self._push_undo()
            node = self.add_node(self.palette_drag_kind[0], self.palette_drag_kind[1], self.palette_drag_kind[0], x, y, image_rel=self.palette_drag_kind[2])
            self.selected_node_ids = {node.id}
            self._redraw()
        self.palette_drag_kind = None
        self._clear_palette_preview()

    def _find_palette_item(self, x: float, y: float) -> Optional[Tuple[str, str, str]]:
        for x1, y1, x2, y2, data in getattr(self, "palette_items", []):
            if x1 <= x <= x2 and y1 <= y <= y2:
                return data
        return None

    def _palette_coords(self, event: tk.Event) -> Tuple[float, float]:
        return self.palette.canvasx(event.x), self.palette.canvasy(event.y)

    def on_palette_click(self, event: tk.Event) -> None:
        px, py = self._palette_coords(event)
        item = self._find_palette_item(px, py)
        if item:
            self.palette_drag_kind = item
            self._draw_palette_preview(px, py)

    def on_palette_drag(self, event: tk.Event) -> None:
        if self.palette_drag_kind:
            px, py = self._palette_coords(event)
            self._draw_palette_preview(px, py)

    def on_palette_release(self, event: tk.Event) -> None:
        self._clear_palette_preview()

    def on_palette_double_click(self, event: tk.Event) -> None:
        px, py = self._palette_coords(event)
        item = self._find_palette_item(px, py)
        if item:
            width, height = self._image_size_for_rel(item[2])
            visible_x = self.canvas.canvasx(self.canvas.winfo_width() / 2) or 500
            visible_y = self.canvas.canvasy(self.canvas.winfo_height() / 2) or 200
            x, y = self._find_free_spot(visible_x, visible_y, width, height)
            self._push_undo()
            node = self.add_node(item[0], item[1], item[0], x, y, image_rel=item[2])
            self.selected_node_ids = {node.id}
            self._redraw()

    def _draw_palette_preview(self, x: float, y: float) -> None:
        self._clear_palette_preview()
        self.palette_preview_id = self.palette.create_rectangle(x - 45, y - 20, x + 45, y + 20, outline="#93c5fd", width=2, dash=(4, 3))
        self.palette_preview_label_id = self.palette.create_text(x, y, text="Ziehe", fill="#bfdbfe", font=("Helvetica", 10, "bold"))

    def _clear_palette_preview(self) -> None:
        for item_id in [self.palette_preview_id, self.palette_preview_label_id]:
            if item_id:
                self.palette.delete(item_id)
        self.palette_preview_id = None
        self.palette_preview_label_id = None

    def _on_delete_key(self, event: tk.Event) -> Optional[str]:
        widget = self.focus_get()
        if widget is None or widget.winfo_toplevel() is not self:
            return None
        if isinstance(widget, (tk.Entry, tk.Text, tk.Spinbox, ttk.Entry, ttk.Spinbox, ttk.Combobox)):
            return None
        return self.delete_selected()

    def delete_selected(self, event: Optional[tk.Event] = None) -> str:
        if not self.selected_node_ids and self.selected_arrow_id is None:
            return "break"
        self._push_undo()
        for node_id in list(self.selected_node_ids):
            self._remove_node(node_id)
        self.selected_node_ids = set()
        if self.selected_arrow_id is not None:
            self.arrows.pop(self.selected_arrow_id, None)
            self.selected_arrow_id = None
        self._redraw()
        return "break"

    def select_all(self, event: Optional[tk.Event] = None) -> str:
        self.selected_node_ids = set(self.nodes.keys())
        self.selected_arrow_id = None
        self._redraw()
        return "break"

    def _remove_node(self, node_id: int) -> None:
        self.nodes.pop(node_id, None)
        for arrow_id in [aid for aid, a in self.arrows.items() if a.source_id == node_id or a.target_id == node_id]:
            self.arrows.pop(arrow_id, None)

    def delete_node(self, node_id: int) -> None:
        self._push_undo()
        self._remove_node(node_id)
        self.selected_node_ids.discard(node_id)
        self._redraw()

    def new_diagram(self) -> None:
        self._return_to_root()
        if not self._confirm_discard():
            return
        self.context_stack = []
        self.context_title = "Hauptprogramm"
        self.nodes = {}
        self.arrows = {}
        self.next_node_id = 1
        self.next_arrow_id = 1
        self.current_file = None
        self.selected_node_ids = set()
        self.selected_arrow_id = None
        self.undo_stack.clear()
        self.redo_stack.clear()
        self._update_context_ui()
        self._redraw()

    def _confirm_discard(self) -> bool:
        if not self.nodes and not self.arrows:
            return True
        return messagebox.askyesno("Änderungen verwerfen?", "Das aktuelle Diagramm wird überschrieben.")

    def save_diagram(self) -> None:
        self._return_to_root()   # gesamte Hierarchie inkl. Funktionen sichern
        if self.current_file is None:
            path = filedialog.asksaveasfilename(defaultextension=".json", filetypes=[("PAP Datei", "*.json")], title="Diagramm speichern")
            if not path:
                return
            self.current_file = path
        try:
            self._write_json(self.current_file)
            # Informationsfluesse zusaetzlich als eigene Datei – direkt im IBD-Editor ladbar
            infos = collect_ibds(self._state_payload()["nodes"])
            for i, item in enumerate(infos):
                with open(ibd_path(self.current_file, i, len(infos), ".json"), "w", encoding="utf-8") as handle:
                    json.dump(item["ibd"], handle, ensure_ascii=False, indent=2)
        except OSError as err:
            messagebox.showerror("Speichern fehlgeschlagen", str(err))
            return
        self._flash_status(f"✓ Gespeichert: {os.path.basename(self.current_file)}  ({time.strftime('%H:%M:%S')})")

    def load_diagram(self) -> None:
        path = filedialog.askopenfilename(filetypes=[("PAP Datei", "*.json")], title="Diagramm laden")
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, ValueError) as err:
            messagebox.showerror("Fehler beim Laden", str(err))
            return
        if is_ibd_file(payload):
            pap_name = re.sub(r"_ibd(_\d+)?\.json$", ".json", os.path.basename(path), flags=re.IGNORECASE)
            messagebox.showinfo("Datei des IBD-Editors", IBD_FILE_HINT % pap_name)
            return
        self._return_to_root()
        if not self._confirm_discard():
            return
        self.context_stack = []
        self.context_title = "Hauptprogramm"
        self._load_payload(payload)
        self.selected_node_ids = set()
        self.selected_arrow_id = None
        self.current_file = path
        self.undo_stack.clear()
        self.redo_stack.clear()
        self._update_context_ui()
        self._redraw()

    def _state_payload(self) -> dict:
        return {
            "nodes": [dict(node.__dict__) for node in self.nodes.values()],
            "arrows": [dict(arrow.__dict__) for arrow in self.arrows.values() if arrow.id != -1],
            "next_node_id": self.next_node_id,
            "next_arrow_id": self.next_arrow_id,
        }

    @staticmethod
    def _normalize_item(item: dict, mapping: Dict[str, str], allowed: Set[str]) -> dict:
        """Dateien der Web-Version nutzen camelCase-Schluessel – hier umschreiben
        und unbekannte Felder verwerfen, damit neue Felder abwaertskompatibel bleiben."""
        data = {mapping.get(key, key): value for key, value in item.items()}
        return {key: value for key, value in data.items() if key in allowed}

    NODE_KEY_MAP = {"imageRel": "image_rel", "templateLabel": "template_label",
                    "textAnchor": "text_anchor", "manualWidth": "manual_width",
                    "fontSize": "font_size", "ibdSvg": "ibd_svg", "ibdPng": "ibd_png"}
    ARROW_KEY_MAP = {"sourceId": "source_id", "sourcePort": "source_port",
                     "targetId": "target_id", "targetPort": "target_port"}

    @classmethod
    def _migrate_legacy_node(cls, item: dict) -> None:
        """Ältere Dateien: Baustein "Entscheidung" heißt jetzt "Verzweigung" (auch in Unterablaufplänen)."""
        for key in ("template_label", "templateLabel"):
            if item.get(key) == "Entscheidung":
                item[key] = "Verzweigung"
                if item.get("label") == "Entscheidung":
                    item["label"] = "Verzweigung"
        if item.get("subdiagram"):
            try:
                sub = json.loads(item["subdiagram"])
                for sub_item in sub.get("nodes", []):
                    cls._migrate_legacy_node(sub_item)
                item["subdiagram"] = json.dumps(sub, ensure_ascii=False)
            except (ValueError, TypeError, AttributeError):
                pass    # beschädigt: meldet R36

    def _load_payload(self, payload: dict) -> None:
        self.nodes.clear()
        self.arrows.clear()
        node_fields = set(Node.__dataclass_fields__)
        arrow_fields = set(Arrow.__dataclass_fields__)
        for item in payload.get("nodes", []):
            item = dict(item)
            self._migrate_legacy_node(item)
            node =Node(**self._normalize_item(item, self.NODE_KEY_MAP, node_fields))
            self.nodes[node.id] = node
        for item in payload.get("arrows", []):
            arrow = Arrow(**self._normalize_item(item, self.ARROW_KEY_MAP, arrow_fields))
            arrow.waypoints = [(float(wx), float(wy)) for wx, wy in arrow.waypoints]
            self.arrows[arrow.id] = arrow
        self.next_node_id = payload.get("next_node_id", max(self.nodes.keys(), default=0) + 1)
        self.next_arrow_id = payload.get("next_arrow_id", max(self.arrows.keys(), default=0) + 1)

    def _write_json(self, path: str) -> None:
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(self._state_payload(), handle, ensure_ascii=False, indent=2)

    def _read_json(self, path: str) -> None:
        with open(path, "r", encoding="utf-8") as handle:
            self._load_payload(json.load(handle))

    # ---- undo / redo ---------------------------------------------------
    def _serialize(self) -> str:
        return json.dumps(self._state_payload(), ensure_ascii=False)

    def _push_undo(self) -> None:
        self.undo_stack.append(self._serialize())
        if len(self.undo_stack) > 100:
            self.undo_stack.pop(0)
        self.redo_stack.clear()

    def _restore(self, snapshot: str) -> None:
        self._load_payload(json.loads(snapshot))
        self.selected_node_ids = {nid for nid in self.selected_node_ids if nid in self.nodes}
        self.selected_arrow_id = None
        self._redraw()

    def undo(self, event: Optional[tk.Event] = None) -> str:
        if not self.undo_stack:
            self.status.set("Nichts zum Rückgängigmachen")
            return "break"
        self.redo_stack.append(self._serialize())
        self._restore(self.undo_stack.pop())
        return "break"

    def redo(self, event: Optional[tk.Event] = None) -> str:
        if not self.redo_stack:
            return "break"
        self.undo_stack.append(self._serialize())
        self._restore(self.redo_stack.pop())
        return "break"

    # ---- copy / paste --------------------------------------------------
    def copy_selection(self, event: Optional[tk.Event] = None) -> str:
        if not self.selected_node_ids:
            return "break"
        ids = self.selected_node_ids
        payload = {
            "pap_clipboard": True,
            "nodes": [dict(self.nodes[nid].__dict__) for nid in ids if nid in self.nodes],
            "arrows": [dict(a.__dict__) for a in self.arrows.values()
                       if a.source_id in ids and a.target_id in ids],
        }
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        self.clipboard_clear()
        self.clipboard_append(text)
        self.status.set(f"{len(payload['nodes'])} Baustein(e) kopiert")
        return "break"

    def paste_selection(self, event: Optional[tk.Event] = None) -> str:
        try:
            text = self.clipboard_get()
            payload = json.loads(text)
        except (tk.TclError, ValueError):
            return "break"
        if not isinstance(payload, dict) or not payload.get("nodes"):
            return "break"
        self._push_undo()
        offset = self.grid_size if self.grid_size else 40
        id_map: Dict[int, int] = {}
        new_ids: Set[int] = set()
        for item in payload.get("nodes", []):
            item = dict(item)
            old_id = item.get("id")
            item["id"] = self.next_node_id
            item["x"] = self.snap(item.get("x", 0) + offset)
            item["y"] = self.snap(item.get("y", 0) + offset)
            try:
                node = Node(**item)
            except TypeError:
                continue
            self.nodes[node.id] = node
            id_map[old_id] = node.id
            new_ids.add(node.id)
            self.next_node_id += 1
        for item in payload.get("arrows", []):
            item = dict(item)
            src = id_map.get(item.get("source_id"))
            tgt = id_map.get(item.get("target_id"))
            if src is None or tgt is None:
                continue
            item["id"] = self.next_arrow_id
            item["source_id"] = src
            item["target_id"] = tgt
            item["waypoints"] = [(self.snap(wx + offset), self.snap(wy + offset)) for wx, wy in item.get("waypoints", [])]
            try:
                arrow = Arrow(**item)
            except TypeError:
                continue
            self.arrows[arrow.id] = arrow
            self.next_arrow_id += 1
        if new_ids:
            self.selected_node_ids = new_ids
            self.selected_arrow_id = None
            self.status.set(f"{len(new_ids)} Baustein(e) eingefügt")
            self._redraw()
        return "break"

    def check_diagram(self) -> None:
        findings = evaluate_chart(self.nodes, self.arrows)

        # betroffene Blöcke/Pfeile zur Orientierung markieren
        self.selected_node_ids = {nid for f in findings for nid in f.node_ids if nid in self.nodes}
        arrow_hits = [aid for f in findings for aid in f.arrow_ids if aid in self.arrows]
        self.selected_arrow_id = arrow_hits[0] if arrow_hits else None
        self._redraw()

        if not findings:
            messagebox.showinfo("Plausibilitätsprüfung", "Keine Probleme gefunden. Der Algorithmus scheint plausibel.")
            return

        errors = [f for f in findings if f.severity == "error"]
        warnings = [f for f in findings if f.severity == "warning"]

        def fmt(f: Finding) -> str:
            return f"[{f.rule}] {f.message}"

        parts = []
        if errors:
            parts.append(f"Fehler ({len(errors)}):\n" + "\n".join(f"- {fmt(f)}" for f in errors))
        if warnings:
            parts.append(f"Hinweise ({len(warnings)}):\n" + "\n".join(f"- {fmt(f)}" for f in warnings))
        body = "\n\n".join(parts)
        if errors:
            messagebox.showwarning("Plausibilitätsprüfung", body)
        else:
            messagebox.showinfo("Plausibilitätsprüfung", body)

    def export_png(self) -> None:
        self._export_image("png")

    def export_jpg(self) -> None:
        self._export_image("jpeg")

    def _export_image(self, fmt: str) -> None:
        if Image is None:
            messagebox.showerror("Pillow fehlt", "Für den Export wird das Paket pillow benötigt.")
            return
        path = filedialog.asksaveasfilename(
            defaultextension=f".{fmt if fmt != 'jpeg' else 'jpg'}",
            filetypes=[("Bild", "*.png *.jpg *.jpeg")],
            title="Diagramm exportieren",
        )
        if not path:
            return
        image = self.render_to_image()
        if fmt == "jpeg":
            image = image.convert("RGB")
            image.save(path, quality=95)
        else:
            image.save(path)
        self._write_ibd_images(path, fmt)

    # ---- SVG (Vektor) für Affinity & Co. -------------------------------
    def copy_svg(self, event: Optional[tk.Event] = None) -> str:
        ids = self.selected_node_ids or set(self.nodes.keys())
        svg = self.render_to_svg(ids)
        if not svg:
            self.status.set("Nichts zum Kopieren")
            return "break"
        self.clipboard_clear()
        self.clipboard_append(svg)
        self.status.set(f"{len(ids)} Baustein(e) als SVG kopiert")
        return "break"

    def export_svg(self) -> None:
        svg = self.render_all_svg()
        if not svg:
            return
        path = filedialog.asksaveasfilename(defaultextension=".svg", filetypes=[("SVG", "*.svg")], title="Als SVG exportieren")
        if not path:
            return
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(svg)
        self._write_ibd_images(path, "svg")
        self._update_status()

    SVG_HEAD = ('<defs><marker id="arrow" markerWidth="10" markerHeight="8" refX="8" refY="3" '
                'orient="auto" markerUnits="strokeWidth"><path d="M0,0 L8,3 L0,6 z" fill="#111111"/></marker></defs>')

    def _svg_parts(self, nodes: List[Node], arrows: List[Arrow], dx: float, dy: float) -> List[str]:
        """SVG-Elemente der aktuellen Ebene, um (dx, dy) verschoben."""
        def tx(v: float) -> float:
            return round(v + dx, 1)

        def ty(v: float) -> float:
            return round(v + dy, 1)

        def poly(flat: List[float]) -> str:
            return " ".join(f"{tx(flat[i])},{ty(flat[i + 1])}" for i in range(0, len(flat), 2))

        out: List[str] = []
        for a in arrows:
            route = self._arrow_route(a)
            if not route:
                continue
            pts = " ".join(f"{tx(x)},{ty(y)}" for x, y in route)
            out.append(f'<polyline points="{pts}" fill="none" stroke="#111111" stroke-width="2" marker-end="url(#arrow)"/>')
            if a.label:
                mx, my = self._arrow_label_pos(route, a)
                out.append(f'<text x="{tx(mx) + 4}" y="{ty(my) - 4}" font-family="Helvetica" font-size="12" fill="#111111">{escape(a.label)}</text>')
        for node in nodes:
            out.append(self._svg_node(node, tx, ty, poly))
        return out

    def render_to_svg(self, node_ids: Set[int]) -> Optional[str]:
        """SVG einer Auswahl der aktuellen Ebene (fuer "Als SVG kopieren")."""
        nodes = [self.nodes[i] for i in node_ids if i in self.nodes]
        if not nodes:
            return None
        arrows = [a for a in self.arrows.values() if a.source_id in node_ids and a.target_id in node_ids]
        xs = [n.x - n.width / 2 for n in nodes] + [n.x + n.width / 2 for n in nodes]
        ys = [n.y - n.height / 2 for n in nodes] + [n.y + n.height / 2 for n in nodes]
        for a in arrows:
            route = self._arrow_route(a)
            if route:
                xs += [p[0] for p in route]
                ys += [p[1] for p in route]
        pad = 24
        minx, miny = min(xs) - pad, min(ys) - pad
        w, h = max(xs) - minx + pad, max(ys) - miny + pad
        out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w:.0f}" height="{h:.0f}" viewBox="0 0 {w:.0f} {h:.0f}">',
               self.SVG_HEAD]
        out += self._svg_parts(nodes, arrows, -minx, -miny)
        out.append("</svg>")
        return "\n".join(out)

    def render_all_svg(self) -> Optional[str]:
        """SVG des kompletten PAP: Hauptprogramm und alle Funktionen nebeneinander."""
        sections = self._export_sections()
        if not sections:
            return None
        title_font = tkfont.Font(family="Helvetica", size=TITLE_SIZE, weight="bold")
        width, height, titled = self._layout_sections(sections, title_font.measure)
        w, h = math.ceil(width), math.ceil(height)
        out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">', self.SVG_HEAD]
        for i, sec in enumerate(sections):
            if titled:
                if i:
                    out.append(f'<line x1="{sec["ox"]:.1f}" y1="16" x2="{sec["ox"]:.1f}" y2="{height - 16:.1f}" '
                               f'stroke="{DIVIDER_COLOR}" stroke-width="1"/>')
                out.append(f'<text x="{sec["ox"] + sec["w"] / 2:.1f}" y="{TITLE_H / 2 + 8:.1f}" font-family="Helvetica" '
                           f'font-size="{TITLE_SIZE}" font-weight="bold" text-anchor="middle" dominant-baseline="central" '
                           f'fill="{TEXT_COLOR}">{escape(sec["title"])}</text>')
            with self._scene(sec):
                out += self._svg_parts(list(self.nodes.values()), list(self.arrows.values()), sec["dx"], sec["dy"])
        out.append("</svg>")
        return "\n".join(out)

    # ---- Gesamtbild: Hauptprogramm + alle Funktionen ---------------------
    def _root_payload(self) -> dict:
        """Hauptprogramm als Datensatz, auch wenn gerade eine Funktion geoeffnet ist (aendert nichts am Zustand)."""
        payload = self._state_payload()
        for frame in reversed(self.context_stack):
            sub = json.dumps(payload, ensure_ascii=False)
            nodes = []
            for node in frame["nodes"].values():
                item = dict(node.__dict__)
                if node.id == frame["node"].id:
                    item["subdiagram"] = sub
                nodes.append(item)
            payload = {"nodes": nodes,
                       "arrows": [dict(a.__dict__) for a in frame["arrows"].values() if a.id != -1]}
        return payload

    def _scene_of(self, payload: dict) -> Tuple[Dict[int, Node], Dict[int, Arrow]]:
        """Datensatz in eigene Node/Arrow-Objekte umwandeln, ohne die geoeffnete Ebene anzutasten."""
        saved = (self.nodes, self.arrows, self.next_node_id, self.next_arrow_id)
        self.nodes, self.arrows = {}, {}
        try:
            self._load_payload(payload)
            return self.nodes, self.arrows
        finally:
            self.nodes, self.arrows, self.next_node_id, self.next_arrow_id = saved

    @contextlib.contextmanager
    def _scene(self, sec: dict):
        """Bausteine/Pfeile eines Abschnitts voruebergehend zur aktuellen Ebene machen
        (_arrow_route & Co. arbeiten auf self.nodes)."""
        saved = (self.nodes, self.arrows)
        self.nodes, self.arrows = sec["nodes"], sec["arrows"]
        try:
            yield
        finally:
            self.nodes, self.arrows = saved

    def _export_sections(self) -> List[dict]:
        """Alle Ablaufplaene zum Export: Hauptprogramm, dann die Funktionen (von oben nach unten)."""
        out: List[dict] = []
        seen: Set[Tuple[str, str]] = set()

        def walk(payload: dict, title: str) -> None:
            nodes, arrows = self._scene_of(payload)
            if not nodes:
                return
            out.append({"title": title, "nodes": nodes, "arrows": arrows})
            funcs = sorted((n for n in nodes.values() if n.template_label == "Funktion" and n.subdiagram),
                           key=lambda n: (n.y, n.x))
            for node in funcs:
                name = " ".join((node.label or "").split()) or "unbenannt"
                key = (name, node.subdiagram)    # gleiche Funktion mehrfach aufgerufen -> nur einmal
                if key in seen:
                    continue
                seen.add(key)
                try:
                    sub = json.loads(node.subdiagram)
                except (ValueError, TypeError):
                    continue    # beschaedigt: meldet R36
                walk(sub, f"Funktion: {name}")

        walk(self._root_payload(), "Hauptprogramm")
        return out

    def _scene_bounds(self) -> Tuple[float, float, float, float]:
        """Ausschnitt der aktuellen Ebene aus Bausteinen UND Pfeilverlaeufen – sonst werden
        Umbrueche nach rechts/links (ueber/unter den Bausteinen) abgeschnitten."""
        xs = [v for n in self.nodes.values() for v in (n.x - n.width / 2, n.x + n.width / 2)]
        ys = [v for n in self.nodes.values() for v in (n.y - n.height / 2, n.y + n.height / 2)]
        for arrow in self.arrows.values():
            route = self._arrow_route(arrow)
            if not route:
                continue
            xs += [p[0] for p in route]
            ys += [p[1] for p in route]
            if arrow.label:
                mx, my = self._arrow_label_pos(route, arrow)
                xs.append(mx + 4 + 8 * len(arrow.label))
                ys.append(my - 16)
        return (min(xs) - EXPORT_PAD, min(ys) - EXPORT_PAD, max(xs) + EXPORT_PAD, max(ys) + EXPORT_PAD)

    def _layout_sections(self, sections: List[dict], measure_title) -> Tuple[float, float, bool]:
        """Abschnitte nebeneinander anordnen. Jeder Abschnitt erhaelt
        ox/w (Spalte im Gesamtbild) und dx/dy (Verschiebung Welt -> Bild)."""
        titled = len(sections) > 1
        x = height = 0.0
        for sec in sections:
            with self._scene(sec):
                minx, miny, maxx, maxy = self._scene_bounds()
            bw, bh = maxx - minx, maxy - miny
            top = TITLE_H if titled else 0
            sec["w"] = max(bw, measure_title(sec["title"]) + 2 * EXPORT_PAD) if titled else bw
            sec["ox"] = x
            sec["dx"] = x + (sec["w"] - bw) / 2 - minx    # Ablaufplan mittig unter der Ueberschrift
            sec["dy"] = top - miny
            x += sec["w"]
            height = max(height, top + bh)
        return x, height, titled

    def _svg_node(self, node: Node, tx, ty, poly) -> str:
        fill, border = NODE_STYLE.get(node.template_label, DEFAULT_STYLE)
        shape = shape_of(node)
        w, h = node.width, node.height
        x1, y1 = tx(node.x - w / 2), ty(node.y - h / 2)
        cx, cy = tx(node.x), ty(node.y)
        s: List[str] = []
        if shape == "terminator":
            s.append(f'<rect x="{x1}" y="{y1}" width="{w:.0f}" height="{h:.0f}" rx="{h / 2:.0f}" ry="{h / 2:.0f}" fill="{fill}" stroke="{border}" stroke-width="2"/>')
        elif shape == "diamond":
            s.append(f'<polygon points="{poly(diamond_points(node.x, node.y, w, h))}" fill="{fill}" stroke="{border}" stroke-width="2"/>')
        elif shape == "hex":
            s.append(f'<polygon points="{poly(hex_points(node.x, node.y, w, h))}" fill="{fill}" stroke="{border}" stroke-width="2"/>')
        elif shape == "loop_start":
            s.append(f'<polygon points="{poly(loop_start_points(node.x, node.y, w, h))}" fill="{fill}" stroke="{border}" stroke-width="2"/>')
        elif shape == "loop_end":
            s.append(f'<polygon points="{poly(loop_end_points(node.x, node.y, w, h))}" fill="{fill}" stroke="{border}" stroke-width="2"/>')
        elif shape == "connector":
            d = min(w, h)
            s.append(f'<circle cx="{cx}" cy="{cy}" r="{d / 2:.0f}" fill="#f8fafc" stroke="{border}" stroke-width="2"/>')
        elif shape == "subroutine":
            s.append(f'<rect x="{x1}" y="{y1}" width="{w:.0f}" height="{h:.0f}" fill="{fill}" stroke="{border}" stroke-width="2"/>')
            s.append(f'<line x1="{x1 + 10}" y1="{y1}" x2="{x1 + 10}" y2="{y1 + h}" stroke="{border}" stroke-width="2"/>')
            s.append(f'<line x1="{x1 + w - 10}" y1="{y1}" x2="{x1 + w - 10}" y2="{y1 + h}" stroke="{border}" stroke-width="2"/>')
        else:
            s.append(f'<rect x="{x1}" y="{y1}" width="{w:.0f}" height="{h:.0f}" fill="{fill}" stroke="{border}" stroke-width="2"/>')
        if shape not in UNLABELED_SHAPES and node.label:
            lh = line_height(node)
            lines = wrap_lines(self._measurer(node), node.label, max(20, w - 18))
            start_y = cy - (len(lines) - 1) * lh / 2
            spans = "".join(
                f'<tspan x="{cx}" y="{start_y + i * lh:.1f}">{escape(line)}</tspan>'
                for i, line in enumerate(lines)
            )
            s.append(f'<text font-family="Helvetica" font-size="{node.font_size or FONT_SIZE}" font-weight="bold" '
                     f'text-anchor="middle" dominant-baseline="central" fill="{TEXT_COLOR}">{spans}</text>')
        return "\n".join(s)

    def render_to_image(self):
        """Bild des kompletten PAP: Hauptprogramm und alle Funktionen nebeneinander."""
        sections = self._export_sections()
        if not sections:
            return Image.new("RGBA", (1, 1), (248, 250, 252, 255))
        title_font = self._load_font(round(TITLE_SIZE * 15 / 11), bold=True)   # wie die Blocktexte etwas groesser
        measure = ImageDraw.Draw(Image.new("RGB", (1, 1)))

        def title_box(text: str) -> Tuple[float, float, float, float]:
            return measure.textbbox((0, 0), text, font=title_font)

        width, height, titled = self._layout_sections(sections, lambda t: title_box(t)[2] - title_box(t)[0])
        image = Image.new("RGBA", (max(1, math.ceil(width)), max(1, math.ceil(height))), (248, 250, 252, 255))
        draw = ImageDraw.Draw(image)
        fonts: Dict[int, object] = {}
        small_font = self._load_font(12)
        for i, sec in enumerate(sections):
            if titled:
                if i:
                    draw.line([sec["ox"], 16, sec["ox"], height - 16], fill=DIVIDER_COLOR, width=1)
                l, t, r, b = title_box(sec["title"])
                draw.text((sec["ox"] + sec["w"] / 2 - (l + r) / 2, TITLE_H / 2 + 8 - (t + b) / 2), sec["title"],
                          fill=TEXT_COLOR, font=title_font)
            with self._scene(sec):
                self._draw_scene_image(draw, -sec["dx"], -sec["dy"], fonts, small_font)
        return image

    def _draw_scene_image(self, draw, ox: float, oy: float, fonts: Dict[int, object], small_font) -> None:
        """Aktuelle Ebene ins Pillow-Bild zeichnen; (ox, oy) ist der Welt-Punkt fuer Bildpunkt (0, 0)."""
        routes = {}
        for arrow in self.arrows.values():
            route = self._arrow_route(arrow)
            if route:
                routes[arrow.id] = route

        def sh(coords):
            # flache Koordinatenliste [x, y, x, y, ...] in Bildkoordinaten verschieben
            return [c - (ox if i % 2 == 0 else oy) for i, c in enumerate(coords)]

        for arrow_id, route in routes.items():
            arrow = self.arrows[arrow_id]
            flat = sh([coord for point in route for coord in point])
            draw.line(flat, fill="#111111", width=3, joint="curve")
            self._draw_arrow_head(draw, flat[-4], flat[-3], flat[-2], flat[-1])
            if arrow.label:
                mx, my = self._arrow_label_pos(route, arrow)
                draw.text((mx - ox + 4, my - oy - 9), arrow.label, fill="#111111", font=small_font)
        for node in self.nodes.values():
            fill, border = NODE_STYLE.get(node.template_label, DEFAULT_STYLE)
            x1, y1, x2, y2 = sh(list(node.bbox()))
            cx, cy = node.x - ox, node.y - oy
            shape = shape_of(node)
            if shape == "terminator":
                draw.rounded_rectangle([x1, y1, x2, y2], radius=node.height / 2, fill=fill, outline=border, width=3)
            elif shape == "diamond":
                draw.polygon(diamond_points(cx, cy, node.width, node.height), fill=fill, outline=border, width=3)
            elif shape == "connector":
                d = min(node.width, node.height)
                draw.ellipse([cx - d / 2, cy - d / 2, cx + d / 2, cy + d / 2], fill="#f8fafc", outline=border, width=3)
            elif shape == "loop_start":
                draw.polygon(loop_start_points(cx, cy, node.width, node.height), fill=fill, outline=border, width=3)
            elif shape == "loop_end":
                draw.polygon(loop_end_points(cx, cy, node.width, node.height), fill=fill, outline=border, width=3)
            elif shape == "subroutine":
                draw.rectangle([x1, y1, x2, y2], fill=fill, outline=border, width=3)
                draw.line([x1 + 11, y1, x1 + 11, y2], fill=border, width=2)
                draw.line([x2 - 11, y1, x2 - 11, y2], fill=border, width=2)
            else:
                draw.rectangle([x1, y1, x2, y2], fill=fill, outline=border, width=3)
            if shape not in UNLABELED_SHAPES:
                # gleiche Zeilenaufteilung wie auf der Zeichenflaeche
                label = "\n".join(wrap_lines(self._measurer(node), node.label, max(20, node.width - 18)))
                size = round((node.font_size or FONT_SIZE) * 15 / 11)   # Export in hoeherer Aufloesung
                font = fonts.get(size) or fonts.setdefault(size, self._load_font(size))
                text_bbox = draw.multiline_textbbox((0, 0), label, font=font, align="center")
                tw = text_bbox[2] - text_bbox[0]
                th = text_bbox[3] - text_bbox[1]
                draw.multiline_text((cx - tw / 2, cy - th / 2), label, fill="#111111", font=font, align="center")

    def _draw_arrow_head(self, draw, x1, y1, x2, y2):
        angle = math.atan2(y2 - y1, x2 - x1)
        length = 12
        spread = 0.45
        p1 = (x2, y2)
        p2 = (x2 - length * math.cos(angle - spread), y2 - length * math.sin(angle - spread))
        p3 = (x2 - length * math.cos(angle + spread), y2 - length * math.sin(angle + spread))
        draw.polygon([p1, p2, p3], fill="#111111")

    def _load_font(self, size: int, bold: bool = False):
        if ImageFont is None:
            return None
        candidates = ["DejaVuSans.ttf", "/System/Library/Fonts/Supplemental/Arial Unicode.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf"]
        if bold:
            candidates = ["DejaVuSans-Bold.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
                          "C:/Windows/Fonts/arialbd.ttf", "arialbd.ttf"] + candidates
        for candidate in candidates:
            try:
                return ImageFont.truetype(candidate, size=size)
            except Exception:
                continue
        return ImageFont.load_default()


def main() -> None:
    app = PapEditor()
    app.mainloop()


if __name__ == "__main__":
    main()
