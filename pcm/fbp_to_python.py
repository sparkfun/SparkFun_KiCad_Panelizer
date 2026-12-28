"""
    Convert a wxFormBuilder project (.fbp) into Python - without needing wxFormBuilder

    build.py uses this to create dialog_text_base.py from text_dialog.fbp. You can also run it directly:
        python fbp_to_python.py text_dialog.fbp dialog_text_base.py

    This only supports the widgets and settings needed by the panelizer dialog. The code it generates matches
    wxFormBuilder 3.10.1. If the .fbp contains anything else, it raises an FbpError. It never ignores something
    which wxFormBuilder would have included.

    To add a new type of widget: add it to WIDGETS, and to widget_settings if it has any settings of its own.
    To add a new event: add it to EVENTS.
"""

import re
import sys
import xml.etree.ElementTree as ET

HEADER = """\
###########################################################################
## Python code generated from {} by pcm/fbp_to_python.py
##
## PLEASE DO *NOT* EDIT THIS FILE!
###########################################################################
"""

FILE_VERSION = ("1", "16") # wxFormBuilder 3.10

# The arguments for each type of widget - after the parent and ID, and before the style
WIDGETS = {
    "wxBitmapButton": ["bitmap"],
    "wxButton": ["label"],
    "wxCheckBox": ["label"],
    "wxGrid": [],
    "wxNotebook": [],
    "wxRadioButton": ["label"],
    "wxStaticText": ["label"],
    "wxTextCtrl": ["value"],
}
SIZERS = ["wxBoxSizer", "wxStaticBoxSizer", "wxFlexGridSizer"]
FORMS = ["Dialog", "Panel"]

EVENTS = {
    "OnButtonClick": "wx.EVT_BUTTON",
    "OnCheckBox": "wx.EVT_CHECKBOX",
    "OnGridCellLeftClick": "wx.grid.EVT_GRID_CELL_LEFT_CLICK",
    "OnInitDialog": "wx.EVT_INIT_DIALOG",
    "OnRadioButton": "wx.EVT_RADIOBUTTON",
    "OnText": "wx.EVT_TEXT",
    "OnTextEnter": "wx.EVT_TEXT_ENTER",
}

# Project settings which change the generated code. We only support these values
PROJECT_SETTINGS = {
    "code_generation": "Python", "disconnect_python_events": "0", "encoding": "UTF-8",
    "indent_with_spaces": "1", "internationalize": "1", "skip_python_events": "0",
}

# Settings which wxFormBuilder would include in the code, but we do not. These need to be blank (or 0)
UNSUPPORTED = [
    "aui_managed", "auth_needed", "bg", "bitmapsize", "cell_bg", "cell_font", "cell_text", "column_sizes", "context_help",
    "extra_style", "fg", "font", "grid_line_color", "label_bg", "label_font", "label_text", "markup", "row_label_values",
    "row_sizes", "window_extra_style", "window_name",
]

class FbpError(Exception):
    pass

class Item():
    """An object from the .fbp file"""
    def __init__(self, element, parent=None):
        self.type = element.get("class")
        self.parent = parent
        self.properties = {p.get("name"): p.text or "" for p in element.findall("property")}
        self.events = [(e.get("name"), e.text) for e in element.findall("event") if e.text]
        self.children = [Item(child, self) for child in element.findall("object")]
        self.name = self.properties.get("name", "")

        if parent is not None:
            for key in UNSUPPORTED:
                if self.properties.get(key, "") not in ("", "0"):
                    raise FbpError("{} has '{}' set to '{}'. That setting is not supported".format(self, key, self[key]))
            if "[" in self.name:
                raise FbpError("{}: arrays of widgets are not supported".format(self))

    def __str__(self):
        return "{} {}".format(self.type, self.name).strip()

    def __getitem__(self, key):
        if key not in self.properties:
            raise FbpError("{} has no '{}' setting. Was the .fbp saved by a different version of wxFormBuilder?".format(self, key))
        return self.properties[key]

    def all(self):
        """This object, and everything inside it"""
        yield self
        for child in self.children:
            yield from child.all()

    # Convert each type of setting into Python

    def text(self, key):
        """Text the user will see. Can be translated"""
        value = self[key]
        if value == "":
            return "wx.EmptyString"
        for character, escaped in (("\\", "\\\\"), ('"', '\\"'), ("\t", "\\t"), ("\r", "\\r"), ("\n", "\\n")):
            value = value.replace(character, escaped)
        return '_(u"{}")'.format(value)

    def flags(self, key):
        """One or more flags: wxALL|wxEXPAND"""
        return re.sub(r'(^|\|)\s*wx', r'\1wx.', self[key]) or "0"

    def size(self, key, kind="Size"):
        value = self[key]
        if value == "":
            return "wx.DefaultSize" if kind == "Size" else "wx.DefaultPosition"
        return "wx.{}( {} )".format(kind, value)

    def boolean(self, key):
        return str(self[key] != "0")

    def id(self):
        if not self["id"].startswith("wxID_"):
            raise FbpError("{} has the ID '{}'. Only the standard wxID_ IDs are supported".format(self, self["id"]))
        return self["id"].replace("wx", "wx.", 1)

    def style(self):
        return self.flags("style") + ("|" + self.flags("window_style") if self["window_style"] else "")

    def is_set(self, key):
        return self[key] not in ("", "-1,-1")

    def window(self):
        """The Python name of the window which contains this object"""
        parent = self.parent
        while parent.type not in FORMS:
            if parent.type == "wxStaticBoxSizer" and parent["parent"] == "1":
                return parent.name + ".GetStaticBox()"
            if parent.type in WIDGETS:
                return "self." + parent.name
            parent = parent.parent
        return "self"

