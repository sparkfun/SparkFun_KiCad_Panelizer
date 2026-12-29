"""
    SparkFun's version of:

        Simon John (@sej7278)'s version of:

            kicad-panelizer
            A simple script to create a v-scored panel of a KiCad board.
            Original author: Willem Hillier (@willemcvu)

            https://github.com/willemcvu/kicad-panelizer
        https://github.com/sej7278/kicad-panelizer
"""

import json
import math
import os
import shlex
import subprocess
import sys
from argparse import ArgumentParser
import pcbnew
import logging
from datetime import datetime
import wx

# sub folder for our resource files
_RESOURCE_DIRECTORY = os.path.join("..", "resource")

#https://stackoverflow.com/a/50914550
def resource_path(relative_path):
    """ Get absolute path to resource, works for dev and for PyInstaller """
    base_path = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base_path, _RESOURCE_DIRECTORY, relative_path)

def get_version(rel_path: str) -> str:
    try: 
        with open(resource_path(rel_path), encoding='utf-8') as fp:
            for line in fp.read().splitlines():
                if line.startswith("__version__"):
                    delim = '"' if '"' in line else "'"
                    return line.split(delim)[1]
            raise RuntimeError("Unable to find version string.")
    except:
        raise RuntimeError("Unable to find _version.py.")

_APP_VERSION = get_version("_version.py")

# Two edges (or an edge and a v-score) closer than this are treated as touching
TOUCH_TOLERANCE = 10000 # nm (0.01mm)

def duplicate_item(item):
    """Duplicate a board item, without adding the copy to the parent group.

    KiCad 10.0.5 added a mandatory addToParentGroup argument to ZONE.Duplicate and FOOTPRINT.Duplicate.
    Based on KiKit v1.8.1 - thank you @yaqwsx
    """
    try:
        newItem = item.Duplicate()
    except TypeError:
        newItem = item.Duplicate(False)
    return pcbnew.Cast_to_BOARD_ITEM(newItem).Cast()

def merge_intervals(intervals):
    """Sort and merge a list of [low, high], joining any which touch"""
    merged = []
    for low, high in sorted(intervals):
        if merged and low <= merged[-1][1] + TOUCH_TOLERANCE:
            merged[-1][1] = max(merged[-1][1], high)
        else:
            merged.append([low, high])
    return merged

def intersect_intervals(a, b):
    """Return the parts which are common to two lists of merged intervals"""
    common = []
    for lowA, highA in a:
        for lowB, highB in b:
            low, high = max(lowA, lowB), min(highA, highB)
            if high - low > TOUCH_TOLERANCE:
                common.append([low, high])
    return sorted(common)

def subtract_intervals(low, high, holes):
    """Return what remains of low-high after removing the (merged) holes"""
    remaining = []
    for holeLow, holeHigh in holes:
        if holeHigh <= low or holeLow >= high:
            continue
        if holeLow - low > TOUCH_TOLERANCE:
            remaining.append([low, holeLow])
        low = max(low, holeHigh)
    if high - low > TOUCH_TOLERANCE:
        remaining.append([low, high])
    return remaining

class Strip():
    """The strip of panel, between two boards or a board and a rail, which contains a v-score.

    'across' is the direction across the strip (X for a vertical v-score, Y for horizontal).
    'along' is the direction of the v-score itself.
    The strip starts out empty. It becomes solid wherever there is a straight edge on both sides.
    """
    def __init__(self, vertical, low, high):
        self.vertical = vertical
        self.sides = (low, high)
        self.edges = ([], []) # The straight edges touching each side: [along, across, along, across], low along first
        self.solid = [] # Where the strip is solid
        self.uncut = [] # Where the edge cuts need to be removed: solid, plus any solid crossings
        self.joined = [] # The ends of 'solid' which are joined to a solid crossing

    def center(self):
        return (self.sides[0] + self.sides[1]) / 2

    def toStrip(self, point):
        """Convert (x, y) to (along, across)"""
        return (point[1], point[0]) if self.vertical else (point[0], point[1])

    toBoard = toStrip # The conversion is symmetrical

    def touchedSide(self, start, end):
        """Return 0 or 1 if the line touches the low or high side of the strip. None if it does not"""
        a, b = self.toStrip(start), self.toStrip(end)
        if abs(a[0] - b[0]) > TOUCH_TOLERANCE:
            for side in (0, 1):
                if abs(a[1] - self.sides[side]) <= TOUCH_TOLERANCE and abs(b[1] - self.sides[side]) <= TOUCH_TOLERANCE:
                    return side
        return None

    def addEdge(self, start, end):
        side = self.touchedSide(start, end)
        if side is not None:
            self.edges[side].append(sorted([self.toStrip(start), self.toStrip(end)]))

    def contact(self, side):
        return merge_intervals([[a[0], b[0]] for a, b in self.edges[side]])

    def findSolid(self):
        self.solid = intersect_intervals(self.contact(0), self.contact(1))

    @staticmethod
    def pointOnEdge(start, end, along):
        """Return the point at 'along'. Snap to the ends of the edge, so that the cuts always join up"""
        for point in (start, end):
            if abs(point[0] - along) <= TOUCH_TOLERANCE:
                return point
        across = start[1] + (end[1] - start[1]) * (along - start[0]) / (end[0] - start[0])
        return (int(along), int(round(across)))

    def bridges(self):
        """Return the short cuts which cross the strip (and the v-score) at each end of each solid part"""
        cuts = []
        for interval in self.solid:
            for along in interval:
                if along in self.joined:
                    continue
                cut = []
                for side in (0, 1):
                    # Find the edge which reaches (or is closest to) this end
                    edge = min(self.edges[side], key=lambda e: max(e[0][0] - along, along - e[1][0], 0))
                    cut.append(self.toBoard(self.pointOnEdge(edge[0], edge[1], along)))
                cuts.append(cut)
        return cuts

def join_crossings(strips):
    """Make the small squares where the strips cross solid - if they are surrounded by solid panel.

    Without this, every four-way junction of square-cornered boards would contain a tiny square hole.
    If the boards have rounded or chamfered corners, the crossing is left open. It becomes part of the
    hole formed by the corners of the boards.
    """
    def covers(contact, sides):
        return any(low <= sides[0] + TOUCH_TOLERANCE and high >= sides[1] - TOUCH_TOLERANCE for low, high in contact)

    def ends(strip, which, position):
        return [interval[which] for interval in strip.solid if abs(interval[which] - position) <= TOUCH_TOLERANCE]

    for strip in strips:
        strip.uncut = [list(interval) for interval in strip.solid]
    for v in [strip for strip in strips if strip.vertical]:
        for h in [strip for strip in strips if not strip.vertical]:
            above, below = ends(v, 1, h.sides[0]), ends(v, 0, h.sides[1])
            left, right = ends(h, 1, v.sides[0]), ends(h, 0, v.sides[1])
            if ((above or covers(h.contact(0), v.sides)) and (below or covers(h.contact(1), v.sides)) and
                (left or covers(v.contact(0), h.sides)) and (right or covers(v.contact(1), h.sides))):
                v.joined += above + below
                h.joined += left + right
                v.uncut.append(list(h.sides))
                h.uncut.append(list(v.sides))
    for strip in strips:
        strip.uncut = merge_intervals(strip.uncut)

def get_edge_shapes(board):
    """Return [shape, parent] for all of the Edge.Cuts shapes, including any inside footprints"""
    shapes = [[drawing, board] for drawing in board.GetDrawings()
              if isinstance(drawing, pcbnew.PCB_SHAPE) and drawing.GetLayer() == pcbnew.Edge_Cuts]
    for footprint in board.GetFootprints():
        for item in footprint.GraphicalItems():
            if item.GetLayer() == pcbnew.Edge_Cuts and hasattr(item, "GetShape"):
                shapes.append([item, footprint])
    return shapes

def get_edge_bounds(shapes):
    """Return left, top, right, bottom of the edge cuts, measured along the center of the lines"""
    bounds = []
    for shape, _ in shapes:
        box = shape.GetBoundingBox()
        halfWidth = max(shape.GetWidth(), 0) // 2 # The bounding box includes the line width
        bounds.append([box.GetLeft() + halfWidth, box.GetTop() + halfWidth,
                       box.GetRight() - halfWidth, box.GetBottom() - halfWidth])
    return (min(b[0] for b in bounds), min(b[1] for b in bounds),
            max(b[2] for b in bounds), max(b[3] for b in bounds))

def split_shape(shape):
    """Split a segment, rectangle or polygon into (start, end) lines and (start, mid, end) arcs.

    Returns an empty list for arcs, circles and curves since those can not lie along a v-score.
    """
    kind = shape.GetShape()
    if kind == pcbnew.SHAPE_T_SEGMENT:
        return [((shape.GetStart().x, shape.GetStart().y), (shape.GetEnd().x, shape.GetEnd().y))]
    if kind == pcbnew.SHAPE_T_RECT:
        x1, x2 = sorted([shape.GetStart().x, shape.GetEnd().x])
        y1, y2 = sorted([shape.GetStart().y, shape.GetEnd().y])
        r = shape.GetCornerRadius() if hasattr(shape, "GetCornerRadius") else 0 # KiCad 10
        pieces = [((x1 + r, y1), (x2 - r, y1)), ((x2, y1 + r), (x2, y2 - r)),
                  ((x2 - r, y2), (x1 + r, y2)), ((x1, y2 - r), (x1, y1 + r))]
        pieces = [piece for piece in pieces if piece[0] != piece[1]]
        if r > 0:
            m = int(round(r * (1 - math.sqrt(0.5))))
            pieces += [((x1, y1 + r), (x1 + m, y1 + m), (x1 + r, y1)), ((x2 - r, y1), (x2 - m, y1 + m), (x2, y1 + r)),
                       ((x2, y2 - r), (x2 - m, y2 - m), (x2 - r, y2)), ((x1 + r, y2), (x1 + m, y2 - m), (x1, y2 - r))]
        return pieces
    if kind == pcbnew.SHAPE_T_POLY:
        if shape.GetClass() == "MGRAPHIC": # KiCad 7 footprint polygons use relative coordinates
            return []
        pieces = []
        polygons = shape.GetPolyShape()
        for i in range(polygons.OutlineCount()):
            outline = polygons.Outline(i)
            points = [(outline.CPoint(p).x, outline.CPoint(p).y) for p in range(outline.PointCount())]
            pieces += [(a, b) for a, b in zip(points, points[1:] + points[:1]) if a != b]
        return pieces
    return []

def add_edge(board, points, width):
    """Add a line (two points) or arc (three points) to Edge.Cuts"""
    points = [pcbnew.VECTOR2I(int(x), int(y)) for x, y in points]
    edge = pcbnew.PCB_SHAPE(board)
    if len(points) == 3:
        edge.SetShape(pcbnew.SHAPE_T_ARC)
        edge.SetArcGeometry(points[0], points[1], points[2])
    else:
        edge.SetShape(pcbnew.SHAPE_T_SEGMENT)
        edge.SetStart(points[0])
        edge.SetEnd(points[1])
    edge.SetLayer(pcbnew.Edge_Cuts)
    edge.SetWidth(int(width))
    board.Add(edge)

def add_corner_mark(board, x, y, directionX, directionY, side):
    """Add a small solid equilateral triangle to the top silkscreen, pointing into a corner of the panel.

    The tip is exactly on the corner. directionX and directionY (1 or -1) point towards the middle of the panel.
    """
    outline = pcbnew.SHAPE_POLY_SET()
    outline.NewOutline()
    outline.Append(int(x), int(y))
    near = int(round(side * math.cos(math.radians(75)))) # The sides are 15 and 75 degrees from the edge of the panel
    far = int(round(side * math.cos(math.radians(15))))
    outline.Append(int(x + directionX * far), int(y + directionY * near))
    outline.Append(int(x + directionX * near), int(y + directionY * far))
    mark = pcbnew.PCB_SHAPE(board)
    mark.SetShape(pcbnew.SHAPE_T_POLY)
    mark.SetPolyShape(outline)
    mark.SetLayer(pcbnew.F_SilkS)
    mark.SetWidth(0)
    mark.SetFilled(True)
    board.Add(mark)

