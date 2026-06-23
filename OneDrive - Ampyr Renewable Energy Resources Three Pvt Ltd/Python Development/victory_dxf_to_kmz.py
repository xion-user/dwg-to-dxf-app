"""
DXF → KMZ Converter  |  Victory PV Layout  |  Per-Layer Color Coding + Layer Grouping
======================================================================================
CRS  : NAD83(2011) / Nevada West (ftUS)  →  EPSG:6523
       Output: WGS84  →  EPSG:4326

Pipeline
--------
DXF  ──[ogr2ogr: assign CRS]──►  GPKG (step 1)
GPKG ──[ogr2ogr: reproject]──►   GPKG WGS84 (step 2)
GPKG ──[ogr2ogr: export KML]──►  KML  (step 3)
KML  ──[xml.etree: group + color]──►  KML  (step 4)
KML  ──[zipfile]──────────────►  KMZ  (step 5)

Color format (KML): aabbggrr  ← NOTE: NOT rgba, it's ABGR
  ff0000ff = red    ff00ff00 = green   ffff0000 = blue
  ff00ffff = yellow ff0000ff = red     ffff5500 = orange
  ffffffff = white  ff808080 = grey

Usage
-----
  python victory_dxf_to_kmz.py                   # uses hardcoded paths below
  python victory_dxf_to_kmz.py --dxf <path>
  python victory_dxf_to_kmz.py --dxf <path> --out-dir <dir>
  python victory_dxf_to_kmz.py --list-layers     # print all DXF layer names
"""

import subprocess
import os
import sys
import zipfile
import argparse
import shutil
import logging
import xml.etree.ElementTree as ET
from pathlib import Path
from collections import defaultdict

# ─────────────────────────────────────────────────────────────────────────────
#  LOGGING
# ─────────────────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────────────
#  USER INPUTS  ← edit these
# ─────────────────────────────────────────────────────────────────────────────
DEFAULT_DXF = (
    r"C:\Users\SubhashishChandKaush\OneDrive - Ampyr Renewable Energy Resources Three Pvt Ltd"
    r"\usa_data\Victory_PV\DXF\OneDrive_1_23-6-2026"
    r"\20260615_Victory Layout_R0_DXF_Area-3.dxf"
)

DEFAULT_WORK_DIR = (
    r"C:\Users\SubhashishChandKaush\OneDrive - Ampyr Renewable Energy Resources Three Pvt Ltd"
    r"\usa_data\Victory_PV\DXF\KMZ_Output"
)

# ── CRS ───────────────────────────────────────────────────────────────────────
SOURCE_EPSG = "EPSG:6523"   # NAD83(2011) / Nevada West (ftUS)
TARGET_EPSG = "EPSG:4326"   # WGS84 — required for KML/KMZ