class Writer():
    def __init__(self):
        self.lines = []

    def write(self, indent, *lines):
        for line in lines:
            self.lines.append(("    " * indent + line) if line else "")

    def form(self, form):
        if form.type not in FORMS:
            raise FbpError("{}: only dialogs and panels are supported".format(form))
        # The subclass setting is "name; header; forward_declare"
        base = form["subclass"].split(";")[0].strip() or ("wx." + form.type)
        line = "#" * 75
        self.write(0, line, "## Class " + form.name, line, "", "class {} ( {} ):".format(form.name, base), "")

        args = [form.id(), form.size("pos", "Point"), form.size("size")]
        if form.type == "Dialog":
            self.write(1, "def __init__( self, parent ):")
            self.write(2, "{}.__init__ ( self, parent, id = {}, title = {}, pos = {}, size = {}, style = {} )".format(
                base, args[0], form.text("title"), args[1], args[2], form.style()), "")
            self.write(2, "self.SetSizeHints( {}, {} )".format(form.size("minimum_size"), form.size("maximum_size")))
        else:
            self.write(1, "def __init__( self, parent, id = {}, pos = {}, size = {}, style = {}, name = wx.EmptyString ):".format(
                *args, form.flags("window_style")))
            self.write(2, "{}.__init__ ( self, parent, id = id, pos = pos, size = size, style = style, name = name )".format(base), "")
        settings = self.common_settings(form, "self")
        if form.type == "Panel":
            settings += self.size_settings(form, "self")
        self.write(2, *settings)
        if settings or form.type == "Dialog":
            self.write(2, "")

        for child in form.children:
            if child.type not in SIZERS:
                raise FbpError("{}: expected a sizer inside {}".format(child, form))
            self.sizer(child)
            self.write(2, "self.SetSizer( {} )".format(child.name), "self.Layout()")
            if not form.is_set("size"):
                self.write(2, "{}.Fit( self )".format(child.name))
        if form.type == "Dialog" and form["center"]:
            self.write(2, "", "self.Centre( {} )".format(form.flags("center")))

        events = [(item, event, handler) for item in form.all() for event, handler in item.events]
        if events:
            self.write(2, "", "# Connect Events")
        for item, event, handler in events:
            if event not in EVENTS:
                raise FbpError("{}: the event {} is not supported".format(item, event))
            self.write(2, "{}.Bind( {}, self.{} )".format("self" if item is form else "self." + item.name, EVENTS[event], handler))

        self.write(1, "", "def __del__( self ):", "    pass", "")
        if events:
            self.write(1, "", "# Virtual event handlers, override them in your derived class")
            handlers = []
            for i, (_, _, handler) in enumerate(events):
                if handler not in handlers: # Widgets can share a handler
                    self.write(1, "def {}( self, event ):".format(handler), "    pass")
                    handlers.append(handler)
                if i < len(events) - 1:
                    self.write(1, "")
            self.write(1, "")
        self.write(0, "")

    def sizer(self, sizer):
        if sizer.type == "wxBoxSizer":
            self.write(2, "{} = wx.BoxSizer( {} )".format(sizer.name, sizer.flags("orient")), "")
        elif sizer.type == "wxStaticBoxSizer":
            self.write(2, "{} = wx.StaticBoxSizer( wx.StaticBox( {}, {}, {} ), {} )".format(
                sizer.name, sizer.window(), sizer.id(), sizer.text("label"), sizer.flags("orient")), "")
        else:
            self.write(2, "{} = wx.FlexGridSizer( {}, {}, {}, {} )".format(
                sizer.name, sizer["rows"], sizer["cols"], sizer["vgap"], sizer["hgap"]))
            for key, method in (("growablecols", "AddGrowableCol"), ("growablerows", "AddGrowableRow")):
                self.write(2, *["{}.{}( {} )".format(sizer.name, method, index.strip()) for index in sizer[key].split(",") if index.strip()])
            self.write(2, "{}.SetFlexibleDirection( {} )".format(sizer.name, sizer.flags("flexible_direction")))
            self.write(2, "{}.SetNonFlexibleGrowMode( {} )".format(sizer.name, sizer.flags("non_flexible_grow_mode")), "")
        if sizer.is_set("minimum_size"):
            raise FbpError("{}: the minimum size of a sizer is not supported".format(sizer))

        for item in sizer.children:
            if item.type != "sizeritem" or len(item.children) != 1:
                raise FbpError("{}: unexpected {}".format(sizer, item))
            child = item.children[0]
            if child.type == "spacer":
                self.write(2, "")
                name = "( {}, {})".format(child["width"], child["height"])
            elif child.type in SIZERS:
                self.sizer(child)
                name = child.name
            else:
                self.widget(child)
                name = "self." + child.name
            self.write(2, "{}.Add( {}, {}, {}, {} )".format(sizer.name, name, item["proportion"], item.flags("flag"), item["border"]), "")
        self.write(2, "")

    def widget(self, widget):
        if widget.type not in WIDGETS:
            raise FbpError("{}: this type of widget is not supported".format(widget))
        if widget.children:
            raise FbpError("{}: widgets inside other widgets are not supported".format(widget))
        name = "self." + widget.name
        # Python code from wxFormBuilder uses a null bitmap. The bitmap needs to be set by the derived class
        args = ["wx.NullBitmap" if key == "bitmap" else widget.text(key) for key in WIDGETS[widget.type]]
        style = widget.flags("window_style") if widget.type == "wxGrid" else widget.style()
        if widget.type == "wxBitmapButton":
            style = "wx.BU_AUTODRAW|" + style
        self.write(2, "{} = {}( {} )".format(name, widget.type.replace("wx", "wx.grid." if widget.type == "wxGrid" else "wx.", 1), ", ".join(
            [widget.window(), widget.id()] + args + [widget.size("pos", "Point"), widget.size("size"), style])))
        self.write(2, *self.widget_settings(widget, name))
        settings = self.common_settings(widget, name) + self.size_settings(widget, name)
        if settings:
            self.write(2, *settings, "")
        if widget.type == "wxNotebook": # The pages are added by the derived class
            self.write(2, "")

    @staticmethod
    def common_settings(item, name):
        settings = []
        if item["enabled"] == "0":
            settings.append(name + ".Enable( False )")
        if item["hidden"] == "1":
            settings.append(name + ".Hide()")
        if item["tooltip"]:
            settings.append("{}.SetToolTip( {} )".format(name, item.text("tooltip")))
        return settings

    @staticmethod
    def size_settings(item, name):
        return ["{}.{}( {} )".format(name, method, item.size(key))
                for key, method in (("minimum_size", "SetMinSize"), ("maximum_size", "SetMaxSize")) if item.is_set(key)]

    @staticmethod
    def widget_settings(widget, name):
        """The settings which are specific to each type of widget"""
        if widget.type in ("wxButton", "wxBitmapButton"):
            return ["", name + ".SetDefault()"] if widget["default"] != "0" else []
        if widget.type == "wxCheckBox":
            return [name + ".SetValue(True)"] if widget["checked"] != "0" else []
        if widget.type == "wxRadioButton":
            return [name + ".SetValue( True )"] if widget["value"] != "0" else []
        if widget.type == "wxStaticText":
            return ["{}.Wrap( {} )".format(name, widget["wrap"]), ""]
        if widget.type == "wxTextCtrl":
            return ["{}.SetMaxLength( {} )".format(name, widget["maxlength"])] if widget["maxlength"] else []
        if widget.type != "wxGrid":
            return []

        labels = widget["col_label_values"]
        if "\\" in labels:
            raise FbpError("{}: escape sequences are not supported in the column labels".format(widget))
        code = ["", "# Grid", "CreateGrid( {}, {} )".format(widget["rows"], widget["cols"]),
                "EnableEditing( {} )".format(widget.boolean("editing")),
                "EnableGridLines( {} )".format(widget.boolean("grid_lines")),
                "EnableDragGridSize( {} )".format(widget.boolean("drag_grid_size")),
                "SetMargins( {}, {} )".format(widget["margin_width"], widget["margin_height"]),
                "", "# Columns"]
        code += ["AutoSizeColumns()"] if widget["autosize_cols"] != "0" else []
        code += ["EnableDragColMove( {} )".format(widget.boolean("drag_col_move")),
                 "EnableDragColSize( {} )".format(widget.boolean("drag_col_size"))]
        code += ['SetColLabelValue( {}, _(u"{}") )'.format(i, label) for i, label in enumerate(re.findall(r'"([^"]*)"', labels))]
        code += ["SetColLabelSize( {} )".format(widget["col_label_size"])] if widget["col_label_size"] else []
        code += ["SetColLabelAlignment( {}, {} )".format(widget.flags("col_label_horiz_alignment"), widget.flags("col_label_vert_alignment")),
                 "", "# Rows"]
        code += ["AutoSizeRows()"] if widget["autosize_rows"] != "0" else []
        code += ["EnableDragRowSize( {} )".format(widget.boolean("drag_row_size"))]
        code += ["SetRowLabelSize( {} )".format(widget["row_label_size"])] if widget["row_label_size"] else []
        code += ["SetRowLabelAlignment( {}, {} )".format(widget.flags("row_label_horiz_alignment"), widget.flags("row_label_vert_alignment")),
                 "", "# Label Appearance", "", "# Cell Defaults",
                 "SetDefaultCellAlignment( {}, {} )".format(widget.flags("cell_horiz_alignment"), widget.flags("cell_vert_alignment"))]
        return [line if line == "" or line.startswith("#") else name + "." + line for line in code]