def join_edge_cuts(board, strips, width):
    """Join the boards and rails together, by removing the edge cuts which touch the v-scores.

    Where there is a straight edge on both sides of the v-score, both edges are removed and
    the ends are joined with short cuts which cross the v-score. All other edges are left alone.
    """
    shapes = [[shape, parent, split_shape(shape)] for shape, parent in get_edge_shapes(board)]
    for _, _, pieces in shapes:
        for piece in pieces:
            if len(piece) == 2:
                for strip in strips:
                    strip.addEdge(*piece)
    for strip in strips:
        strip.findSolid()
    join_crossings(strips)

    for shape, parent, pieces in shapes:
        newPieces = []
        changed = False
        for piece in pieces:
            parts = [piece]
            if len(piece) == 2:
                for strip in strips:
                    if strip.touchedSide(*piece) is not None:
                        start, end = sorted([strip.toStrip(piece[0]), strip.toStrip(piece[1])])
                        remaining = subtract_intervals(start[0], end[0], strip.uncut)
                        if remaining != [[start[0], end[0]]]:
                            changed = True
                            parts = [[strip.toBoard(strip.pointOnEdge(start, end, along)) for along in interval]
                                     for interval in remaining]
                        break # An edge can only touch one strip
            newPieces += parts
        if changed:
            shapeWidth = shape.GetWidth()
            # Use Remove, not Delete: KiCad's undo buffer still needs the shape when running as a plugin
            parent.Remove(shape)
            for piece in newPieces:
                add_edge(board, piece, shapeWidth)

    for strip in strips:
        for cut in strip.bridges():
            add_edge(board, cut, width)

def count_panel_pieces(board):
    """Return the number of separate pieces in the panel. 0 if the edge cuts are not valid closed outlines"""
    outlines = pcbnew.SHAPE_POLY_SET()
    try:
        valid = board.GetBoardPolygonOutlines(outlines, False) # KiCad 10: aInferOutlineIfNecessary is mandatory
    except TypeError:
        valid = board.GetBoardPolygonOutlines(outlines)
    return outlines.OutlineCount() if valid else 0

def make_rectangle(left, top, right, bottom):
    rectangle = pcbnew.SHAPE_POLY_SET()
    rectangle.NewOutline()
    for x, y in ((left, top), (right, top), (right, bottom), (left, bottom)):
        rectangle.Append(int(x), int(y))
    return rectangle

def poly_intersection(a, b):
    result = pcbnew.SHAPE_POLY_SET(a)
    try:
        result.BooleanIntersection(b)
    except TypeError: # KiCad 7 and 8
        result.BooleanIntersection(b, pcbnew.SHAPE_POLY_SET.PM_FAST)
    return result

def crop_zone(zone, bounds):
    """Crop a zone to the bounds of the board. Returns the zone(s) which are left.

    Zones often extend beyond the edge of the board, relying on the edge cuts to limit the fill.
    That does not work on the panel: the zone would extend into the next board.
    """
    outline = zone.Outline()
    box = outline.BBox()
    if box.GetLeft() >= bounds[0] and box.GetTop() >= bounds[1] and \
        box.GetRight() <= bounds[2] and box.GetBottom() <= bounds[3]:
        return [zone]

    outline = pcbnew.SHAPE_POLY_SET(outline)
    outline.ClearArcs()
    cropped = poly_intersection(outline, make_rectangle(*bounds))

    # KiCad only saves the first outline of a zone. If cropping has split the zone, we need extra zones
    pieces = list(range(cropped.OutlineCount()))
    if len(pieces) > 1 and not zone.GetIsRuleArea():
        # Ignore any pieces which are not filled on the original board: those are unconnected islands
        filled = []
        for i in pieces:
            piece = pcbnew.SHAPE_POLY_SET()
            piece.AddOutline(cropped.Outline(i))
            if any(poly_intersection(piece, zone.GetFilledPolysList(layer)).OutlineCount() > 0
                   for layer in zone.GetLayerSet().CuStack()):
                filled.append(i)
        pieces = filled or pieces[:1]

    zones = [zone if i == 0 else duplicate_item(zone) for i in range(len(pieces))]
    for i, newZone in zip(pieces, zones):
        newOutline = newZone.Outline()
        newOutline.RemoveAllContours()
        newOutline.AddOutline(cropped.Outline(i))
        for hole in range(cropped.HoleCount(i)):
            newOutline.AddHole(cropped.Hole(i, hole), 0)
        newZone.HatchBorder()
    return zones

def add_no_pour_area(board, bounds, name):
    """Add a rule area which keeps zone fills - and only zone fills - away from a v-score"""
    area = pcbnew.ZONE(board)
    area.SetIsRuleArea(True)
    if hasattr(area, "SetDoNotAllowZoneFills"): # KiCad 10
        area.SetDoNotAllowZoneFills(True)
    else:
        area.SetDoNotAllowCopperPour(True)
    area.SetDoNotAllowTracks(False)
    area.SetDoNotAllowVias(False)
    area.SetDoNotAllowPads(False)
    area.SetDoNotAllowFootprints(False)
    area.SetLayerSet(pcbnew.LSET.AllCuMask(board.GetCopperLayerCount()))
    area.SetZoneName(name)
    rectangle = make_rectangle(*bounds) # Keep a reference to the rectangle. AddOutline would crash without it
    area.Outline().AddOutline(rectangle.Outline(0))
    board.Add(area)

def fill_zones(board, zones):
    zoneList = pcbnew.ZONES()
    for zone in zones:
        zoneList.append(zone)
    pcbnew.ZONE_FILLER(board).Fill(zoneList)

def get_command_line(command, boardFile):
    """Return the complete command line entry which repeats this panel

    Args:
        command - the list of command line args. The path of the board is added if it is not included
        boardFile - the path of the original board
    """
    # Use complete paths, so that it works from any directory
    command = list(command)
    boardFile = os.path.abspath(boardFile)
    for option in ("-p", "--path"):
        if option in command[:-1]:
            command[command.index(option) + 1] = boardFile
            break
    else:
        if not any(arg.startswith(("-p", "--path=")) for arg in command):
            command = ["-p", boardFile] + command
    command = [os.path.abspath(__file__)] + command

    if sys.platform != "win32":
        return "python3 " + " ".join(shlex.quote(arg) for arg in command)

    quoted = []
    for arg in command:
        text = subprocess.list2cmdline([arg])
        if not text.startswith('"') and any(character in text for character in "&|<>^()%!,;="):
            text = '"' + text + '"' # These characters have a special meaning in the Command Prompt
        quoted.append(text)
    return "python " + " ".join(quoted)

def print_progress(percent, message):
    """Show the progress when running from the command line"""
    print("[{:3d}%] {}".format(percent, message), flush=True)

def apply_pattern(pattern, number, original):
    return pattern.replace("{n}", str(number)).replace("{orig}", original)

def rename_nets(board, items, rename):
    """Move the items onto their own set of nets. Based on KiKit's renameNets - thank you @yaqwsx

    The original nets are deliberately left in place: when running as a plugin, KiCad's undo
    buffer still needs them. Unused nets are not saved in the panel file.
    """
    connected = []
    for item in items:
        if isinstance(item, pcbnew.FOOTPRINT):
            connected += list(item.Pads()) + list(item.GraphicalItems()) + list(item.Zones())
        else:
            connected.append(item)
    newNets = {}
    for item in connected:
        if not hasattr(item, "GetNetname") or not hasattr(item, "SetNet"):
            continue
        name = item.GetNetname()
        if name == "" or rename(name) == name:
            continue
        if name not in newNets:
            newNets[name] = pcbnew.NETINFO_ITEM(board, rename(name))
            # Add the net "in bulk". Otherwise the PCB Editor updates its panels after each net, which is very slow.
            # board.Add does not pass on the mode, so do what it does: KiCad owns the net now, not Python
            newNets[name].thisown = 0
            board.AddNative(newNets[name], pcbnew.ADD_MODE_BULK_APPEND)
        item.SetNet(newNets[name])

def rename_reference(board, footprint, rename):
    """Rename a footprint without changing the artwork: the silkscreen shows the original reference"""
    field = footprint.Reference()
    reference = field.GetText()
    if reference == "" or rename(reference) == reference:
        return
    if field.IsVisible():
        text = pcbnew.PCB_TEXT(board)
        text.SetText(reference)
        text.SetLayer(field.GetLayer())
        text.SetAttributes(field.GetAttributes())
        text.SetIsKnockout(field.IsKnockout())
        text.SetKeepUpright(False) # GetDrawRotation includes any keep upright rotation
        text.SetTextAngle(field.GetDrawRotation())
        text.SetPosition(field.GetTextPos())
        board.Add(text)
        field.SetVisible(False)
    for item in footprint.GraphicalItems():
        if hasattr(item, "GetText") and "${REFERENCE}" in item.GetText():
            item.SetText(item.GetText().replace("${REFERENCE}", reference))
    field.SetText(rename(reference))

def rename_net_classes(board, projectFile, renames):
    """Add the renamed nets to the net classes in the panel's project file. Does nothing if there is no project"""
    try:
        with open(projectFile, encoding='utf-8') as fp:
            project = json.load(fp)
        netSettings = project["net_settings"]
    except (OSError, ValueError, KeyError):
        return

    patterns = netSettings.get("netclass_patterns") or []
    assignments = netSettings.get("netclass_assignments") or {}
    newPatterns = []
    newAssignments = {}
    for rename in renames:
        for entry in patterns:
            # The pattern can be a regular expression. Keep the ^ (start of string) at the start
            anchor = "^" if entry["pattern"].startswith("^") else ""
            newPatterns.append(dict(entry, pattern=anchor + rename(entry["pattern"][len(anchor):])))
        for net, netClasses in assignments.items():
            newAssignments[rename(net)] = netClasses
    newPatterns = [entry for entry in newPatterns if entry not in patterns]
    newAssignments = {net: c for net, c in newAssignments.items() if net not in assignments}
    if not newPatterns and not newAssignments:
        return

    netSettings["netclass_patterns"] = patterns + newPatterns
    if newAssignments:
        netSettings["netclass_assignments"] = dict(assignments, **newAssignments)
    with open(projectFile, 'w', encoding='utf-8') as fp:
        json.dump(project, fp, indent=2)

    # Update the open board too - if we can (KiCad 9 onwards). Otherwise the changes would be lost if the user saves it
    settings = board.GetDesignSettings().m_NetSettings
    if hasattr(settings, "SetNetclassPatternAssignment"):
        for entry in newPatterns:
            settings.SetNetclassPatternAssignment(entry["pattern"], entry["netclass"])
        for net, netClasses in newAssignments.items():
            for netClass in netClasses:
                settings.SetNetclassPatternAssignment(net, netClass)
        board.SynchronizeNetsAndNetClasses(False)