# ─────────────────────────────────────────────────────────────────────────────
#  LAYER GROUP MAP
#  Maps a canonical group name → list of DXF layer name keywords (case-insensitive
#  substring match).  The first keyword listed is treated as the "primary" for
#  ordering purposes.
#
#  Target: 14–25 visible folders in Google Earth regardless of how many raw
#  DXF layers are in the file.
#
#  HOW TO CUSTOMISE
#  ----------------
#  • Add keywords to an existing group to capture more DXF layers.
#  • Add a new group entry for project-specific layer names.
#  • Change the group order here → same order appears in Google Earth sidebar.
# ─────────────────────────────────────────────────────────────────────────────
LAYER_GROUP_MAP: dict[str, list[str]] = {
    "Site Boundary":            ["BOUNDARY", "SITE_BOUNDARY", "PERIMETER", "PROPERTY_LINE",
                                  "SITE_LIMIT", "LEASE", "PROJECT_AREA"],
    "PV Panels & Arrays":       ["PANEL", "PV_ARRAY", "PV_MODULE", "MODULE", "SOLAR_ARRAY",
                                  "SOLAR_PANEL", "ARRAY", "SOLAR"],
    "Trackers & Mounting":      ["TRACKER", "SAT", "SINGLE_AXIS", "FIXED_TILT", "RACKING",
                                  "PILE", "POST", "MOUNT"],
    "Roads & Access":           ["ROAD", "ACCESS_ROAD", "GRAVEL_ROAD", "DRIVEWAY",
                                  "HAUL_ROAD", "PATROL_ROAD", "PATH", "ACCESS"],
    "Electrical – MV / HV":     ["HV_LINE", "TRANSMISSION", "OVERHEAD_LINE", "OVERHEAD",
                                  "115KV", "230KV", "HV_CABLE", "SUBTRANSMISSION"],
    "Electrical – LV / DC":     ["CABLE", "UNDERGROUND_CABLE", "DC_CABLE", "AC_CABLE",
                                  "LV_CABLE", "MV_CABLE", "CONDUIT", "DUCT_BANK"],
    "Substation & Switchgear":  ["SUBSTATION", "SWITCHGEAR", "SWITCH", "BREAKER",
                                  "CONTROL_BUILDING", "CONTROL_ROOM", "BESS_PAD"],
    "Inverters & Transformers": ["INVERTER", "TRANSFORMER", "COMBINER", "JUNCTION",
                                  "SKID", "PAD_MOUNT", "PCT", "RECLOSER"],
    "Fencing & Security":       ["FENCE", "SECURITY", "GATE", "PERIMETER_FENCE",
                                  "WALL", "BARRIER", "ACCESS_GATE"],
    "Exclusion & Setback Zones":["EXCLUSION", "SETBACK", "BUFFER", "NO_BUILD",
                                  "RESTRICTION", "AVOIDANCE", "NO_PANEL", "NO_SOLAR"],
    "Drainage & Hydrology":     ["DRAIN", "DRAINAGE", "CHANNEL", "DITCH", "CULVERT",
                                  "SWALE", "STORMWATER", "WETLAND", "WATER", "POND",
                                  "FLOODPLAIN", "FLOODWAY", "WATERWAY"],
    "Topography & Grading":     ["CONTOUR", "GRADING", "SLOPE", "TOPO", "ELEVATION",
                                  "BERM", "CUT", "FILL", "EARTHWORK", "GRADE"],
    "Vegetation & Ecology":     ["VEGETATION", "TREE", "HABITAT", "PLANT",
                                  "SCRUB", "BRUSH", "WEED", "ECOLOGY"],
    "Land & Parcels":           ["PARCEL", "CADASTRAL", "EASEMENT", "PROPERTY",
                                  "APN", "LOT", "LAND_BOUNDARY", "RIGHT_OF_WAY", "ROW"],
    "Buildings & Structures":   ["BUILDING", "STRUCTURE", "SHED", "O&M",
                                  "OPERATIONS", "WAREHOUSE", "OFFICE"],
    "Telecom & SCADA":          ["TELECOM", "SCADA", "FIBER", "COMMUNICATION",
                                  "NETWORK", "DATA", "COMMS"],
    "Survey & Grid":            ["SURVEY", "GRID", "COORDINATE", "BENCHMARK",
                                  "CONTROL_POINT", "MONUMENT", "TIE_LINE", "GRIDLINE"],
    "Annotations & Dimensions": ["TEXT", "ANNOTATION", "DIMENSION", "LABEL",
                                  "MTEXT", "NOTE", "CALLOUT", "TAG", "DEFPOINTS"],
    "Construction Phasing":     ["PHASE", "CONSTRUCTION", "STAGING", "LAYDOWN",
                                  "SEQUENCE", "TEMPORARY"],
    "Miscellaneous":            ["0"],   # catch-all — always keep last
}