def convert(fbp_file):
    """Return the Python code for the .fbp file"""
    try:
        root = ET.parse(fbp_file).getroot()
    except ET.ParseError as e:
        raise FbpError("{} is not a valid .fbp file: {}".format(fbp_file, e))
    version = root.find("FileVersion")
    version = (version.get("major"), version.get("minor")) if version is not None else ("?", "?")
    if version != FILE_VERSION:
        raise FbpError("the .fbp file version is {}. Expected {}. Was it saved by a different version of wxFormBuilder?".format(
            ".".join(version), ".".join(FILE_VERSION)))
    project = Item(root.find("object"))
    for key, value in PROJECT_SETTINGS.items():
        if project[key] != value:
            raise FbpError("the project setting '{}' is '{}'. Only '{}' is supported".format(key, project[key], value))

    imports = []
    for form in project.children:
        name, header = [part.strip() for part in (form["subclass"] + ";").split(";")[:2]]
        line = "from {} import {}".format(header, name)
        if name and header and line not in imports:
            imports.append(line)
    imports += ["import wx", "import wx.xrc"]
    if any(item.type == "wxGrid" for item in project.all()):
        imports.append("import wx.grid")

    writer = Writer()
    writer.write(0, *imports, "", "import gettext", "_ = gettext.gettext", "")
    for form in project.children:
        writer.form(form)
    return "\n".join(writer.lines) + "\n"

def update(fbp_file, python_file):
    """Update the Python file - if the code has changed. Returns True if it was updated"""
    code = convert(fbp_file)
    newline = None # Use the default for this operating system
    try:
        with open(python_file, encoding="utf-8", newline="") as f:
            existing = f.read()
        newline = "\r\n" if "\r\n" in existing else "\n" # Keep the existing line endings
        existing = existing.replace("\r\n", "\n")
        # Ignore the comments at the top of the file. They are different if wxFormBuilder created it
        if re.sub(r'\A(#.*\n|\n)*', "", existing) == code:
            return False
    except FileNotFoundError:
        pass
    with open(python_file, "w", encoding="utf-8", newline=newline) as f:
        f.write("# -*- coding: utf-8 -*-\n\n" + HEADER.format(re.split(r'[\\/]', str(fbp_file))[-1]) + "\n" + code)
    return True

if __name__ == '__main__':
    if len(sys.argv) != 3:
        sys.exit("Usage: python fbp_to_python.py <input .fbp> <output .py>")
    try:
        print("Updated" if update(sys.argv[1], sys.argv[2]) else "No change")
    except FbpError as e:
        sys.exit("Error: {}".format(e))