class Panelizer():
    def __init__(self):
        pass

    productionDir = "Production"

    def args_parse(self, args):
        # set up command-line arguments parser
        parser = ArgumentParser(description="A script to panelize KiCad 7 files.")
        parser.add_argument(
            "-v", "--version", action="version", version="%(prog)s " + _APP_VERSION
        )
        parser.add_argument(
            "-p", "--path", help="Path to the *.kicad_pcb file to be panelized"
        )
        parser.add_argument("--numx", type=int, help="Number of boards in X direction")
        parser.add_argument("--numy", type=int, help="Number of boards in Y direction")
        parser.add_argument("--gapx", type=float, default="0.0", help="Gap between boards in X direction (mm), default 0.0")
        parser.add_argument("--gapy", type=float, default="0.0", help="Gap between boards in Y direction (mm), default 0.0")
        parser.add_argument(
            "--norightgap", action="store_true", help="Remove the right-most X gap and insert an extra v-score"
        )
        parser.add_argument("--panelx", type=float, help="Panel size in X direction (mm)")
        parser.add_argument("--panely", type=float, help="Panel size in Y direction (mm)")
        parser.add_argument(
            "--smaller", action="store_true", help="Default: the created panel will be smaller than panelx x panely"
        )
        parser.add_argument(
            "--larger", action="store_true", help="The created panel will be larger than panelx x panely"
        )
        parser.add_argument("--hrail", type=float, default="0.0", help="Horizontal edge rail width (mm)")
        parser.add_argument("--vrail", type=float, default="0.0", help="Vertical edge rail width (mm)")

        parser.add_argument("--hrailtext", help="Text to put on the horizontal edge rail")
        parser.add_argument("--vrailtext", help="Text to put on the vertical edge rail")
        parser.add_argument(
            "--htitle", action="store_true", help="Print title info on horizontal edge rail"
        )
        parser.add_argument(
            "--vtitle", action="store_true", help="Print title info on vertical edge rail"
        )
        parser.add_argument("--textsize", type=float, default="2.0", help="The rail text size (mm), default 2.0")
        parser.add_argument(
            "--vscorelayer", default="User.Comments", help="Layer to put v-score lines on"
        )
        parser.add_argument(
            "--vscoretextlayer", default="User.Comments", help="Layer to put v-score text on"
        )
        parser.add_argument(
            "--vscoretext", default="V-SCORE", help="Text used to indicate v-scores"
        )
        parser.add_argument(
            "--vscorewidth",
            type=float,
            default="0.5",
            help="The width of the v-score lines (mm), default 0.5",
        )
        parser.add_argument(
            "--vscoreextends",
            type=float,
            help="How far past the board to extend the v-score lines (mm), default -vscorewidth/2",
        )
        parser.add_argument(
            "--fiducialslr", action="store_true", help="Add panel fiducials left and right"
        )
        parser.add_argument(
            "--fiducialstb", action="store_true", help="Add panel fiducials top and bottom"
        )
        parser.add_argument(
            "--fiducialpos", type=float, default="0.5",
            help="Position the fiducials at this fraction of the rail width, default 0.5"
        )

        parser.add_argument(
            "--exposeedge", action="store_true", help="Expose PCB bottom edge - e.g. for M.2 cards"
        )
        parser.add_argument(
            "--renamenet", default="PCB{n}_{orig}",
            help="How to rename the nets of each board. {n} is the board number, {orig} is the original name. Default PCB{n}_{orig}"
        )
        parser.add_argument(
            "--renameref", default="{orig}_PCB{n}",
            help="How to rename the components of each board. Default {orig}_PCB{n}. Use {orig} to keep the original names"
        )
        parser.add_argument(
            "--verbose", action='store_true', help="Verbose logging")
        parsed = parser.parse_args(args)
        parsed.command = args # Keep the original args, so the report can show how to repeat them
        return parsed

    def startPanelizer(self, args, board=None, ordering=None, logger=None, progress=None):
        """The main method

        Args:
            args - the command line args [1:] - parsed with args_parse
            board - the KiCad BOARD when running in a plugin
            ordering - the path of the file for the ordering instructions
            logger - the logger to use
            progress - optional function to call with progress updates: progress(percent, message)
                       Always called with 100 when the panel is complete - but not if there is an error

        Returns:
            sysExit - the value for sys.exit (if called from __main__)
            report - a helpful text report
        """

        if progress is None:
            progress = lambda percent, message: None

        # Filling the zones takes most of the time. It is one long call to KiCad, which can't report its progress.
        # So, we fill the zones on a few PCBs at a time. Each fill has an overhead: more groups would be slower.
        MAX_FILL_GROUPS = 5

        # v-scoring parameters
        V_SCORE_TEXT_SIZE = 2 # mm

        # Panel fiducial parameters
        FIDUCIAL_MASK = 3.0 # mm - Fiducial_1.5mm_Mask3mm
        FIDUCIAL_OFFSET_FROM_RAIL = 2.5 # mm
        FIDUCIAL_CLAMP_CLEARANCE = 3.0 # mm
        FIDUCIAL_FOOTPRINT_BIG = "Fiducial_1.5mm_Mask3mm"
        FIDUCIAL_FOOTPRINT_SMALL = "Fiducial_1mm_Mask3mm"

        # Silkscreen triangles in the corners of the panel
        CORNER_MARK_SIDE = 1.27 # mm

        # Text for empty edges
        EMPTY_EDGE_TEXT = "Panelized"

        # Minimum spacer for exposed edge panels
        MINIMUM_SPACER = 6.35 # mm

        INVALID_WIDTH = 999999999

        # 'Extra' ordering instructions
        # Any PCB_TEXT containing any of these keywords will be copied into the ordering instructions
        possibleExtras = ['clean', 'Clean', 'CLEAN', 'stackup', 'Stackup', 'STACKUP']

        # Possible logos and their default mask and silkscreen colors: seen, mask, silk
        possibleLogos = {
            "SparkFun_Logo": [False, "Red", "White"],
            "SparkX_Logo":   [False, "Black", "White"],
            "SparkPNT_Logo": [False, "Red", "White"],
            }

        sysExit = -1 # -1 indicates sysExit has not (yet) been set. The code below will set this to 0, 1, 2.
        report = "\nSTART: " + datetime.now().isoformat() + "\n"

        if logger is None:
            logger = logging.getLogger()
            logger.setLevel([ logging.WARNING, logging.DEBUG ][args.verbose])

        logger.info('PANELIZER START: ' + datetime.now().isoformat())

        # Read the args
        sourceBoardFile = args.path
        NUM_X = args.numx
        NUM_Y = args.numy
        PANEL_X = args.panelx
        PANEL_Y = args.panely
        GAP_X = args.gapx
        GAP_Y = args.gapy
        REMOVE_RIGHT = args.norightgap
        HORIZONTAL_EDGE_RAIL_WIDTH = args.hrail
        VERTICAL_EDGE_RAIL_WIDTH = args.vrail
        HORIZONTAL_EDGE_RAIL_TEXT = args.hrailtext
        VERTICAL_EDGE_RAIL_TEXT = args.vrailtext
        RAIL_TEXT_SIZE = args.textsize
        V_SCORE_LAYER = args.vscorelayer
        V_SCORE_TEXT_LAYER = args.vscoretextlayer
        V_SCORE_TEXT = args.vscoretext
        V_SCORE_WIDTH = args.vscorewidth
        V_SCORE_LINE_LENGTH_BEYOND_BOARD = args.vscoreextends
        if V_SCORE_LINE_LENGTH_BEYOND_BOARD is None:
            V_SCORE_LINE_LENGTH_BEYOND_BOARD = V_SCORE_WIDTH / 2
        TITLE_X = args.htitle
        TITLE_Y = args.vtitle
        FIDUCIALS_LR = args.fiducialslr
        FIDUCIALS_TB = args.fiducialstb
        FIDUCIAL_POS = args.fiducialpos
        EXPOSED_EDGE = args.exposeedge
        RENAME_NET = args.renamenet
        RENAME_REF = args.renameref

        # Check if this is running in a plugin
        if board is None:
            if sourceBoardFile is None:
                report += "No path to kicad_pcb file. Quitting.\n"
                sysExit = 2
                return sysExit, report
            else:
                # Check that input board is a *.kicad_pcb file
                sourceFileExtension = os.path.splitext(sourceBoardFile)[1]
                if not sourceFileExtension == ".kicad_pcb":
                    report += sourceBoardFile + " is not a *.kicad_pcb file. Quitting.\n"
                    sysExit = 2
                    return sysExit, report

                # Load source board from file
                progress(0, "Loading the PCB")
                board = pcbnew.LoadBoard(sourceBoardFile)
                # Output file name is format \Production\{inputFile}_panelized.kicad_pcb
                panelOutputPath = os.path.split(sourceBoardFile)[0] # Get the file path head
                panelOutputPath = os.path.join(panelOutputPath, self.productionDir) # Add the production dir
                if not os.path.exists(panelOutputPath):
                    os.mkdir(panelOutputPath)
                panelOutputFile = os.path.split(sourceBoardFile)[1] # Get the file path tail
                panelOutputFile = os.path.join(panelOutputPath, os.path.splitext(panelOutputFile)[0] + "_panelized.kicad_pcb")
        else: # Running in a plugin
            panelOutputPath = os.path.split(board.GetFileName())[0] # Get the file path head
            panelOutputPath = os.path.join(panelOutputPath, self.productionDir) # Add the production dir
            if not os.path.exists(panelOutputPath):
                os.mkdir(panelOutputPath)
            panelOutputFile = os.path.split(board.GetFileName())[1] # Get the file path tail
            panelOutputFile = os.path.join(panelOutputPath, os.path.splitext(panelOutputFile)[0] + "_panelized.kicad_pcb")

            # Check if PCB needs to be saved first
            #if board.IsModified(): # This doesn't work. Need to find something that does...
            if wx.GetApp() is not None:
                resp = wx.MessageBox("Do you want to save the PCB first?",
                            'Save PCB?', wx.YES_NO | wx.ICON_INFORMATION)
                if resp == wx.YES:
                    report += "Board saved by user.\n"
                    board.Save(board.GetFileName())
            else:
                board.Save(board.GetFileName())

        if board is None:
            report += "Could not load board. Quitting.\n"
            sysExit = 2
            return sysExit, report    

        # Get the command line now, before the file name of the board is changed to the panel
        commandLine = get_command_line(args.command, board.GetFileName())

        # Check if about to overwrite a panel
        if os.path.isfile(panelOutputFile):
            if wx.GetApp() is not None:
                resp = wx.MessageBox("You are about to overwrite a panel file.\nAre you sure?",
                            'Warning', wx.OK | wx.CANCEL | wx.ICON_WARNING)
                if resp != wx.OK:
                    report += "User does not want to overwrite the panel. Quitting.\n"
                    sysExit = 1
                    return sysExit, report

        # Get the KiCad build version
        kicadVersion = int(pcbnew.GetBuildVersion().split('.')[0])

        # Check that rails are at least RAIL_TEXT_SIZE plus 1mm
        if (((HORIZONTAL_EDGE_RAIL_TEXT or TITLE_X) and (HORIZONTAL_EDGE_RAIL_WIDTH < (RAIL_TEXT_SIZE + 2))) or
            ((VERTICAL_EDGE_RAIL_TEXT or TITLE_Y) and (VERTICAL_EDGE_RAIL_WIDTH < (RAIL_TEXT_SIZE + 2)))):
            report += "Rails are not large enough for the selected text. Quitting.\n"
            sysExit = 2
            return sysExit, report

        # Only allow numbers or panels
        if (PANEL_X or PANEL_Y) and (NUM_X or NUM_Y):
            report += "Specify number of boards or size of panel, not both. Quitting.\n"
            sysExit = 2
            return sysExit, report

        # Expect panel size or number of boards
        if (not PANEL_X or not PANEL_Y) and (not NUM_X or not NUM_Y):
            report += "Specify number of boards or size of panel. Quitting.\n"
            sysExit = 2
            return sysExit, report

        # Check the fiducial position
        if (FIDUCIAL_POS < 0.0) or (FIDUCIAL_POS > 1.0):
            report += "Invalid fiducial position. Quitting.\n"
            sysExit = 2
            return sysExit, report

        # Check the fiducials
        if FIDUCIALS_LR:
            fiducialExtent = (abs(0.5 - FIDUCIAL_POS) * VERTICAL_EDGE_RAIL_WIDTH) + (FIDUCIAL_MASK / 2)
            clampClearance = VERTICAL_EDGE_RAIL_WIDTH - ((FIDUCIAL_POS * VERTICAL_EDGE_RAIL_WIDTH) + (FIDUCIAL_MASK / 2))
            if fiducialExtent >= (VERTICAL_EDGE_RAIL_WIDTH / 2):
                report += "Cannot add L+R fiducials at the selected position - edge rails not wide enough.\n"
                FIDUCIALS_LR = False
                sysExit = 1
            elif clampClearance < FIDUCIAL_CLAMP_CLEARANCE:
                report += "Vertical edge rails do not provide adequate clamp clearance.\n"
                sysExit = 1
        if FIDUCIALS_TB:
            fiducialExtent = (abs(0.5 - FIDUCIAL_POS) * HORIZONTAL_EDGE_RAIL_WIDTH) + (FIDUCIAL_MASK / 2)
            clampClearance = HORIZONTAL_EDGE_RAIL_WIDTH - ((FIDUCIAL_POS * HORIZONTAL_EDGE_RAIL_WIDTH) + (FIDUCIAL_MASK / 2))
            if fiducialExtent >= (HORIZONTAL_EDGE_RAIL_WIDTH / 2):
                report += "Cannot add T+B fiducials at the selected position - edge rails not wide enough.\n"
                FIDUCIALS_TB = False
                sysExit = 1
            elif clampClearance < FIDUCIAL_CLAMP_CLEARANCE:
                report += "Horizontal edge rails do not provide adequate clamp clearance.\n"
                sysExit = 1

        # Check smaller / larger
        if args.smaller and args.larger:
            report += "Both smaller- and larger-than were selected. Defaulting to smaller-than.\n"
            sysExit = 1
        if args.smaller:
            SMALLER_THAN = True
        elif args.larger:
            SMALLER_THAN = False
        else: # Both - or neither
            SMALLER_THAN = True

        # Check gaps
        if (GAP_X < 0.0) or (GAP_Y < 0.0):
            report += "Gap width can not be negative. Quitting.\n"
            sysExit = 2
            return sysExit, report
        if (GAP_X != 0.0) and (GAP_Y != 0.0):
            report += "Specify X or Y gaps, not both. Quitting.\n"
            sysExit = 2
            return sysExit, report
        if (GAP_X != 0.0) and (HORIZONTAL_EDGE_RAIL_WIDTH == 0.0):
            report += "Can not have X gaps without horizontal rails. Quitting.\n"
            sysExit = 2
            return sysExit, report
        if (GAP_Y != 0.0) and (VERTICAL_EDGE_RAIL_WIDTH == 0.0):
            report += "Can not have Y gaps without vertical rails. Quitting.\n"
            sysExit = 2
            return sysExit, report
        if ((GAP_X > 0.0) and (GAP_X < 7.62)) or ((GAP_Y > 0.0) and (GAP_Y < 7.62)): # Check non-zero gaps are 0.3" for AOI
            report += "Gaps should be at least 0.3\" for AOI.\n"
            sysExit = 1

        # Check exposed edge
        if EXPOSED_EDGE:
            if GAP_X > 0.0 or GAP_Y > 0.0:
                report += "Can not have gaps on exposed edge panels. Quitting.\n"
                sysExit = 2
                return sysExit, report
            if HORIZONTAL_EDGE_RAIL_TEXT or HORIZONTAL_EDGE_RAIL_WIDTH > 0.0 or TITLE_X:
                report += "Can not have horizontal rails or text on exposed edge panels. Quitting.\n"
                sysExit = 2
                return sysExit, report
            if NUM_Y:
                if NUM_Y > 2:
                    report += "Can not have more than two rows on exposed edge panels. Quitting.\n"
                    sysExit = 2
                    return sysExit, report

        # All dimension parameters used by this script are mm unless otherwise noted
        # KiCad works in nm (integer)
        SCALE = 1000000 # Convert mm to nm

        # Set up layer table
        layertable = {}
        numlayers = pcbnew.PCB_LAYER_ID_COUNT
        edgeLayerNumber = None
        vScoreLayerNumber = None
        vScoreTextLayerNumber = None
        for i in range(numlayers):
            layertable[i] = {'standardName': board.GetStandardLayerName(i), 'actualName': board.GetLayerName(i)}
            if "Edge.Cuts" == board.GetStandardLayerName(i):
                edgeLayerNumber = i
            if V_SCORE_LAYER == board.GetStandardLayerName(i):
                vScoreLayerNumber = i
            if V_SCORE_TEXT_LAYER == board.GetStandardLayerName(i):
                vScoreTextLayerNumber = i

        if edgeLayerNumber is None:
            report += "Edge.Cuts not found in layertable. Quitting.\n"
            sysExit = 2
            return sysExit, report    

        if vScoreLayerNumber is None:
            report += V_SCORE_LAYER + " not found in layertable. Quitting.\n"
            sysExit = 2
            return sysExit, report    

        if vScoreTextLayerNumber is None:
            report += V_SCORE_TEXT_LAYER + " not found in layertable. Quitting.\n"
            sysExit = 2
            return sysExit, report    

        # Fill the zones
        # This prevents badness with pads on "F.Cu, B.Cu and connected layers" and "Connected layers only"
        progress(2, "Filling the zones on the original PCB")
        report += "Zones filled by Panelizer.\n"
        fillerTool = pcbnew.ZONE_FILLER(board)
        fillerTool.Fill(board.Zones())

        # Get dimensions of board, measured along the center of the edge cuts
        # Include any edge cuts inside footprints: some boards use a footprint for the board outline
        edgeShapes = get_edge_shapes(board)
        if len(edgeShapes) == 0:
            report += "Board has no edge cuts. Quitting.\n"
            sysExit = 2
            return sysExit, report

        boardBounds = get_edge_bounds(edgeShapes)
        cutWidth = max([shape.GetWidth() for shape, _ in edgeShapes])
        if cutWidth <= 0:
            cutWidth = int(0.1 * SCALE)

        boardWidth = boardBounds[2] - boardBounds[0] # nm
        boardHeight = boardBounds[3] - boardBounds[1] # nm
        boardCenter = pcbnew.VECTOR2I((boardBounds[0] + boardBounds[2]) // 2, (boardBounds[1] + boardBounds[3]) // 2)

        # Include the Edge.Cuts line width when checking if items are inside the board
        boardLeftEdge = boardBounds[0] - cutWidth / 2
        boardRightEdge = boardBounds[2] + cutWidth / 2
        boardTopEdge = boardBounds[1] - cutWidth / 2
        boardBottomEdge = boardBounds[3] + cutWidth / 2

        # Print report
        report += (
            "\nBoard: "
            + str(panelOutputFile)
            #+ "\nGenerated with: ./panelizer.py "
            #+ str(args)
            + "\n"
        )
        report += "Board dimensions: "
        report += "{:.2f} x ".format(boardWidth / SCALE)
        report += "{:.2f} mm.\n".format(boardHeight / SCALE)

        singleWidth = boardWidth # The size of a single board, without the gap and v-score
        singleHeight = boardHeight

        boardWidth += GAP_X * SCALE # convert mm to nm
        boardWidth += V_SCORE_WIDTH * SCALE # Add v-score width
        boardHeight += GAP_Y * SCALE # convert mm to nm
        boardHeight += V_SCORE_WIDTH * SCALE # Add v-score width

        # How many whole boards can we fit on the panel?
        # For simplicity, don't include the edge rail widths in this calculation.
        # (Assume panelx and panely define the PnP working area)
        spacerHeight = 0
        if not EXPOSED_EDGE:
            if PANEL_X:
                NUM_X = int((PANEL_X * SCALE) / boardWidth)
                if not SMALLER_THAN:
                    while (NUM_X * boardWidth) < (PANEL_X * SCALE):
                        NUM_X += 1
            if PANEL_Y:
                NUM_Y = int((PANEL_Y * SCALE) / boardHeight)
                if not SMALLER_THAN:
                    while (NUM_Y * boardHeight) < (PANEL_Y * SCALE):
                        NUM_Y += 1
        else:
            # Exposed edge: calculate if the panel can accomodate one or two rows
            if PANEL_X:
                NUM_X = int((PANEL_X * SCALE) / boardWidth)
                if not SMALLER_THAN:
                    while (NUM_X * boardWidth) < (PANEL_X * SCALE):
                        NUM_X += 1
            if PANEL_Y:
                if not SMALLER_THAN:
                    NUM_Y = 2
                elif (PANEL_Y * SCALE) < boardHeight:
                    NUM_Y = 0
                elif (PANEL_Y * SCALE) > ((boardHeight * 2 ) + (MINIMUM_SPACER * SCALE)):
                    NUM_Y = 2
                else:
                    NUM_Y = 1

            if NUM_Y == 2:
                spacerHeight = int(MINIMUM_SPACER * SCALE) # If PANEL_Y is not defined, add the minimum spacer
                if PANEL_Y:
                    spacerHeight = int((PANEL_Y * SCALE) - (boardHeight * 2))
                    if spacerHeight < (MINIMUM_SPACER * SCALE):
                        if not SMALLER_THAN:
                            spacerHeight = MINIMUM_SPACER * SCALE
                        else:
                            NUM_Y = 0

        # Check we can actually panelize the board
        if NUM_X == 0 or NUM_Y == 0:
            report += "Panel size is too small for board. Quitting.\n"
            sysExit = 2
            return sysExit, report    

        if PANEL_X or PANEL_Y:
            report += "You can fit " + str(NUM_X) + " x " + str(NUM_Y) + " boards on the panel.\n"
        
        solderMask = None
        silkscreen = None
        copperLayers = "Layers: {}".format(board.GetCopperLayerCount()) # Should we trust the instructions or the tracks?!
        controlledImpedance = None
        finish = None
        thickness = None
        material = None
        copperWeight = None
        orderingExtras = None

        # The boards are numbered from 1, left to right then bottom to top. The original board is number 1.
        # Keep a list of the items on each board so we can rename the nets and components later.
        boardItems = {n: [] for n in range(1, (NUM_X * NUM_Y) + 1)}

        def add_to_board(items):
            for n, item in items:
                board.Add(item)
                if item.GetLayer() != edgeLayerNumber:
                    boardItems[n].append(item)

        def move_clear(item, pos):
            """Move source items which are outside the bounding box, so they don't clash with the panel"""
            if pos.y > boardBottomEdge: # If the item is below the bottom edge, move it below the rail
                if pos.y < (boardBottomEdge + (2 * int(HORIZONTAL_EDGE_RAIL_WIDTH * SCALE))): # But only if in the way
                    item.Move(pcbnew.VECTOR2I(0, int(HORIZONTAL_EDGE_RAIL_WIDTH * SCALE)))
            elif pos.y < boardTopEdge: # If the item is above the top edge, move it above the panel
                item.Move(pcbnew.VECTOR2I(0, int((-(NUM_Y - 1) * boardHeight) - (HORIZONTAL_EDGE_RAIL_WIDTH * SCALE))))
            elif pos.x > boardRightEdge: # If the item is to the right, move it beyond the panel
                item.Move(pcbnew.VECTOR2I(int(((NUM_X - 1) * boardWidth) + (VERTICAL_EDGE_RAIL_WIDTH * SCALE)), 0))
            else: # elif pos.x < boardLeftEdge: # If the item is to the left, move it outside the rail
                item.Move(pcbnew.VECTOR2I(int(-VERTICAL_EDGE_RAIL_WIDTH * SCALE), 0))

        progress(12, "Creating {} PCB{}".format(len(boardItems), "" if len(boardItems) == 1 else "s"))

        # Array of tracks
        minTrackWidth = INVALID_WIDTH
        minViaDrill = INVALID_WIDTH
        tracks = board.GetTracks()
        newTracks = []
        for sourceTrack in tracks:  # iterate through each track to be copied
            boardItems[1].append(sourceTrack)
            if isinstance(sourceTrack, pcbnew.PCB_VIA):
                drill = sourceTrack.GetDrill()
                if drill < minViaDrill:
                    minViaDrill = drill
            else: # Don't check the width of vias. KiCad 9 onwards raises an assert unless you specify the layer
                width = sourceTrack.GetWidth()
                if width < minTrackWidth:
                    minTrackWidth = width
            for x in range(0, NUM_X):  # iterate through x direction
                for y in range(0, NUM_Y):  # iterate through y direction
                    if (x != 0) or (y != 0):  # do not duplicate source object to location
                        newTrack = sourceTrack.Duplicate()
                        xpos = int(x * boardWidth)
                        ypos = int(-y * boardHeight)
                        if EXPOSED_EDGE and (y == 1):
                            centre = pcbnew.VECTOR2I(boardCenter.x, boardCenter.y)
                            angle = pcbnew.EDA_ANGLE(1800, pcbnew.TENTHS_OF_A_DEGREE_T)
                            newTrack.Rotate(centre, angle)
                            ypos -= int(spacerHeight + V_SCORE_WIDTH * SCALE)
                        newTrack.Move(
                            pcbnew.VECTOR2I(xpos, ypos)
                        )  # move to correct location
                        newTracks.append([(y * NUM_X) + x + 1, newTrack])  # add to temporary list of tracks

        add_to_board(newTracks)

        # Array of modules
        modules = board.GetFootprints()
        newModules = []
        prodIDs = []
        for sourceModule in modules:
            boardItems[1].append(sourceModule)
            for logo in possibleLogos.keys():
                if logo in sourceModule.GetFPIDAsString():
                    possibleLogos[logo][0] = True # Set 'seen' to True
            pos = sourceModule.GetPosition() # Check if footprint is outside the bounding box
            if pos.x >= boardLeftEdge and pos.x <= boardRightEdge and \
                pos.y >= boardTopEdge and pos.y <= boardBottomEdge:
                for x in range(0, NUM_X):  # iterate through x direction
                    for y in range(0, NUM_Y):  # iterate through y direction
                        if (x != 0) or (y != 0): # do not duplicate source object to location
                            newModule = duplicate_item(sourceModule)
                            ref = ""
                            if hasattr(newModule, "Reference"):
                                ref = newModule.Reference().GetText()
                            if EXPOSED_EDGE and (y == 1):
                                centre = pcbnew.VECTOR2I(boardCenter.x, boardCenter.y)
                                angle = pcbnew.EDA_ANGLE(1800, pcbnew.TENTHS_OF_A_DEGREE_T)
                                newModule.Rotate(centre, angle)
                            xpos = int(x * boardWidth + newModule.GetPosition().x)
                            ypos = int(-y * boardHeight + newModule.GetPosition().y)
                            if EXPOSED_EDGE and (y == 1):
                                ypos -= int(spacerHeight + V_SCORE_WIDTH * SCALE)
                            newModule.SetPosition(pcbnew.VECTOR2I(xpos,ypos))
                            newModules.append([(y * NUM_X) + x + 1, newModule])
                            if hasattr(sourceModule, "HasProperty"):
                                if sourceModule.HasProperty("PROD_ID"):
                                    prodIDs.append([sourceModule.GetPropertyNative("PROD_ID"), ref])
                        else: # Add source object to prodIDs
                            if hasattr(sourceModule, "HasProperty"):
                                if sourceModule.HasProperty("PROD_ID"):
                                    ref = ""
                                    if hasattr(sourceModule, "Reference"):
                                        ref = sourceModule.Reference().GetText()
                                    prodIDs.append([sourceModule.GetPropertyNative("PROD_ID"), ref])
            else: # Move source modules which are outside the bounding box
                move_clear(sourceModule, pos)

        add_to_board(newModules)

        for logo in possibleLogos.keys():
            if possibleLogos[logo][0] == True: # if seen
                solderMask = "Solder Mask: " + possibleLogos[logo][1]
                silkscreen = "Silkscreen: " + possibleLogos[logo][2]
                break

        # Array of zones
        newZones = []
        for boardZone in list(board.Zones()):
            sourceZones = crop_zone(boardZone, boardBounds)
            if len(sourceZones) == 0: # The zone is completely outside the board
                move_clear(boardZone, boardZone.Outline().BBox().GetCenter())
                boardItems[1].append(boardZone)
            for sourceZone in sourceZones:
                if sourceZone is boardZone:
                    boardItems[1].append(sourceZone)
                else:
                    newZones.append([1, sourceZone]) # Cropping split the zone in two (or more)
                for x in range(0, NUM_X):  # iterate through x direction
                    for y in range(0, NUM_Y):  # iterate through y direction
                        if (x != 0) or (y != 0):  # do not duplicate source object to location
                            newZone = duplicate_item(sourceZone)
                            newZone.SetNet(sourceZone.GetNet())
                            xpos = int(x * boardWidth)
                            ypos = int(-y * boardHeight)
                            if EXPOSED_EDGE and (y == 1):
                                centre = pcbnew.VECTOR2I(boardCenter.x, boardCenter.y)
                                angle = pcbnew.EDA_ANGLE(1800, pcbnew.TENTHS_OF_A_DEGREE_T)
                                newZone.Rotate(centre, angle)
                                ypos -= int(spacerHeight + V_SCORE_WIDTH * SCALE)
                            newZone.Move(
                                pcbnew.VECTOR2I(xpos, ypos)
                            )
                            newZones.append([(y * NUM_X) + x + 1, newZone])

        add_to_board(newZones)

        # Array of drawing objects
        drawings = board.GetDrawings()
        newDrawings = []
        for sourceDrawing in drawings:
            if isinstance(sourceDrawing, pcbnew.PCB_TEXT):
                txt = sourceDrawing.GetShownText(aAllowExtraText=True) # 8.0 Fix: PCB_TEXT.GetShownText() missing 1 required positional argument: 'aAllowExtraText'
                lines = txt.splitlines()
                for line in lines:
                    if "mask" in line or "Mask" in line or "MASK" in line:
                        solderMask = line # This will override the possibleLogos mask color
                    if "silkscreen" in line or "Silkscreen" in line or "SILKSCREEN" in line:
                        silkscreen = line # This will override the possibleLogos silk color
                    if "layers" in line or "Layers" in line or "LAYERS" in line:
                        if copperLayers is None: # Should we trust the instructions or the tracks?!
                            copperLayers = line
                    if "impedance" in line or "Impedance" in line or "IMPEDANCE" in line:
                        controlledImpedance = line
                    if "finish" in line or "Finish" in line or "FINISH" in line:
                        finish = line
                    if "thickness" in line or "Thickness" in line or "THICKNESS" in line:
                        thickness = line
                    if "material" in line or "Material" in line or "MATERIAL" in line:
                        material = line            
                    if "weight" in line or "Weight" in line or "WEIGHT" in line or "oz" in line or "Oz" in line or "OZ" in line:
                        if copperWeight is None:
                            copperWeight = line
                        else:
                            copperWeight += "\n" + line
                    for extra in possibleExtras:
                        if extra in line:
                            if orderingExtras is None:
                                orderingExtras = ""
                            orderingExtras += line + "\n"
            pos = sourceDrawing.GetPosition() # Check if drawing is outside the bounding box
            # The position of an arc is its center, which can be outside the board. Always include the edge cuts.
            isEdge = isinstance(sourceDrawing, pcbnew.PCB_SHAPE) and sourceDrawing.GetLayer() == edgeLayerNumber
            if not isEdge: # Don't keep a list of the edge cuts: they have no net and will be modified later
                boardItems[1].append(sourceDrawing)
            if isEdge or (pos.x >= boardLeftEdge and pos.x <= boardRightEdge and \
                pos.y >= boardTopEdge and pos.y <= boardBottomEdge):
                for x in range(0, NUM_X):  # iterate through x direction
                    for y in range(0, NUM_Y):  # iterate through y direction
                        if (x != 0) or (y != 0):  # do not duplicate source object to location
                            newDrawing = sourceDrawing.Duplicate()
                            xpos = int(x * boardWidth)
                            ypos = int(-y * boardHeight)
                            if EXPOSED_EDGE and (y == 1):
                                centre = pcbnew.VECTOR2I(boardCenter.x, boardCenter.y)
                                angle = pcbnew.EDA_ANGLE(1800, pcbnew.TENTHS_OF_A_DEGREE_T)
                                newDrawing.Rotate(centre, angle)
                                ypos -= int(spacerHeight + V_SCORE_WIDTH * SCALE)
                            newDrawing.Move(
                                pcbnew.VECTOR2I(xpos, ypos)
                            )
                            newDrawings.append([(y * NUM_X) + x + 1, newDrawing])
            else: # Move source drawings which are outside the bounding box
                #if txt is not None: # Copy all text outside the bounding box to the report
                #    report += txt + "\n"
                move_clear(sourceDrawing, pos)

        add_to_board(newDrawings)

        # The left edge of each column and the top edge of each row. Row 0 is at the bottom
        columnLeft = [boardBounds[0] + int(x * boardWidth) for x in range(0, NUM_X)]
        rowTop = [boardBounds[1] - int(y * boardHeight) for y in range(0, NUM_Y)]
        if EXPOSED_EDGE and (NUM_Y == 2):
            rowTop[1] -= int(spacerHeight + V_SCORE_WIDTH * SCALE)

        # Get dimensions and center coordinate of entire array (without siderails to be added shortly)
        arrayLeft = columnLeft[0]
        arrayRight = columnLeft[-1] + singleWidth
        arrayTop = rowTop[-1]
        arrayBottom = rowTop[0] + singleHeight
        arrayCenter = pcbnew.VECTOR2I((arrayLeft + arrayRight) // 2, (arrayTop + arrayBottom) // 2)

        spacerLeft = arrayLeft
        spacerRight = arrayRight
        spacerTop = rowTop[-1] + singleHeight + int(V_SCORE_WIDTH * SCALE)
        spacerBottom = rowTop[0] - int(V_SCORE_WIDTH * SCALE)

        # Rail Edge.Cuts
        v_score_top_outer = int(
            arrayTop
            - GAP_Y * SCALE
            - V_SCORE_WIDTH * SCALE
            - HORIZONTAL_EDGE_RAIL_WIDTH * SCALE
            )
        v_score_top_inner = int(v_score_top_outer + HORIZONTAL_EDGE_RAIL_WIDTH * SCALE)
        v_score_bottom_outer = int(
            arrayBottom
            + GAP_Y * SCALE
            + V_SCORE_WIDTH * SCALE
            + HORIZONTAL_EDGE_RAIL_WIDTH * SCALE
            )
        v_score_bottom_inner = int(v_score_bottom_outer - HORIZONTAL_EDGE_RAIL_WIDTH * SCALE)
        v_score_left_outer = int(
            arrayLeft
            - GAP_X * SCALE
            - V_SCORE_WIDTH * SCALE
            - VERTICAL_EDGE_RAIL_WIDTH * SCALE
            )
        v_score_left_inner = v_score_left_outer + VERTICAL_EDGE_RAIL_WIDTH * SCALE
        v_score_right_outer = int(
            arrayRight
            + ((GAP_X * SCALE) if (not REMOVE_RIGHT) else 0.0)
            + V_SCORE_WIDTH * SCALE
            + VERTICAL_EDGE_RAIL_WIDTH * SCALE
            )
        v_score_right_inner = v_score_right_outer - VERTICAL_EDGE_RAIL_WIDTH * SCALE

        # Define rail edge cuts - if any
        edgeCuts = []
        if EXPOSED_EDGE and (NUM_Y == 2):
            # Add the spacer
            edgeCuts.append([spacerLeft, spacerTop,
                             spacerRight, spacerTop])
            edgeCuts.append([spacerRight, spacerTop,
                             spacerRight, spacerBottom])
            edgeCuts.append([spacerRight, spacerBottom,
                             spacerLeft, spacerBottom])
            edgeCuts.append([spacerLeft, spacerBottom,
                             spacerLeft, spacerTop])
        if HORIZONTAL_EDGE_RAIL_WIDTH > 0.0 and VERTICAL_EDGE_RAIL_WIDTH > 0.0:
            # Both vertical and horizontal edges, continuous border
            edgeCuts.append([v_score_left_outer, v_score_top_outer,
                             v_score_right_outer, v_score_top_outer])
            edgeCuts.append([v_score_right_outer, v_score_top_outer,
                             v_score_right_outer, v_score_bottom_outer])
            edgeCuts.append([v_score_right_outer, v_score_bottom_outer,
                             v_score_left_outer, v_score_bottom_outer])
            edgeCuts.append([v_score_left_outer, v_score_bottom_outer,
                             v_score_left_outer, v_score_top_outer])
            edgeCuts.append([v_score_left_inner, v_score_top_inner,
                             v_score_right_inner, v_score_top_inner])
            edgeCuts.append([v_score_right_inner, v_score_top_inner,
                             v_score_right_inner, v_score_bottom_inner])
            edgeCuts.append([v_score_right_inner, v_score_bottom_inner,
                             v_score_left_inner, v_score_bottom_inner])
            edgeCuts.append([v_score_left_inner, v_score_bottom_inner,
                             v_score_left_inner, v_score_top_inner])
            #report += "Adding both horizontal and vertical rails.\n"
        elif HORIZONTAL_EDGE_RAIL_WIDTH > 0.0:
            # Horizontal edges only
            v_score_left_inner += V_SCORE_WIDTH * SCALE
            v_score_right_inner -= V_SCORE_WIDTH * SCALE
            v_score_left_inner += GAP_X * SCALE
            v_score_right_inner -= (GAP_X * SCALE) if (not REMOVE_RIGHT) else 0.0
            edgeCuts.append([v_score_left_inner, v_score_top_outer,
                             v_score_right_inner, v_score_top_outer])
            edgeCuts.append([v_score_right_inner, v_score_top_outer,
                             v_score_right_inner, v_score_top_inner])
            edgeCuts.append([v_score_right_inner, v_score_top_inner,
                             v_score_left_inner, v_score_top_inner])
            edgeCuts.append([v_score_left_inner, v_score_top_inner,
                             v_score_left_inner, v_score_top_outer])
            edgeCuts.append([v_score_left_inner, v_score_bottom_inner,
                             v_score_right_inner, v_score_bottom_inner])
            edgeCuts.append([v_score_right_inner, v_score_bottom_inner,
                             v_score_right_inner, v_score_bottom_outer])
            edgeCuts.append([v_score_right_inner, v_score_bottom_outer,
                             v_score_left_inner, v_score_bottom_outer])
            edgeCuts.append([v_score_left_inner, v_score_bottom_outer,
                             v_score_left_inner, v_score_bottom_inner])
            #report += "Adding horizontal rails only.\n"
        elif VERTICAL_EDGE_RAIL_WIDTH > 0.0:
            # VERTICAL edges only
            v_score_top_inner += V_SCORE_WIDTH * SCALE
            v_score_bottom_inner -= V_SCORE_WIDTH * SCALE
            v_score_top_inner += GAP_Y * SCALE
            v_score_bottom_inner -= GAP_Y * SCALE
            edgeCuts.append([v_score_left_outer, v_score_top_inner,
                             v_score_left_inner, v_score_top_inner])
            edgeCuts.append([v_score_left_inner, v_score_top_inner,
                             v_score_left_inner, v_score_bottom_inner])
            edgeCuts.append([v_score_left_inner, v_score_bottom_inner,
                             v_score_left_outer, v_score_bottom_inner])
            edgeCuts.append([v_score_left_outer, v_score_bottom_inner,
                             v_score_left_outer, v_score_top_inner])
            edgeCuts.append([v_score_right_inner, v_score_top_inner,
                             v_score_right_outer, v_score_top_inner])
            edgeCuts.append([v_score_right_outer, v_score_top_inner,
                             v_score_right_outer, v_score_bottom_inner])
            edgeCuts.append([v_score_right_outer, v_score_bottom_inner,
                             v_score_right_inner, v_score_bottom_inner])
            edgeCuts.append([v_score_right_inner, v_score_bottom_inner,
                             v_score_right_inner, v_score_top_inner])
            #report += "Adding vertical rails only.\n"
        else:
            pass # report += "Adding no rails.\n"

        # Add rail cuts - if any
        for railCut in edgeCuts:
            add_edge(board, [railCut[:2], railCut[2:]], cutWidth)

        # Re-calculate board dimensions with new edge cuts
        panelBounds = get_edge_bounds(get_edge_shapes(board))
        panelWidth = panelBounds[2] - panelBounds[0]
        panelHeight = panelBounds[3] - panelBounds[1]
        panelCenter = pcbnew.VECTOR2I((panelBounds[0] + panelBounds[2]) // 2, (panelBounds[1] + panelBounds[3]) // 2)

        # Absolute edges of v-scoring
        vscore_top = (
            panelCenter.y
            - panelHeight / 2
            - V_SCORE_LINE_LENGTH_BEYOND_BOARD * SCALE
        )
        vscore_bottom = (
            panelCenter.y
            + panelHeight / 2
            + V_SCORE_LINE_LENGTH_BEYOND_BOARD * SCALE
        )
        vscore_right = (
            panelCenter.x
            + panelWidth / 2
            + V_SCORE_LINE_LENGTH_BEYOND_BOARD * SCALE
        )
        vscore_left = (
            panelCenter.x
            - panelWidth / 2
            - V_SCORE_LINE_LENGTH_BEYOND_BOARD * SCALE
        )

        # Find the strips between the boards, rails and spacer. Each strip contains a v-score or a gap
        columnStrips = [[columnLeft[x - 1] + singleWidth, columnLeft[x]] for x in range(1, NUM_X)]
        rightStrips = []
        if VERTICAL_EDGE_RAIL_WIDTH > 0.0:
            columnStrips.insert(0, [int(v_score_left_inner), arrayLeft])
            rightStrips.append([arrayRight, int(v_score_right_inner)])

        # Vertical v-scores
        # Add v-scores only if vertical gaps (running top to bottom, defined in X)
        # are <= V_SCORE_WIDTH. Unless REMOVE_RIGHT is true.
        gapsX = []
        if GAP_X <= V_SCORE_WIDTH:
            strips = [Strip(True, low, high) for low, high in columnStrips + rightStrips]
        else:
            gapsX = list(columnStrips)
            strips = []
            if REMOVE_RIGHT:
                strips = [Strip(True, low, high) for low, high in rightStrips]
            else:
                gapsX += rightStrips
        v_score_x = [strip.center() for strip in strips]

        for x_loc in v_score_x:
            v_score_line = pcbnew.PCB_SHAPE(board)
            v_score_line.SetStart(pcbnew.VECTOR2I(int(x_loc), int(vscore_top)))
            v_score_line.SetEnd(pcbnew.VECTOR2I(int(x_loc), int(vscore_bottom)))
            v_score_line.SetLayer(vScoreLayerNumber)
            v_score_line.SetWidth(int(V_SCORE_WIDTH * SCALE))
            board.Add(v_score_line)
            v_score_text = pcbnew.PCB_TEXT(board)
            v_score_text.SetText(V_SCORE_TEXT)
            v_score_text.SetHorizJustify(pcbnew.GR_TEXT_H_ALIGN_LEFT)
            v_score_text.SetPosition(
                pcbnew.VECTOR2I(int(x_loc), int(vscore_top - V_SCORE_TEXT_SIZE * SCALE))
            )
            v_score_text.SetTextSize(
                pcbnew.VECTOR2I(SCALE * V_SCORE_TEXT_SIZE, SCALE * V_SCORE_TEXT_SIZE)
            )
            v_score_text.SetLayer(vScoreTextLayerNumber)
            v_score_text.SetTextAngle(pcbnew.EDA_ANGLE(900, pcbnew.TENTHS_OF_A_DEGREE_T))
            board.Add(v_score_text)

        # Horizontal v-scores
        # Add v-scores only if the horizontal gaps (running left to right, defined in Y)
        # are <= V_SCORE_WIDTH. Ignore for larger gaps.
        gapsY = []
        if EXPOSED_EDGE and (NUM_Y == 2):
            rowStrips = [[spacerBottom, rowTop[0]], [rowTop[1] + singleHeight, spacerTop]]
        else:
            rowStrips = [[rowTop[y] + singleHeight, rowTop[y - 1]] for y in range(1, NUM_Y)]
            if HORIZONTAL_EDGE_RAIL_WIDTH > 0.0:
                rowStrips.insert(0, [int(v_score_top_inner), arrayTop])
                rowStrips.append([arrayBottom, int(v_score_bottom_inner)])
        if GAP_Y <= V_SCORE_WIDTH:
            horizontalStrips = [Strip(False, low, high) for low, high in rowStrips]
        else:
            horizontalStrips = []
            gapsY = rowStrips
        v_score_y = [strip.center() for strip in horizontalStrips]
        strips += horizontalStrips

        for y_loc in v_score_y:
            v_score_line = pcbnew.PCB_SHAPE(board)
            v_score_line.SetStart(pcbnew.VECTOR2I(int(vscore_left), int(y_loc)))
            v_score_line.SetEnd(pcbnew.VECTOR2I(int(vscore_right), int(y_loc)))
            v_score_line.SetLayer(vScoreLayerNumber)
            v_score_line.SetWidth(int(V_SCORE_WIDTH * SCALE))
            board.Add(v_score_line)
            v_score_text = pcbnew.PCB_TEXT(board)
            v_score_text.SetText(V_SCORE_TEXT)
            v_score_text.SetHorizJustify(pcbnew.GR_TEXT_H_ALIGN_RIGHT)
            v_score_text.SetPosition(
                pcbnew.VECTOR2I(int(vscore_left - V_SCORE_TEXT_SIZE * SCALE), int(y_loc))
            )
            v_score_text.SetTextSize(
                pcbnew.VECTOR2I(SCALE * V_SCORE_TEXT_SIZE, SCALE * V_SCORE_TEXT_SIZE)
            )
            v_score_text.SetLayer(vScoreTextLayerNumber)
            v_score_text.SetTextAngle(pcbnew.EDA_ANGLE(0, pcbnew.TENTHS_OF_A_DEGREE_T))
            board.Add(v_score_text)

        # Add route out text
        route_outs = [[(low + high) // 2, arrayCenter.y, 900] for low, high in gapsX]
        route_outs += [[arrayCenter.x, (low + high) // 2, 0] for low, high in gapsY]
        for pos in route_outs:
            route_text = pcbnew.PCB_TEXT(board)
            route_text.SetText("ROUTE OUT")
            route_text.SetTextSize(pcbnew.VECTOR2I(SCALE * V_SCORE_TEXT_SIZE, SCALE * V_SCORE_TEXT_SIZE))
            route_text.SetLayer(vScoreLayerNumber)
            route_text.SetHorizJustify(pcbnew.GR_TEXT_H_ALIGN_CENTER)
            route_text.SetPosition(pcbnew.VECTOR2I(pos[0], pos[1]))
            route_text.SetTextAngle(pcbnew.EDA_ANGLE(pos[2], pcbnew.TENTHS_OF_A_DEGREE_T))
            board.Add(route_text)

        # Add Do Not Remove text on exposed edge panel
        if EXPOSED_EDGE and (NUM_Y == 2):
            route_text = pcbnew.PCB_TEXT(board)
            route_text.SetText("DO NOT REMOVE")
            route_text.SetTextSize(pcbnew.VECTOR2I(SCALE * V_SCORE_TEXT_SIZE, SCALE * V_SCORE_TEXT_SIZE))
            route_text.SetLayer(vScoreTextLayerNumber)
            route_text.SetHorizJustify(pcbnew.GR_TEXT_H_ALIGN_CENTER)
            route_text.SetPosition(pcbnew.VECTOR2I(arrayCenter.x, arrayCenter.y))
            board.Add(route_text)

        # Add fiducials

        # Find the KiCad Fiducial footprints
        fiducialEnv = "KICAD{}_FOOTPRINT_DIR".format(kicadVersion)
        fiducialPath = os.getenv(fiducialEnv ) # This works when running the plugin inside KiCad
        if fiducialPath is not None:
            fiducialPath = os.path.join(fiducialPath,"Fiducial.pretty")
        else:
            fiducialPath = os.getenv('PYTHONHOME') # This works when running the panelizer manually in a KiCad Command Prompt
            if fiducialPath is not None:
                fiducialPath = os.path.join(fiducialPath,"..","share","kicad","footprints","Fiducial.pretty")

        if fiducialPath is None:
            report += "Could not find a path to Fiducial.pretty. Unable to add fiducials.\n"
            sysExit = 1
        else:
            fiducials = []
            if FIDUCIALS_LR:
                fiducials.append([
                    int(panelCenter.x - (panelWidth / 2 - VERTICAL_EDGE_RAIL_WIDTH * (1.0 - FIDUCIAL_POS) * SCALE)),
                    int(panelCenter.y + (panelHeight / 2 - (SCALE * FIDUCIAL_OFFSET_FROM_RAIL + SCALE * HORIZONTAL_EDGE_RAIL_WIDTH))),
                    FIDUCIAL_FOOTPRINT_BIG
                ])
                fiducials.append([
                    int(panelCenter.x - (panelWidth / 2 - VERTICAL_EDGE_RAIL_WIDTH * (1.0 - FIDUCIAL_POS) * SCALE)),
                    int(panelCenter.y - (panelHeight / 2 - (SCALE * FIDUCIAL_OFFSET_FROM_RAIL + SCALE * HORIZONTAL_EDGE_RAIL_WIDTH))),
                    FIDUCIAL_FOOTPRINT_SMALL
                ])
                fiducials.append([
                    int(panelCenter.x + (panelWidth / 2 - VERTICAL_EDGE_RAIL_WIDTH * (1.0 - FIDUCIAL_POS) * SCALE)),
                    int(panelCenter.y - (panelHeight / 2 - (SCALE * FIDUCIAL_OFFSET_FROM_RAIL + SCALE * HORIZONTAL_EDGE_RAIL_WIDTH))),
                    FIDUCIAL_FOOTPRINT_SMALL
                ])
            if FIDUCIALS_TB:
                fiducials.append([
                    int(panelCenter.x - (panelWidth / 2 - (SCALE * FIDUCIAL_OFFSET_FROM_RAIL + SCALE * VERTICAL_EDGE_RAIL_WIDTH))),
                    int(panelCenter.y + (panelHeight / 2 - HORIZONTAL_EDGE_RAIL_WIDTH * (1.0 - FIDUCIAL_POS) * SCALE)),
                    FIDUCIAL_FOOTPRINT_BIG
                ])
                fiducials.append([
                    int(panelCenter.x - (panelWidth / 2 - (SCALE * FIDUCIAL_OFFSET_FROM_RAIL + SCALE * VERTICAL_EDGE_RAIL_WIDTH))),
                    int(panelCenter.y - (panelHeight / 2 - HORIZONTAL_EDGE_RAIL_WIDTH * (1.0 - FIDUCIAL_POS) * SCALE)),
                    FIDUCIAL_FOOTPRINT_SMALL
                ])
                fiducials.append([
                    int(panelCenter.x + (panelWidth / 2 - (SCALE * FIDUCIAL_OFFSET_FROM_RAIL + SCALE * VERTICAL_EDGE_RAIL_WIDTH))),
                    int(panelCenter.y - (panelHeight / 2 - HORIZONTAL_EDGE_RAIL_WIDTH * (1.0 - FIDUCIAL_POS) * SCALE)),
                    FIDUCIAL_FOOTPRINT_SMALL
                ])
            for pos in fiducials:
                # Front / Top
                fiducial = pcbnew.FootprintLoad(fiducialPath, pos[2])
                fiducial.SetReference("") # Clear the reference silk
                fiducial.SetValue("")
                board.Add(fiducial)
                fiducial.SetPosition(pcbnew.VECTOR2I(pos[0], pos[1]))

                # Back / Bottom
                fiducial = pcbnew.FootprintLoad(fiducialPath, pos[2])
                fiducial.SetReference("") # Clear the reference silk
                fiducial.SetValue("")
                board.Add(fiducial)
                fiducial.SetPosition(pcbnew.VECTOR2I(pos[0], pos[1]))
                fiducial.Flip(pcbnew.VECTOR2I(pos[0], pos[1]), False)

        # Add text to rail
        if HORIZONTAL_EDGE_RAIL_TEXT: # Add text to bottom rail
            hrail_text = pcbnew.PCB_TEXT(board)
            hrail_text.SetText(HORIZONTAL_EDGE_RAIL_TEXT)
            hrail_text.SetTextSize(pcbnew.VECTOR2I(int(SCALE * RAIL_TEXT_SIZE), int(SCALE * RAIL_TEXT_SIZE)))
            hrail_text.SetLayer(pcbnew.F_SilkS)
            hrail_text.SetHorizJustify(pcbnew.GR_TEXT_H_ALIGN_LEFT)
            hrail_text.SetPosition(
                pcbnew.VECTOR2I(
                    int(panelCenter.x - (panelWidth / 2 - VERTICAL_EDGE_RAIL_WIDTH * SCALE - SCALE * FIDUCIAL_OFFSET_FROM_RAIL * 2)),
                    int(panelCenter.y + (panelHeight / 2 - HORIZONTAL_EDGE_RAIL_WIDTH / 2 * SCALE))
                )
            )
            board.Add(hrail_text)

        if VERTICAL_EDGE_RAIL_TEXT: # Add text to left rail
            vrail_text = pcbnew.PCB_TEXT(board)
            vrail_text.SetText(VERTICAL_EDGE_RAIL_TEXT)
            vrail_text.SetTextSize(pcbnew.VECTOR2I(int(SCALE * RAIL_TEXT_SIZE), int(SCALE * RAIL_TEXT_SIZE)))
            vrail_text.SetLayer(pcbnew.F_SilkS)
            vrail_text.SetHorizJustify(pcbnew.GR_TEXT_H_ALIGN_LEFT)
            vrail_text.SetPosition(
                pcbnew.VECTOR2I(
                    int(panelCenter.x - (panelWidth / 2 - VERTICAL_EDGE_RAIL_WIDTH / 2 * SCALE)),
                    int(panelCenter.y - (panelHeight / 2 - HORIZONTAL_EDGE_RAIL_WIDTH * SCALE - SCALE * FIDUCIAL_OFFSET_FROM_RAIL * 2))
                )
            )
            vrail_text.SetTextAngle(pcbnew.EDA_ANGLE(-900, pcbnew.TENTHS_OF_A_DEGREE_T))  # rotate if on vrail
            board.Add(vrail_text)

        # Add title text to rail
        TITLE_TEXT = ""
        if board.GetTitleBlock().GetTitle():
            TITLE_TEXT += str(board.GetTitleBlock().GetTitle())

        if board.GetTitleBlock().GetRevision():
            TITLE_TEXT += " Rev. " + str(board.GetTitleBlock().GetRevision())

        if board.GetTitleBlock().GetDate():
            TITLE_TEXT += ", " + str(board.GetTitleBlock().GetDate())

        if board.GetTitleBlock().GetCompany():
            TITLE_TEXT += " (c) " + str(board.GetTitleBlock().GetCompany())

        if TITLE_TEXT == "":
            TITLE_TEXT = os.path.split(panelOutputFile)[1] # Default to the panel filename

        if TITLE_X: # Add text to top rail
            titleblock_text = pcbnew.PCB_TEXT(board)
            titleblock_text.SetText(TITLE_TEXT)
            titleblock_text.SetTextSize(pcbnew.VECTOR2I(int(SCALE * RAIL_TEXT_SIZE), int(SCALE * RAIL_TEXT_SIZE)))
            titleblock_text.SetLayer(pcbnew.F_SilkS)
            titleblock_text.SetHorizJustify(pcbnew.GR_TEXT_H_ALIGN_LEFT)
            titleblock_text.SetPosition(
                pcbnew.VECTOR2I(
                    int(panelCenter.x - (panelWidth / 2 - VERTICAL_EDGE_RAIL_WIDTH * SCALE - SCALE * FIDUCIAL_OFFSET_FROM_RAIL * 2)),
                    int(panelCenter.y - (panelHeight / 2 - HORIZONTAL_EDGE_RAIL_WIDTH / 2 * SCALE))
                )
            )
            board.Add(titleblock_text)

        if TITLE_Y: # Add text to right rail
            titleblock_text = pcbnew.PCB_TEXT(board)
            titleblock_text.SetText(TITLE_TEXT)
            titleblock_text.SetTextSize(pcbnew.VECTOR2I(int(SCALE * RAIL_TEXT_SIZE), int(SCALE * RAIL_TEXT_SIZE)))
            titleblock_text.SetLayer(pcbnew.F_SilkS)
            titleblock_text.SetHorizJustify(pcbnew.GR_TEXT_H_ALIGN_LEFT)
            titleblock_text.SetPosition(
                pcbnew.VECTOR2I(
                    int(panelCenter.x + (panelWidth / 2 - VERTICAL_EDGE_RAIL_WIDTH / 2 * SCALE)),
                    int(panelCenter.y - (panelHeight / 2 - HORIZONTAL_EDGE_RAIL_WIDTH * SCALE - SCALE * FIDUCIAL_OFFSET_FROM_RAIL * 2))
                )
            )
            titleblock_text.SetTextAngle(pcbnew.EDA_ANGLE(-900, pcbnew.TENTHS_OF_A_DEGREE_T))
            board.Add(titleblock_text)

        # If rails are present but don't contain copper or silk, add something so JLCPCB picks up the correct panel size
        # Bottom Edge
        if (HORIZONTAL_EDGE_RAIL_WIDTH > 0.0) and (not FIDUCIALS_TB) and (not HORIZONTAL_EDGE_RAIL_TEXT):
            hrail_text = pcbnew.PCB_TEXT(board)
            hrail_text.SetText(EMPTY_EDGE_TEXT)
            hrail_text.SetTextSize(pcbnew.VECTOR2I(int(SCALE * RAIL_TEXT_SIZE), int(SCALE * RAIL_TEXT_SIZE)))
            hrail_text.SetLayer(pcbnew.F_SilkS)
            hrail_text.SetHorizJustify(pcbnew.GR_TEXT_H_ALIGN_LEFT)
            hrail_text.SetPosition(
                pcbnew.VECTOR2I(
                    int(panelCenter.x - (panelWidth / 2 - VERTICAL_EDGE_RAIL_WIDTH * SCALE - SCALE * FIDUCIAL_OFFSET_FROM_RAIL * 2)),
                    int(panelCenter.y + (panelHeight / 2 - HORIZONTAL_EDGE_RAIL_WIDTH / 2 * SCALE))
                )
            )
            board.Add(hrail_text)
        # Top Edge
        if (HORIZONTAL_EDGE_RAIL_WIDTH > 0.0) and (not FIDUCIALS_TB) and (not TITLE_X):
            titleblock_text = pcbnew.PCB_TEXT(board)
            titleblock_text.SetText(EMPTY_EDGE_TEXT)
            titleblock_text.SetTextSize(pcbnew.VECTOR2I(int(SCALE * RAIL_TEXT_SIZE), int(SCALE * RAIL_TEXT_SIZE)))
            titleblock_text.SetLayer(pcbnew.F_SilkS)
            titleblock_text.SetHorizJustify(pcbnew.GR_TEXT_H_ALIGN_LEFT)
            titleblock_text.SetPosition(
                pcbnew.VECTOR2I(
                    int(panelCenter.x - (panelWidth / 2 - VERTICAL_EDGE_RAIL_WIDTH * SCALE - SCALE * FIDUCIAL_OFFSET_FROM_RAIL * 2)),
                    int(panelCenter.y - (panelHeight / 2 - HORIZONTAL_EDGE_RAIL_WIDTH / 2 * SCALE))
                )
            )
            board.Add(titleblock_text)
        # Left Edge
        if (VERTICAL_EDGE_RAIL_WIDTH > 0.0) and (not FIDUCIALS_LR) and (not VERTICAL_EDGE_RAIL_TEXT):
            vrail_text = pcbnew.PCB_TEXT(board)
            vrail_text.SetText(EMPTY_EDGE_TEXT)
            vrail_text.SetTextSize(pcbnew.VECTOR2I(int(SCALE * RAIL_TEXT_SIZE), int(SCALE * RAIL_TEXT_SIZE)))
            vrail_text.SetLayer(pcbnew.F_SilkS)
            vrail_text.SetHorizJustify(pcbnew.GR_TEXT_H_ALIGN_LEFT)
            vrail_text.SetPosition(
                pcbnew.VECTOR2I(
                    int(panelCenter.x - (panelWidth / 2 - VERTICAL_EDGE_RAIL_WIDTH / 2 * SCALE)),
                    int(panelCenter.y - (panelHeight / 2 - HORIZONTAL_EDGE_RAIL_WIDTH * SCALE - SCALE * FIDUCIAL_OFFSET_FROM_RAIL * 2))
                )
            )
            vrail_text.SetTextAngle(pcbnew.EDA_ANGLE(-900, pcbnew.TENTHS_OF_A_DEGREE_T))  # rotate if on vrail
            board.Add(vrail_text)
        # Right Edge
        if (VERTICAL_EDGE_RAIL_WIDTH > 0.0) and (not FIDUCIALS_LR) and (not TITLE_Y):
            titleblock_text = pcbnew.PCB_TEXT(board)
            titleblock_text.SetText(EMPTY_EDGE_TEXT)
            titleblock_text.SetTextSize(pcbnew.VECTOR2I(int(SCALE * RAIL_TEXT_SIZE), int(SCALE * RAIL_TEXT_SIZE)))
            titleblock_text.SetLayer(pcbnew.F_SilkS)
            titleblock_text.SetHorizJustify(pcbnew.GR_TEXT_H_ALIGN_LEFT)
            titleblock_text.SetPosition(
                pcbnew.VECTOR2I(
                    int(panelCenter.x + (panelWidth / 2 - VERTICAL_EDGE_RAIL_WIDTH / 2 * SCALE)),
                    int(panelCenter.y - (panelHeight / 2 - HORIZONTAL_EDGE_RAIL_WIDTH * SCALE - SCALE * FIDUCIAL_OFFSET_FROM_RAIL * 2))
                )
            )
            titleblock_text.SetTextAngle(pcbnew.EDA_ANGLE(-900, pcbnew.TENTHS_OF_A_DEGREE_T))
            board.Add(titleblock_text)

        # Mark the corners of the panel. JLCPCB appear to calculate the panel size from the extremes of the copper
        # and silk, not the edge cuts. Without rails, the corners are on the boards themselves - so don't mark those
        if HORIZONTAL_EDGE_RAIL_WIDTH > 0.0 or VERTICAL_EDGE_RAIL_WIDTH > 0.0:
            for x, directionX in ((panelBounds[0], 1), (panelBounds[2], -1)):
                for y, directionY in ((panelBounds[1], 1), (panelBounds[3], -1)):
                    add_corner_mark(board, x, y, directionX, directionY, CORNER_MARK_SIDE * SCALE)

        # Finally, refill the zones
        # This prevents the badness reported in #21
        # Do this before joining the boards together and renaming the nets, so that the fills
        # still respect the outline of each individual board and the net classes
        report += "Zones refilled by Panelizer.\n"
        # The connectivity needs to include the new items. Without this, inner layer zones can flood over
        # through-hole pads on other nets (pads set to "F.Cu, B.Cu and connected layers")
        board.BuildConnectivity()
        fillGroups = min(MAX_FILL_GROUPS, len(boardItems))
        for group in range(fillGroups):
            first = (group * len(boardItems) // fillGroups) + 1
            last = (group + 1) * len(boardItems) // fillGroups
            zones = [item for n in range(first, last + 1) for item in boardItems[n] if isinstance(item, pcbnew.ZONE)]
            if len(zones) > 0:
                progress(15 + (70 * (first - 1) // len(boardItems)), "Filling the zones on PCB{} of {}".format(
                    " {}".format(first) if first == last else "s {} to {}".format(first, last), len(boardItems)))
                fill_zones(board, zones)

        # Join the boards and rails together to form a one-piece panel
        progress(85, "Joining the PCBs together")
        join_edge_cuts(board, strips, cutWidth)
        pieces = count_panel_pieces(board)
        if pieces == 1:
            report += "The panel edge cuts form a single piece.\n"
        elif pieces == 0:
            report += "Warning: the panel edge cuts are not valid closed outlines. Please check the edge cuts on the original board.\n"
            sysExit = 1
        else:
            report += "Warning: the panel is in {} separate pieces. Boards can only be joined where they have straight edges along the v-scores.\n".format(pieces)
            sysExit = 1

        # The zone fills were previously limited by the edge cuts on each side of the v-score.
        # Add rule areas so nothing changes if the zones are refilled by the user, DRC or when plotting.
        if len(list(board.Zones())) > 0:
            for strip in strips:
                low = strip.sides[0] - board.GetDesignSettings().m_CopperEdgeClearance
                high = strip.sides[1] + board.GetDesignSettings().m_CopperEdgeClearance
                if strip.vertical:
                    add_no_pour_area(board, [low, panelBounds[1], high, panelBounds[3]], V_SCORE_TEXT)
                else:
                    add_no_pour_area(board, [panelBounds[0], low, panelBounds[2], high], V_SCORE_TEXT)

        # Give the nets and components on each board unique names
        progress(87, "Renaming the nets and components")
        netRenames = []
        for n, items in boardItems.items():
            netRenames.append(lambda name, n=n: apply_pattern(RENAME_NET, n, name))
            rename_nets(board, items, netRenames[-1])
            for item in items:
                if isinstance(item, pcbnew.FOOTPRINT):
                    rename_reference(board, item, lambda name, n=n: apply_pattern(RENAME_REF, n, name))

        # Save output
        progress(90, "Saving the panel")
        board.SetFileName(panelOutputFile)
        board.Save(panelOutputFile)

        # Saving the board also saves the project. Add the renamed nets to the net classes
        rename_net_classes(board, os.path.splitext(panelOutputFile)[0] + ".kicad_pro", netRenames)

        progress(100, "Panel complete")

        # Warn if panel is under 70x70mm
        if panelWidth / SCALE < 70 or panelHeight / SCALE < 70:
            report += "Warning: panel is under 70x70mm. It may be too small to v-score.\n"
            sysExit = 1

        # Add ordering instructions:
        if ordering is None:
            report += "\nOrdering Instructions:\n"
            report += (
                "Panel dimensions: "
                + "{:.2f} x ".format(panelWidth / SCALE)
                + "{:.2f} mm.\n".format(panelHeight / SCALE)
            )
            if controlledImpedance is not None:
                report += controlledImpedance + "\n"
            if material is not None:
                report += material + "\n"
            if solderMask is None:
                solderMask = "Solder Mask: Red (Default)"
            report += solderMask + "\n"
            if silkscreen is None:
                silkscreen = "Silkscreen: White (Default)"
            report += silkscreen + "\n"
            if copperLayers is None:
                copperLayers = "Layers: 2 (Default)"
            report += copperLayers + "\n"
            if finish is None:
                finish = "Finish: HASL Lead-free (Default)"
            report += finish + "\n"
            if thickness is None:
                thickness = "Thickness: 1.6mm (Default)"
            report += thickness + "\n"
            if copperWeight is None:
                copperWeight = "Copper weight: 1oz (Default)"
            report += copperWeight + "\n"
            if minTrackWidth < INVALID_WIDTH:
                report += "Minimum track width: {:.2f}mm ({:.2f}mil)\n".format(
                    float(minTrackWidth) / SCALE, float(minTrackWidth) * 1000 / (SCALE * 25.4))
            if minViaDrill < INVALID_WIDTH:
                report += "Minimum via drill: {:.2f}mm ({:.2f}mil)\n".format(
                    float(minViaDrill) / SCALE, float(minViaDrill) * 1000 / (SCALE * 25.4))
            if orderingExtras is not None:
                report += orderingExtras
        else:
            try:
                defaultsUsed = False
                with open(ordering, 'w') as oi:
                    oi.write("Ordering Instructions:\n")
                    oi.write(
                        "Panel dimensions: "
                        + "{:.2f} x ".format(panelWidth / SCALE)
                        + "{:.2f} mm.\n".format(panelHeight / SCALE)
                    )
                    if controlledImpedance is not None:
                        oi.write(controlledImpedance + "\n")
                    if material is not None:
                        oi.write(material + "\n")
                    if solderMask is None:
                        defaultsUsed = True
                        solderMask = "Solder Mask: Red (Default)"
                    oi.write(solderMask + "\n")
                    if silkscreen is None:
                        defaultsUsed = True
                        silkscreen = "Silkscreen: White (Default)"
                    oi.write(silkscreen + "\n")
                    if copperLayers is None:
                        defaultsUsed = True
                        copperLayers = "Layers: 2 (Default)"
                    oi.write(copperLayers + "\n")
                    if finish is None:
                        defaultsUsed = True
                        finish = "Finish: HASL Lead-free (Default)"
                    oi.write(finish + "\n")
                    if thickness is None:
                        defaultsUsed = True
                        thickness = "Thickness: 1.6mm (Default)"
                    oi.write(thickness + "\n")
                    if copperWeight is None:
                        defaultsUsed = True
                        copperWeight = "Copper weight: 1oz (Default)"
                    oi.write(copperWeight + "\n")
                    if minTrackWidth < INVALID_WIDTH:
                        oi.write("Minimum track width: {:.2f}mm ({:.2f}mil)\n".format(
                            float(minTrackWidth) / SCALE, float(minTrackWidth) * 1000 / (SCALE * 25.4)))
                    if minViaDrill < INVALID_WIDTH:
                        oi.write("Minimum via drill: {:.2f}mm ({:.2f}mil)\n".format(
                            float(minViaDrill) / SCALE, float(minViaDrill) * 1000 / (SCALE * 25.4)))
                    if orderingExtras is not None:
                        oi.write(orderingExtras)
                    if defaultsUsed:
                        report += "Warning: Ordering Instructions contains default values.\n"
                        sysExit = 1
            except Exception as e:
                # Don't throw exception if we can't save ordering instructions
                pass

        if len(prodIDs) > 0:
            emptyProdIDs = {}
            for prodID in prodIDs:
                if (prodID[0] == '') or (prodID[0] == ' '):
                    if prodID[1] not in emptyProdIDs:
                        emptyProdIDs[prodID[1]] = 1
                    else:
                        emptyProdIDs[prodID[1]] = emptyProdIDs[prodID[1]] + 1
            if len(emptyProdIDs) > 0:
                refs = ""
                for ref, num in emptyProdIDs.items():
                    if refs == "":
                        refs += ref
                    else:
                        refs += "," + ref
                if wx.GetApp() is not None:
                    resp = wx.MessageBox("Empty (undefined) PROD_IDs found!\n" + refs,
                                'Warning', wx.OK | wx.ICON_WARNING)
                report += "Empty (undefined) PROD_IDs found: " + refs + "\n"
                sysExit = 1

        report += "\nTo repeat from the command line, type: " + commandLine + "\n"
        report += "Ensure the PCB Editor is closed when running from the command line.\n"

        if sysExit < 0:
            sysExit = 0

        return sysExit, report

    def startPanelizerCommand(self, command, board=None, ordering=None, logger=None, progress=None):

        parser = self.args_parse(command)

        sysExit, report = self.startPanelizer(parser, board, ordering, logger, progress)

        return sysExit, report

if __name__ == '__main__':

    # Hide the wxWidgets debug messages: "Adding duplicate image handler for..."
    wx.Log.SetLogLevel(wx.LOG_Message)

    panelizer = Panelizer()

    if len(sys.argv) < 2:
        parser = panelizer.args_parse(['-h']) # Test args: e.g. ['-p','<path to board>','--numx','3','--numy','3']
    else:
        parser = panelizer.args_parse(sys.argv[1:]) #Parse the args

    sysExit, report = panelizer.startPanelizer(parser, progress=print_progress)

    print(report)

    sys.exit(sysExit)