# ── Group-level style (color, line_width, poly_fill) ─────────────────────────
#  Used for the <Style> injected into each merged <Folder>.
#  KML color = aabbggrr
GROUP_STYLE_MAP: dict[str, dict] = {
    "Site Boundary":            {"color": "ff0000ff", "line_width": "3", "poly_fill": "0"},
    "PV Panels & Arrays":       {"color": "ff00a5ff", "line_width": "1", "poly_fill": "1"},
    "Trackers & Mounting":      {"color": "ff00d4ff", "line_width": "1", "poly_fill": "0"},
    "Roads & Access":           {"color": "ff1478ff", "line_width": "2", "poly_fill": "0"},
    "Electrical – MV / HV":     {"color": "ff0000c8", "line_width": "2", "poly_fill": "0"},
    "Electrical – LV / DC":     {"color": "ff00c800", "line_width": "1", "poly_fill": "0"},
    "Substation & Switchgear":  {"color": "ff00a5ff", "line_width": "2", "poly_fill": "1"},
    "Inverters & Transformers": {"color": "ff00c8c8", "line_width": "1", "poly_fill": "1"},
    "Fencing & Security":       {"color": "ff00ffff", "line_width": "2", "poly_fill": "0"},
    "Exclusion & Setback Zones":{"color": "ff0000b4", "line_width": "2", "poly_fill": "0"},
    "Drainage & Hydrology":     {"color": "ffdc8c00", "line_width": "1", "poly_fill": "0"},
    "Topography & Grading":     {"color": "ff00b478", "line_width": "1", "poly_fill": "0"},
    "Vegetation & Ecology":     {"color": "ff00c800", "line_width": "1", "poly_fill": "1"},
    "Land & Parcels":           {"color": "ff00d2ff", "line_width": "2", "poly_fill": "0"},
    "Buildings & Structures":   {"color": "ff808080", "line_width": "2", "poly_fill": "1"},
    "Telecom & SCADA":          {"color": "ffe600ff", "line_width": "1", "poly_fill": "0"},
    "Survey & Grid":            {"color": "ffaaaaaa", "line_width": "1", "poly_fill": "0"},
    "Annotations & Dimensions": {"color": "ffffffff", "line_width": "1", "poly_fill": "0"},
    "Construction Phasing":     {"color": "ff7800ff", "line_width": "1", "poly_fill": "0"},
    "Miscellaneous":            {"color": "ffdddddd", "line_width": "1", "poly_fill": "0"},
}

FALLBACK_GROUP_STYLE = {"color": "ffff5500", "line_width": "1", "poly_fill": "0"}

# ─────────────────────────────────────────────────────────────────────────────
#  PER-LAYER COLOR MAP  (kept for --list-layers display; not used for grouping)
# ─────────────────────────────────────────────────────────────────────────────
LAYER_STYLE_MAP: dict[str, dict] = {
    "BOUNDARY":         {"color": "ff0000ff", "line_width": "3", "poly_fill": "0", "label": "Site Boundary"},
    "SITE_BOUNDARY":    {"color": "ff0000ff", "line_width": "3", "poly_fill": "0", "label": "Site Boundary"},
    "PANELS":           {"color": "ffff8000", "line_width": "1", "poly_fill": "1", "label": "PV Panels"},
    "PV_ARRAY":         {"color": "ffff8000", "line_width": "1", "poly_fill": "1", "label": "PV Arrays"},
    "SOLAR":            {"color": "ffff8000", "line_width": "1", "poly_fill": "1", "label": "Solar"},
    "TRACKER":          {"color": "ff00d4ff", "line_width": "1", "poly_fill": "0", "label": "Trackers / SAT"},
    "ROAD":             {"color": "ff1478ff", "line_width": "2", "poly_fill": "0", "label": "Roads"},
    "ACCESS_ROAD":      {"color": "ff1478ff", "line_width": "2", "poly_fill": "0", "label": "Access Roads"},
    "GRAVEL_ROAD":      {"color": "ff3c78dc", "line_width": "2", "poly_fill": "0", "label": "Gravel Roads"},
    "CABLE":            {"color": "ff00ff00", "line_width": "1", "poly_fill": "0", "label": "Cables"},
    "UNDERGROUND_CABLE":{"color": "ff00ff00", "line_width": "2", "poly_fill": "0", "label": "Underground Cables"},
    "HV_LINE":          {"color": "ff0078ff", "line_width": "2", "poly_fill": "0", "label": "HV Lines"},
    "TRANSMISSION":     {"color": "ff0000c8", "line_width": "2", "poly_fill": "0", "label": "Transmission"},
    "SUBSTATION":       {"color": "ff00a5ff", "line_width": "2", "poly_fill": "1", "label": "Substation"},
    "INVERTER":         {"color": "ff00c8c8", "line_width": "1", "poly_fill": "1", "label": "Inverters"},
    "TRANSFORMER":      {"color": "ff005aff", "line_width": "1", "poly_fill": "1", "label": "Transformers"},
    "COMBINER":         {"color": "ff00e5ff", "line_width": "1", "poly_fill": "0", "label": "Combiner Boxes"},
    "EXCLUSION":        {"color": "ff0000b4", "line_width": "2", "poly_fill": "0", "label": "Exclusion Zones"},
    "SETBACK":          {"color": "ff7800ff", "line_width": "2", "poly_fill": "0", "label": "Setbacks"},
    "BUFFER":           {"color": "ff7800ff", "line_width": "1", "poly_fill": "0", "label": "Buffers"},
    "NO_BUILD":         {"color": "ff0000ff", "line_width": "2", "poly_fill": "0", "label": "No-Build Zone"},
    "DRAIN":            {"color": "ffdc8c00", "line_width": "1", "poly_fill": "0", "label": "Drainage"},
    "WETLAND":          {"color": "ff78c800", "line_width": "1", "poly_fill": "1", "label": "Wetlands"},
    "WATER":            {"color": "ffdc6400", "line_width": "1", "poly_fill": "1", "label": "Water Bodies"},
    "POND":             {"color": "ffaa5500", "line_width": "1", "poly_fill": "1", "label": "Ponds"},
    "CONTOUR":          {"color": "ff00b478", "line_width": "1", "poly_fill": "0", "label": "Contours"},
    "GRADING":          {"color": "ff28c8c8", "line_width": "1", "poly_fill": "0", "label": "Grading"},
    "SLOPE":            {"color": "ff14a0c8", "line_width": "1", "poly_fill": "0", "label": "Slope"},
    "VEGETATION":       {"color": "ff00c800", "line_width": "1", "poly_fill": "1", "label": "Vegetation"},
    "TREE":             {"color": "ff005000", "line_width": "1", "poly_fill": "0", "label": "Trees"},
    "FENCE":            {"color": "ff00ffff", "line_width": "2", "poly_fill": "0", "label": "Fencing"},
    "SECURITY":         {"color": "ffe600ff", "line_width": "1", "poly_fill": "0", "label": "Security"},
    "PARCEL":           {"color": "ff00d2ff", "line_width": "2", "poly_fill": "0", "label": "Parcels"},
    "CADASTRAL":        {"color": "ff00d2ff", "line_width": "2", "poly_fill": "0", "label": "Cadastral"},
    "EASEMENT":         {"color": "ffb400ff", "line_width": "2", "poly_fill": "0", "label": "Easements"},
    "TEXT":             {"color": "ffffffff", "line_width": "1", "poly_fill": "0", "label": "Text / Annotations"},
    "ANNOTATION":       {"color": "ffffffff", "line_width": "1", "poly_fill": "0", "label": "Annotations"},
    "DIMENSION":        {"color": "ffaaaaaa", "line_width": "1", "poly_fill": "0", "label": "Dimensions"},
    "LABEL":            {"color": "ffffffff", "line_width": "1", "poly_fill": "0", "label": "Labels"},
    "BUILDING":         {"color": "ff808080", "line_width": "2", "poly_fill": "1", "label": "Buildings"},
    "STRUCTURE":        {"color": "ff646464", "line_width": "1", "poly_fill": "1", "label": "Structures"},
    "0":                {"color": "ffdddddd", "line_width": "1", "poly_fill": "0", "label": "Layer 0 (default)"},
    "DEFPOINTS":        {"color": "ff444444", "line_width": "1", "poly_fill": "0", "label": "Defpoints"},
}

FALLBACK_STYLE = {"color": "ffff5500", "line_width": "1", "poly_fill": "0", "label": None}

AUTO_PALETTE = [
    "ff0000ff", "ff00ff00", "ffff0000", "ff00ffff",
    "ffff00ff", "ffffff00", "ff007fff", "ff7f00ff",
    "ff00ff7f", "ffff7f00", "ff7fff00", "ff007f7f",
    "ff7f007f", "ff7f7f00", "ff3f7fff", "ffff3f7f",
]

# ─────────────────────────────────────────────────────────────────────────────
#  Build reverse lookup: keyword → group name  (built once at module load)
# ─────────────────────────────────────────────────────────────────────────────
_KEYWORD_TO_GROUP: dict[str, str] = {}
for _group, _keywords in LAYER_GROUP_MAP.items():
    for _kw in _keywords:
        _KEYWORD_TO_GROUP[_kw.upper()] = _group


# ─────────────────────────────────────────────────────────────────────────────
#  HELPERS
# ─────────────────────────────────────────────────────────────────────────────

def find_ogr2ogr() -> str:
    found = shutil.which("ogr2ogr")
    if found:
        return found
    candidates = [
        r"C:\OSGeo4W\bin\ogr2ogr.exe",
        r"C:\OSGeo4W64\bin\ogr2ogr.exe",
    ]
    for root in [r"C:\Program Files", r"C:\Program Files (x86)"]:
        if os.path.isdir(root):
            for d in os.listdir(root):
                if d.upper().startswith("QGIS"):
                    candidates.append(os.path.join(root, d, "bin", "ogr2ogr.exe"))
    for c in candidates:
        if os.path.isfile(c):
            return c
    raise FileNotFoundError(
        "ogr2ogr not found. Add OSGeo4W\\bin to your system PATH."
    )


def run(cmd: list[str], step: str) -> None:
    log.debug("CMD: %s", " ".join(f'"{c}"' if " " in c else c for c in cmd))
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        log.error("ogr2ogr STDERR:\n%s", result.stderr)
        raise RuntimeError(f"Step '{step}' failed (exit {result.returncode}).\n{result.stderr}")
    if result.stderr:
        log.debug("ogr2ogr warnings:\n%s", result.stderr)


def list_dxf_layers(dxf_file: str, ogr2ogr: str) -> list[str]:
    """Return all unique DXF layer names using ogrinfo."""
    ogrinfo = ogr2ogr.replace("ogr2ogr", "ogrinfo")
    if not os.path.isfile(ogrinfo):
        ogrinfo = shutil.which("ogrinfo") or ogrinfo

    result = subprocess.run(
        [ogrinfo, "-al", "-so", dxf_file],
        capture_output=True, text=True
    )
    layers = set()
    for line in result.stdout.splitlines():
        if line.strip().startswith("Layer name:"):
            layers.add(line.split(":", 1)[1].strip())
    return sorted(layers) if layers else ["(ogrinfo not available — run the conversion to auto-discover)"]


def resolve_group(layer_name: str) -> str:
    """
    Map a raw DXF layer name to one of the canonical group names in LAYER_GROUP_MAP.

    Matching order (first match wins):
      1. Exact keyword match (case-insensitive)
      2. Keyword is a substring of the layer name
      3. Layer name is a substring of a keyword
      4. Falls back to "Miscellaneous"
    """
    upper = layer_name.upper().strip()

    # 1. Exact match
    if upper in _KEYWORD_TO_GROUP:
        return _KEYWORD_TO_GROUP[upper]

    # 2. Any keyword is a substring of the layer name (longest keyword wins)
    substring_hits = [
        (kw, grp) for kw, grp in _KEYWORD_TO_GROUP.items()
        if kw in upper and kw != "0"   # exclude bare "0" from substring
    ]
    if substring_hits:
        substring_hits.sort(key=lambda x: len(x[0]), reverse=True)
        return substring_hits[0][1]

    # 3. Layer name is a substring of a keyword
    reverse_hits = [
        (kw, grp) for kw, grp in _KEYWORD_TO_GROUP.items()
        if upper in kw and len(upper) > 1
    ]
    if reverse_hits:
        reverse_hits.sort(key=lambda x: len(x[0]))
        return reverse_hits[0][1]

    return "Miscellaneous"


def resolve_style(layer_name: str, auto_color_index: dict) -> dict:
    """Return per-feature style for a DXF layer (used for --list-layers only)."""
    if layer_name in LAYER_STYLE_MAP:
        return LAYER_STYLE_MAP[layer_name]
    upper = layer_name.upper()
    for key, style in LAYER_STYLE_MAP.items():
        if key.upper() == upper:
            return style
    matches = [(key, style) for key, style in LAYER_STYLE_MAP.items()
               if key.upper() in upper or upper in key.upper()]
    if matches:
        matches.sort(key=lambda x: len(x[0]), reverse=True)
        return matches[0][1]
    if layer_name not in auto_color_index:
        idx = len(auto_color_index) % len(AUTO_PALETTE)
        auto_color_index[layer_name] = {
            "color": AUTO_PALETTE[idx], "line_width": "1",
            "poly_fill": "0", "label": f"Layer: {layer_name}",
        }
        log.info("  Auto-color assigned to layer '%s': %s", layer_name, AUTO_PALETTE[idx])
    return auto_color_index[layer_name]


# ─────────────────────────────────────────────────────────────────────────────
#  KML STYLE ENGINE
# ─────────────────────────────────────────────────────────────────────────────

KML_NS = "http://www.opengis.net/kml/2.2"


def _style_id(name: str) -> str:
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in name)
    return f"style_{safe}"


def build_style_element(style_id: str, style: dict) -> ET.Element:
    s = ET.Element("Style", id=style_id)

    line = ET.SubElement(s, "LineStyle")
    ET.SubElement(line, "color").text = style["color"]
    ET.SubElement(line, "width").text = style["line_width"]

    poly = ET.SubElement(s, "PolyStyle")
    ET.SubElement(poly, "color").text = style["color"]
    ET.SubElement(poly, "fill").text  = style["poly_fill"]
    ET.SubElement(poly, "outline").text = "1"

    icon = ET.SubElement(s, "IconStyle")
    ET.SubElement(icon, "color").text = style["color"]

    return s


def inject_grouped_styles(kml_path: str) -> tuple[int, dict, dict]:
    """
    Parse the KML produced by ogr2ogr, then:
      1. Collect every <Placemark> and resolve its DXF layer → group name.
      2. Create one <Folder> per group (ordered as in LAYER_GROUP_MAP).
      3. Inject a <Style> per group into <Document>.
      4. Stamp each <Placemark> with its group's <styleUrl>.
      5. Reorganise <Document> children: Styles → Group Folders.

    Returns (total_features, {group: color}, {group: feature_count})
    """
    ET.register_namespace("", KML_NS)
    ET.register_namespace("gx",   "http://www.google.com/kml/ext/2.2")
    ET.register_namespace("atom", "http://www.w3.org/2005/Atom")
    ET.register_namespace("xal",  "urn:oasis:names:tc:ciq:xsdschema:xAL:2.0")

    tree = ET.parse(kml_path)
    root = tree.getroot()

    def tag(name: str) -> str:
        return f"{{{KML_NS}}}{name}"

    document = root.find(tag("Document"))
    if document is None:
        document = root

    # ── 1. Collect all Placemarks from anywhere in the tree ──────────────────
    all_placemarks = root.findall(f".//{tag('Placemark')}")
    log.info("  Total placemarks found : %d", len(all_placemarks))

    # ── 2. Detach all existing Folder / Style / StyleMap children ────────────
    keep_children = []  # retain <name>, <description>, <visibility>, <open>
    for child in list(document):
        local = child.tag.split("}")[-1] if "}" in child.tag else child.tag
        if local in ("name", "description", "visibility", "open"):
            keep_children.append(child)
        # Everything else (Folder, Style, StyleMap, Placemark) gets dropped
        document.remove(child)

    # Re-attach the metadata children
    for ch in keep_children:
        document.append(ch)

    # ── 3. Bucket placemarks by resolved group ────────────────────────────────
    # Preserve group order from LAYER_GROUP_MAP
    group_order = list(LAYER_GROUP_MAP.keys())
    # Include an overflow group for any auto-resolved groups not in the map
    buckets: dict[str, list[ET.Element]] = {g: [] for g in group_order}
    buckets["Miscellaneous"] = buckets.get("Miscellaneous", [])

    layer_to_group: dict[str, str] = {}
    group_feat_count: dict[str, int] = defaultdict(int)

    for pm in all_placemarks:
        name_el = pm.find(tag("name"))
        dxf_layer = (name_el.text or "").strip() if name_el is not None else ""
        dxf_layer = dxf_layer or "0"

        if dxf_layer not in layer_to_group:
            layer_to_group[dxf_layer] = resolve_group(dxf_layer)
            log.info("    DXF layer %-30s → group: %s",
                     f"'{dxf_layer}'", layer_to_group[dxf_layer])

        group = layer_to_group[dxf_layer]
        if group not in buckets:
            buckets[group] = []
            group_order.append(group)

        buckets[group].append(pm)
        group_feat_count[group] += 1

    # ── 4. Build per-group <Style> elements and insert into Document ──────────
    active_groups = [g for g in group_order if buckets.get(g)]

    for group in active_groups:
        style = GROUP_STYLE_MAP.get(group, FALLBACK_GROUP_STYLE)
        sid   = _style_id(group)
        document.append(build_style_element(sid, style))

    # ── 5. Build one <Folder> per active group ────────────────────────────────
    color_summary: dict[str, str] = {}

    for group in active_groups:
        style = GROUP_STYLE_MAP.get(group, FALLBACK_GROUP_STYLE)
        sid   = _style_id(group)

        folder = ET.SubElement(document, "Folder")
        ET.SubElement(folder, "name").text        = group
        ET.SubElement(folder, "visibility").text  = "1"
        ET.SubElement(folder, "open").text        = "0"

        for pm in buckets[group]:
            # Remove stale styleUrl / Style
            for child in list(pm):
                local = child.tag.split("}")[-1] if "}" in child.tag else child.tag
                if local in ("styleUrl", "Style", "StyleMap"):
                    pm.remove(child)

            # Inject group styleUrl after <name>
            su = ET.Element("styleUrl")
            su.text = f"#{sid}"
            name_pos = 0
            for i, child in enumerate(pm):
                local = child.tag.split("}")[-1] if "}" in child.tag else child.tag
                if local in ("name", "description", "visibility"):
                    name_pos = i + 1
            pm.insert(name_pos, su)
            folder.append(pm)

        color_summary[group] = style["color"]

    tree.write(kml_path, encoding="utf-8", xml_declaration=True)

    total_features = sum(group_feat_count.values())
    return total_features, color_summary, dict(group_feat_count)


# ─────────────────────────────────────────────────────────────────────────────
#  MAIN CONVERSION
# ─────────────────────────────────────────────────────────────────────────────

def dxf_to_kmz(
    dxf_file: str,
    work_dir: str,
    source_epsg: str = SOURCE_EPSG,
    target_epsg: str = TARGET_EPSG,
) -> str:
    ogr2ogr = find_ogr2ogr()
    log.info("ogr2ogr     : %s", ogr2ogr)

    if not os.path.isfile(dxf_file):
        raise FileNotFoundError(f"DXF not found: {dxf_file}")
    if Path(dxf_file).suffix.lower() not in (".dxf", ".dwg"):
        raise ValueError("Use .dxf or .dwg input.")

    os.makedirs(work_dir, exist_ok=True)

    stem       = Path(dxf_file).stem
    gpkg_raw   = os.path.join(work_dir, f"{stem}_01_source.gpkg")
    gpkg_wgs84 = os.path.join(work_dir, f"{stem}_02_wgs84.gpkg")
    kml_path   = os.path.join(work_dir, f"{stem}.kml")
    kmz_path   = os.path.join(work_dir, f"{stem}.kmz")

    log.info("─" * 65)
    log.info("Input DXF   : %s", dxf_file)
    log.info("Work dir    : %s", work_dir)
    log.info("Source CRS  : %s", source_epsg)
    log.info("Target CRS  : %s  (WGS84)", target_epsg)
    log.info("─" * 65)

    # ── STEP 1: assign native CRS ─────────────────────────────────────────────
    log.info("STEP 1 ▶ Assigning CRS %s → GPKG …", source_epsg)
    run([
        ogr2ogr, "-f", "GPKG",
        "-a_srs", source_epsg,
        "-overwrite",
        gpkg_raw, dxf_file,
    ], "STEP 1: assign CRS")

    # ── STEP 2: reproject → WGS84 ────────────────────────────────────────────
    log.info("STEP 2 ▶ Reprojecting → %s …", target_epsg)
    run([
        ogr2ogr, "-f", "GPKG",
        "-t_srs", target_epsg,
        "-overwrite",
        gpkg_wgs84, gpkg_raw,
    ], "STEP 2: reproject")

    # ── STEP 3: export → KML ─────────────────────────────────────────────────
    log.info("STEP 3 ▶ Exporting to KML …")
    run([
        ogr2ogr, "-f", "KML",
        "-dsco", "NameField=Layer",
        "-dsco", "AltitudeMode=clampToGround",
        "-overwrite",
        kml_path, gpkg_wgs84,
    ], "STEP 3: export KML")

    # ── STEP 4: group layers + inject styles ──────────────────────────────────
    log.info("STEP 4 ▶ Grouping DXF layers into consolidated folders …")
    feat_total, color_map, group_feat_count = inject_grouped_styles(kml_path)

    # ── Print group legend ────────────────────────────────────────────────────
    log.info("")
    log.info("  ┌──────────────────────────────────────────────────────────────┐")
    log.info("  │  GROUP LEGEND  (%d active groups)                            │", len(color_map))
    log.info("  ├──────────────────────────────┬──────────────┬────────────────┤")
    log.info("  │  Group                       │  KML Color   │  Features      │")
    log.info("  ├──────────────────────────────┼──────────────┼────────────────┤")
    for grp in LAYER_GROUP_MAP:
        if grp not in color_map:
            continue
        cnt = group_feat_count.get(grp, 0)
        col = color_map[grp]
        log.info("  │  %-28s  │  %s  │  %-14d│", grp[:28], col, cnt)
    log.info("  ├──────────────────────────────┴──────────────┴────────────────┤")
    log.info("  │  Total features: %-45d │", feat_total)
    log.info("  └──────────────────────────────────────────────────────────────┘")
    log.info("")

    # ── Print DXF → group mapping ─────────────────────────────────────────────
    log.info("  DXF layer → group assignments:")
    # re-parse to show mapping (already computed inside inject_grouped_styles;
    # we surface it here via log output captured during step 4)

    # ── STEP 5: pack → KMZ ────────────────────────────────────────────────────
    log.info("STEP 5 ▶ Packing KMZ …")
    with zipfile.ZipFile(kmz_path, "w", zipfile.ZIP_DEFLATED) as kmz:
        kmz.write(kml_path, arcname="doc.kml")

    # ── CLEANUP ───────────────────────────────────────────────────────────────
    for f in [gpkg_raw, gpkg_wgs84, kml_path]:
        try:
            os.remove(f)
        except OSError:
            pass

    log.info("─" * 65)
    log.info("✅  KMZ ready: %s", kmz_path)
    log.info("─" * 65)
    return kmz_path


# ─────────────────────────────────────────────────────────────────────────────
#  CLI
# ─────────────────────────────────────────────────────────────────────────────

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="DXF → KMZ | per-layer color + group merging",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--dxf",          default=DEFAULT_DXF,
                   help="Path to input .dxf file")
    p.add_argument("--out-dir",      default=DEFAULT_WORK_DIR,
                   help="Output / working directory")
    p.add_argument("--source-epsg",  default=SOURCE_EPSG,
                   help="Source CRS EPSG string")
    p.add_argument("--list-layers",  action="store_true",
                   help="Print all DXF layer names and exit (no conversion)")
    p.add_argument("--verbose",      action="store_true",
                   help="Show DEBUG messages including ogr2ogr commands")
    return p.parse_args()


def main() -> None:
    args = parse_args()
    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)

    ogr2ogr = find_ogr2ogr()

    if args.list_layers:
        log.info("Discovering layers in: %s", args.dxf)
        layers = list_dxf_layers(args.dxf, ogr2ogr)
        auto_color_index: dict = {}
        print("\nDXF Layers found:")
        print(f"  {'Layer name':<35} {'→ Group':<30}  Status")
        print(f"  {'-'*35} {'-'*30}  {'-'*20}")
        for ln in layers:
            grp    = resolve_group(ln)
            mapped = "✅ mapped" if ln in LAYER_STYLE_MAP else "⚠️  auto-color"
            print(f"  {ln:<35} {grp:<30}  {mapped}")
        print(f"\nTotal: {len(layers)} DXF layer(s)  →  "
              f"{len({resolve_group(l) for l in layers})} group(s)")
        return

    dxf_to_kmz(
        dxf_file=args.dxf,
        work_dir=args.out_dir,
        source_epsg=args.source_epsg,
    )


if __name__ == "__main__":
    main()
