#!/usr/bin/env python3
"""Multi-backend SVG-to-PNG preview renderer for G01.

Tries native rasterizers first (cairosvg, rsvg-convert, inkscape, resvg), then falls
back to a pure-Python Pillow vector renderer supporting viewBox, transforms
(translate/scale/rotate/matrix), <defs><symbol>+<use>, <marker> arrowheads,
<rect rx/ry>, <circle>, <ellipse>, <line>, <polyline>, <polygon>, <path>, and
<text>/<tspan> with CJK/Latin font auto-probing.
"""
from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

try:
    from matplotlib.ft2font import FT2Font  # type: ignore
except Exception:  # pragma: no cover
    FT2Font = None  # type: ignore

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"

NAMED_COLORS: Dict[str, Tuple[int, int, int, int]] = {
    "black": (0, 0, 0, 255),
    "white": (255, 255, 255, 255),
    "red": (220, 40, 40, 255),
    "green": (34, 139, 34, 255),
    "blue": (37, 99, 235, 255),
    "gray": (128, 128, 128, 255),
    "grey": (128, 128, 128, 255),
    "lightgray": (211, 211, 211, 255),
    "lightgrey": (211, 211, 211, 255),
    "orange": (245, 158, 11, 255),
    "purple": (128, 0, 128, 255),
    "navy": (0, 0, 128, 255),
    "teal": (0, 128, 128, 255),
    "yellow": (234, 179, 8, 255),
}

FONT_POOL = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
]

FONT_POOL_BOLD = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
]

_CMAP_CACHE: Dict[str, set] = {}


def _local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _parse_num(val: Optional[str], default: float = 0.0) -> float:
    if val is None:
        return default
    m = re.match(r"^\s*([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)", str(val))
    return float(m.group(1)) if m else default


def _parse_color(val: Optional[str], opacity: float = 1.0) -> Optional[Tuple[int, int, int, int]]:
    if val is None:
        return None
    s = val.strip().lower()
    if not s or s == "none" or s == "transparent":
        return None
    if s.startswith("url("):
        return (200, 215, 235, int(round(255 * opacity)))
    if s in NAMED_COLORS:
        r, g, b, a = NAMED_COLORS[s]
        return (r, g, b, int(round(a * opacity)))
    if s.startswith("#"):
        hx = s[1:]
        if len(hx) == 3:
            hx = "".join(c * 2 for c in hx)
        if len(hx) == 6:
            return (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16), int(round(255 * opacity)))
        if len(hx) == 8:
            return (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16), int(round(int(hx[6:8], 16) * opacity)))
    m = re.match(r"rgba?\(\s*([^)]+)\)", s)
    if m:
        parts = [p.strip() for p in m.group(1).split(",")]
        if len(parts) >= 3:
            r, g, b = int(float(parts[0])), int(float(parts[1])), int(float(parts[2]))
            a = float(parts[3]) if len(parts) >= 4 else 1.0
            return (r, g, b, int(round(255 * a * opacity)))
    return None


def _parse_style_attr(style_str: Optional[str]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not style_str:
        return out
    for part in style_str.split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            out[k.strip().lower()] = v.strip()
    return out


def _parse_css_rules(root: ET.Element) -> Dict[str, Dict[str, str]]:
    rules: Dict[str, Dict[str, str]] = {}
    for el in root.iter():
        if _local_tag(el.tag) == "style" and el.text:
            for sel, body in re.findall(r"([^{]+)\{([^}]*)\}", el.text):
                props = _parse_style_attr(body)
                for s in sel.split(","):
                    s = s.strip()
                    if s:
                        rules.setdefault(s, {}).update(props)
    return rules


def _resolved_props(el: ET.Element, parent_props: Dict[str, str], css_rules: Dict[str, Dict[str, str]]) -> Dict[str, str]:
    props = dict(parent_props)
    tag = _local_tag(el.tag)
    if tag in css_rules:
        props.update(css_rules[tag])
    cls = el.attrib.get("class", "")
    for c in cls.split():
        if f".{c}" in css_rules:
            props.update(css_rules[f".{c}"])
    eid = el.attrib.get("id")
    if eid and f"#{eid}" in css_rules:
        props.update(css_rules[f"#{eid}"])
    for k in ("fill", "stroke", "stroke-width", "stroke-dasharray", "opacity", "fill-opacity", "stroke-opacity", "font-family", "font-size", "font-weight", "text-anchor", "dominant-baseline", "marker-end", "marker-start"):
        if k in el.attrib:
            props[k] = el.attrib[k]
    if "style" in el.attrib:
        props.update(_parse_style_attr(el.attrib["style"]))
    return props


# 2D affine matrix [a, b, c, d, e, f]: x' = a*x + c*y + e, y' = b*x + d*y + f
def _mul_mat(m1: Tuple[float, ...], m2: Tuple[float, ...]) -> Tuple[float, ...]:
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def _apply_mat(m: Tuple[float, ...], x: float, y: float) -> Tuple[float, float]:
    a, b, c, d, e, f = m
    return (a * x + c * y + e, b * x + d * y + f)


def _parse_transform(spec: Optional[str]) -> Tuple[float, ...]:
    mat = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    if not spec:
        return mat
    for fn, raw_args in re.findall(r"([a-zA-Z]+)\s*\(([^)]*)\)", spec):
        nums = [float(x) for x in re.findall(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?", raw_args)]
        fn_l = fn.lower()
        t = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        if fn_l == "translate" and nums:
            t = (1.0, 0.0, 0.0, 1.0, nums[0], nums[1] if len(nums) > 1 else 0.0)
        elif fn_l == "scale" and nums:
            sx = nums[0]
            sy = nums[1] if len(nums) > 1 else sx
            t = (sx, 0.0, 0.0, sy, 0.0, 0.0)
        elif fn_l == "rotate" and nums:
            ang = math.radians(nums[0])
            ca, sa = math.cos(ang), math.sin(ang)
            if len(nums) >= 3:
                cx, cy = nums[1], nums[2]
                t = _mul_mat((1.0, 0.0, 0.0, 1.0, cx, cy), _mul_mat((ca, sa, -sa, ca, 0.0, 0.0), (1.0, 0.0, 0.0, 1.0, -cx, -cy)))
            else:
                t = (ca, sa, -sa, ca, 0.0, 0.0)
        elif fn_l == "matrix" and len(nums) >= 6:
            t = (nums[0], nums[1], nums[2], nums[3], nums[4], nums[5])
        mat = _mul_mat(mat, t)
    return mat


def _choose_font(text: str, size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    has_cjk = bool(re.search(r"[\u4e00-\u9fff]", text))
    pool = FONT_POOL_BOLD + FONT_POOL if bold else FONT_POOL
    if has_cjk:
        ordered = [p for p in pool if any(k in p.lower() for k in ("noto", "wqy", "hiragino", "heiti", "unicode", "pingfang"))] + pool
    else:
        ordered = [p for p in pool if any(k in p.lower() for k in ("dejavu", "liberation", "arial", "helvetica"))] + pool

    chars = {c for c in text if not c.isspace()}
    best_p = None
    best_missing = 10**9
    for p_str in ordered:
        p = Path(p_str)
        if not p.is_file():
            continue
        if FT2Font is not None:
            try:
                cmap = _CMAP_CACHE.get(p_str)
                if cmap is None:
                    cmap = set(FT2Font(p_str).get_charmap().keys())
                    _CMAP_CACHE[p_str] = cmap
                miss = sum(1 for c in chars if ord(c) not in cmap)
                if miss == 0:
                    return ImageFont.truetype(p_str, max(8, size))
                if miss < best_missing:
                    best_missing = miss
                    best_p = p_str
            except Exception:
                continue
        else:
            return ImageFont.truetype(p_str, max(8, size))
    if best_p:
        return ImageFont.truetype(best_p, max(8, size))
    return ImageFont.load_default()


def _parse_path_subpaths(d_str: str) -> List[Tuple[List[Tuple[float, float]], bool]]:
    """Parse SVG path d string into [(points, closed), ...], flattening Bezier curves."""
    tokens = re.findall(r"[a-zA-Z]|[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?", d_str or "")
    subpaths: List[Tuple[List[Tuple[float, float]], bool]] = []
    cur_pts: List[Tuple[float, float]] = []
    cx, cy = 0.0, 0.0
    sx, sy = 0.0, 0.0
    cmd = ""
    i = 0

    def _next_f() -> float:
        nonlocal i
        val = float(tokens[i])
        i += 1
        return val

    while i < len(tokens):
        if tokens[i].isalpha():
            cmd = tokens[i]
            i += 1
            if cmd in ("Z", "z"):
                if cur_pts:
                    cur_pts.append((sx, sy))
                    subpaths.append((cur_pts, True))
                    cur_pts = []
                cx, cy = sx, sy
                continue
        if not cmd:
            break
        if cmd in ("M", "m"):
            x, y = _next_f(), _next_f()
            if cmd == "m":
                x += cx
                y += cy
            if cur_pts:
                subpaths.append((cur_pts, False))
            cur_pts = [(x, y)]
            cx, cy = x, y
            sx, sy = x, y
            cmd = "L" if cmd == "M" else "l"
        elif cmd in ("L", "l"):
            x, y = _next_f(), _next_f()
            if cmd == "l":
                x += cx
                y += cy
            cur_pts.append((x, y))
            cx, cy = x, y
        elif cmd in ("H", "h"):
            x = _next_f() + (cx if cmd == "h" else 0.0)
            cur_pts.append((x, cy))
            cx = x
        elif cmd in ("V", "v"):
            y = _next_f() + (cy if cmd == "v" else 0.0)
            cur_pts.append((cx, y))
            cy = y
        elif cmd in ("C", "c"):
            x1, y1, x2, y2, x, y = _next_f(), _next_f(), _next_f(), _next_f(), _next_f(), _next_f()
            if cmd == "c":
                x1 += cx; y1 += cy; x2 += cx; y2 += cy; x += cx; y += cy
            for step in range(1, 13):
                t = step / 12.0
                mt = 1.0 - t
                px = mt**3 * cx + 3 * mt**2 * t * x1 + 3 * mt * t**2 * x2 + t**3 * x
                py = mt**3 * cy + 3 * mt**2 * t * y1 + 3 * mt * t**2 * y2 + t**3 * y
                cur_pts.append((px, py))
            cx, cy = x, y
        elif cmd in ("Q", "q"):
            x1, y1, x, y = _next_f(), _next_f(), _next_f(), _next_f()
            if cmd == "q":
                x1 += cx; y1 += cy; x += cx; y += cy
            for step in range(1, 9):
                t = step / 8.0
                mt = 1.0 - t
                px = mt**2 * cx + 2 * mt * t * x1 + t**2 * x
                py = mt**2 * cy + 2 * mt * t * y1 + t**2 * y
                cur_pts.append((px, py))
            cx, cy = x, y
        elif cmd in ("A", "a"):
            _rx, _ry, _rot, _laf, _sf, x, y = _next_f(), _next_f(), _next_f(), _next_f(), _next_f(), _next_f(), _next_f()
            if cmd == "a":
                x += cx; y += cy
            cur_pts.append((x, y))
            cx, cy = x, y
        else:
            i += 1
    if cur_pts:
        subpaths.append((cur_pts, False))
    return subpaths


def parse_svg_geometry(svg_path: Path) -> Tuple[float, float, float, float, int, int]:
    """Return (vb_x, vb_y, vb_w, vb_h, out_w, out_h)."""
    tree = ET.parse(svg_path)
    root = tree.getroot()
    vb = root.attrib.get("viewBox")
    w_attr = _parse_num(root.attrib.get("width"), 0.0)
    h_attr = _parse_num(root.attrib.get("height"), 0.0)
    if vb:
        parts = [float(x) for x in re.split(r"[\s,]+", vb.strip()) if x]
        if len(parts) == 4 and parts[2] > 0 and parts[3] > 0:
            vbx, vby, vbw, vbh = parts
            ow = int(round(w_attr)) if w_attr > 0 else int(round(vbw))
            oh = int(round(h_attr)) if h_attr > 0 else int(round(vbh))
            return vbx, vby, vbw, vbh, max(1, ow), max(1, oh)
    ow = int(round(w_attr)) if w_attr > 0 else 800
    oh = int(round(h_attr)) if h_attr > 0 else 600
    return 0.0, 0.0, float(ow), float(oh), max(1, ow), max(1, oh)


def render_svg_pillow(svg_path: Path, png_path: Path, scale: float = 1.5) -> Tuple[int, int]:
    tree = ET.parse(svg_path)
    root = tree.getroot()
    vbx, vby, vbw, vbh, ow, oh = parse_svg_geometry(svg_path)
    # Cap max dimension at 1800px while preserving exact aspect ratio
    target_scale = min(scale, 1800.0 / max(ow, oh))
    target_scale = max(target_scale, 800.0 / max(ow, oh)) if max(ow, oh) < 600 else target_scale
    pw = max(1, int(round(ow * target_scale)))
    ph = max(1, int(round(oh * target_scale)))
    sx = pw / vbw
    sy = ph / vbh
    base_mat = (sx, 0.0, 0.0, sy, -vbx * sx, -vby * sy)

    im = Image.new("RGBA", (pw, ph), (255, 255, 255, 255))
    draw = ImageDraw.Draw(im, "RGBA")
    css_rules = _parse_css_rules(root)

    defs_by_id: Dict[str, ET.Element] = {}
    for el in root.iter():
        eid = el.attrib.get("id")
        if eid:
            defs_by_id[eid] = el

    default_props = {
        "fill": "none",
        "stroke": "none",
        "stroke-width": "1",
        "opacity": "1",
        "fill-opacity": "1",
        "stroke-opacity": "1",
        "font-size": "14",
        "font-weight": "normal",
        "text-anchor": "start",
    }

    def _draw_arrowhead(tip: Tuple[float, float], prev: Tuple[float, float], color: Tuple[int, int, int, int], sw: float) -> None:
        dx = tip[0] - prev[0]
        dy = tip[1] - prev[1]
        dist = math.hypot(dx, dy)
        if dist < 1e-3:
            return
        ux, uy = dx / dist, dy / dist
        alen = max(8.0, sw * 4.2)
        awid = max(4.0, sw * 2.2)
        bx, by = tip[0] - ux * alen, tip[1] - uy * alen
        nx, ny = -uy * awid, ux * awid
        draw.polygon([(tip[0], tip[1]), (bx + nx, by + ny), (bx - nx, by - ny)], fill=color)

    def _render_el(el: ET.Element, mat: Tuple[float, ...], p_props: Dict[str, str]) -> None:
        tag = _local_tag(el.tag)
        if tag in ("defs", "style", "title", "desc", "metadata", "symbol", "marker"):
            return
        props = _resolved_props(el, p_props, css_rules)
        cur_mat = _mul_mat(mat, _parse_transform(el.attrib.get("transform")))
        scale_f = math.sqrt(abs(cur_mat[0] * cur_mat[3] - cur_mat[1] * cur_mat[2])) or 1.0

        op = _parse_num(props.get("opacity"), 1.0)
        fill_op = op * _parse_num(props.get("fill-opacity"), 1.0)
        stroke_op = op * _parse_num(props.get("stroke-opacity"), 1.0)
        fill_col = _parse_color(props.get("fill"), fill_op)
        stroke_col = _parse_color(props.get("stroke"), stroke_op)
        sw = max(1, int(round(_parse_num(props.get("stroke-width"), 1.0) * scale_f)))

        if tag in ("svg", "g"):
            for child in el:
                _render_el(child, cur_mat, props)
            return

        if tag == "use":
            href = el.attrib.get("href") or el.attrib.get(f"{{{XLINK_NS}}}href") or ""
            ref_id = href.lstrip("#")
            target = defs_by_id.get(ref_id)
            if target is not None:
                ux = _parse_num(el.attrib.get("x"), 0.0)
                uy = _parse_num(el.attrib.get("y"), 0.0)
                uw = _parse_num(el.attrib.get("width"), 0.0)
                uh = _parse_num(el.attrib.get("height"), 0.0)
                u_mat = _mul_mat(cur_mat, (1.0, 0.0, 0.0, 1.0, ux, uy))
                tvb = target.attrib.get("viewBox")
                if tvb and uw > 0 and uh > 0:
                    parts = [float(x) for x in re.split(r"[\s,]+", tvb.strip()) if x]
                    if len(parts) == 4 and parts[2] > 0 and parts[3] > 0:
                        u_mat = _mul_mat(u_mat, (uw / parts[2], 0.0, 0.0, uh / parts[3], -parts[0] * uw / parts[2], -parts[1] * uh / parts[3]))
                for child in target:
                    _render_el(child, u_mat, props)
            return

        if tag == "rect":
            x = _parse_num(el.attrib.get("x"), 0.0)
            y = _parse_num(el.attrib.get("y"), 0.0)
            rw = _parse_num(el.attrib.get("width"), 0.0)
            rh = _parse_num(el.attrib.get("height"), 0.0)
            rx = _parse_num(el.attrib.get("rx"), 0.0) * scale_f
            x0, y0 = _apply_mat(cur_mat, x, y)
            x1, y1 = _apply_mat(cur_mat, x + rw, y + rh)
            box = [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]
            if rx > 1:
                draw.rounded_rectangle(box, radius=int(round(rx)), fill=fill_col, outline=stroke_col, width=sw if stroke_col else 0)
            else:
                draw.rectangle(box, fill=fill_col, outline=stroke_col, width=sw if stroke_col else 0)
        elif tag == "circle":
            cx_v = _parse_num(el.attrib.get("cx"), 0.0)
            cy_v = _parse_num(el.attrib.get("cy"), 0.0)
            r = _parse_num(el.attrib.get("r"), 0.0)
            x0, y0 = _apply_mat(cur_mat, cx_v - r, cy_v - r)
            x1, y1 = _apply_mat(cur_mat, cx_v + r, cy_v + r)
            draw.ellipse([min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)], fill=fill_col, outline=stroke_col, width=sw if stroke_col else 0)
        elif tag == "ellipse":
            cx_v = _parse_num(el.attrib.get("cx"), 0.0)
            cy_v = _parse_num(el.attrib.get("cy"), 0.0)
            rx = _parse_num(el.attrib.get("rx"), 0.0)
            ry = _parse_num(el.attrib.get("ry"), 0.0)
            x0, y0 = _apply_mat(cur_mat, cx_v - rx, cy_v - ry)
            x1, y1 = _apply_mat(cur_mat, cx_v + rx, cy_v + ry)
            draw.ellipse([min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)], fill=fill_col, outline=stroke_col, width=sw if stroke_col else 0)
        elif tag == "line":
            x1, y1 = _apply_mat(cur_mat, _parse_num(el.attrib.get("x1")), _parse_num(el.attrib.get("y1")))
            x2, y2 = _apply_mat(cur_mat, _parse_num(el.attrib.get("x2")), _parse_num(el.attrib.get("y2")))
            col = stroke_col or (30, 30, 30, 255)
            draw.line([(x1, y1), (x2, y2)], fill=col, width=sw)
            if props.get("marker-end", "none") != "none":
                _draw_arrowhead((x2, y2), (x1, y1), col, sw)
        elif tag in ("polyline", "polygon"):
            nums = [float(x) for x in re.findall(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?", el.attrib.get("points", ""))]
            pts = [_apply_mat(cur_mat, nums[k], nums[k + 1]) for k in range(0, len(nums) - 1, 2)]
            if len(pts) >= 2:
                if tag == "polygon" and fill_col:
                    draw.polygon(pts, fill=fill_col, outline=stroke_col)
                if stroke_col:
                    loop_pts = pts + ([pts[0]] if tag == "polygon" else [])
                    draw.line(loop_pts, fill=stroke_col, width=sw)
                    if tag == "polyline" and props.get("marker-end", "none") != "none":
                        _draw_arrowhead(pts[-1], pts[-2], stroke_col, sw)
        elif tag == "path":
            subpaths = _parse_path_subpaths(el.attrib.get("d", ""))
            for pts, closed in subpaths:
                tpts = [_apply_mat(cur_mat, x, y) for x, y in pts]
                if len(tpts) < 2:
                    continue
                if closed and fill_col and len(tpts) >= 3:
                    draw.polygon(tpts, fill=fill_col)
                if stroke_col:
                    draw.line(tpts, fill=stroke_col, width=sw)
                    if not closed and props.get("marker-end", "none") != "none":
                        _draw_arrowhead(tpts[-1], tpts[-2], stroke_col, sw)
        elif tag == "text":
            base_x = _parse_num(el.attrib.get("x"), 0.0)
            base_y = _parse_num(el.attrib.get("y"), 0.0)
            fsz = max(8, int(round(_parse_num(props.get("font-size"), 14.0) * scale_f)))
            bold = str(props.get("font-weight", "")).lower() in ("bold", "600", "700", "800")
            tcol = fill_col or (20, 20, 20, 255)
            anchor = props.get("text-anchor", "start").lower()
            baseline = props.get("dominant-baseline", "auto").lower()

            tspans = [c for c in el if _local_tag(c.tag) == "tspan" and (c.text or "").strip()]
            if tspans and any(("x" in c.attrib or "y" in c.attrib or "dy" in c.attrib) for c in tspans):
                cur_ly = base_y
                for idx_t, ts in enumerate(tspans):
                    stxt = (ts.text or "").strip()
                    lx = _parse_num(ts.attrib.get("x"), base_x)
                    if "y" in ts.attrib:
                        cur_ly = _parse_num(ts.attrib.get("y"), cur_ly)
                    elif "dy" in ts.attrib:
                        cur_ly += _parse_num(ts.attrib.get("dy"), fsz * 1.15)
                    elif idx_t > 0:
                        cur_ly += fsz * 1.15
                    tx, ty = _apply_mat(cur_mat, lx, cur_ly)
                    font = _choose_font(stxt, fsz, bold=bold)
                    bb = draw.textbbox((0, 0), stxt, font=font)
                    tw, th = bb[2] - bb[0], bb[3] - bb[1]
                    if anchor == "middle":
                        tx -= tw / 2.0
                    elif anchor == "end":
                        tx -= tw
                    ty -= (th / 2.0) if baseline in ("central", "middle") else (th * 0.85)
                    draw.text((tx, ty), stxt, fill=tcol, font=font)
                return

            txt_parts: List[str] = []
            if el.text:
                txt_parts.append(el.text)
            for child in el:
                if _local_tag(child.tag) == "tspan" and child.text:
                    txt_parts.append(child.text)
                if child.tail:
                    txt_parts.append(child.tail)
            full_txt = " ".join(p.strip() for p in txt_parts if p.strip()) if len(txt_parts) > 1 and any(_local_tag(c.tag) == "tspan" for c in el) else "".join(txt_parts).strip()
            if not full_txt:
                return
            tx, ty = _apply_mat(cur_mat, base_x, base_y)
            font = _choose_font(full_txt, fsz, bold=bold)
            bb = draw.textbbox((0, 0), full_txt, font=font)
            tw, th = bb[2] - bb[0], bb[3] - bb[1]
            if anchor == "middle":
                tx -= tw / 2.0
            elif anchor == "end":
                tx -= tw
            if baseline in ("central", "middle"):
                ty -= th / 2.0
            else:
                ty -= th * 0.85
            draw.text((tx, ty), full_txt, fill=tcol, font=font)

    for child in root:
        _render_el(child, base_mat, default_props)

    png_path.parent.mkdir(parents=True, exist_ok=True)
    im.convert("RGB").save(png_path, format="PNG")
    return pw, ph


def render_svg_to_png(svg_path: Path, png_path: Path, scale: float = 1.5) -> Dict[str, Any]:
    svg_path = svg_path.resolve()
    png_path = png_path.resolve()
    png_path.parent.mkdir(parents=True, exist_ok=True)
    _, _, vbw, vbh, ow, oh = parse_svg_geometry(svg_path)
    backend = "pillow_vector"

    # Try cairosvg first if installed
    try:
        import cairosvg  # type: ignore
        cairosvg.svg2png(url=str(svg_path), write_to=str(png_path), scale=scale)
        backend = "cairosvg"
    except Exception:
        rsvg = shutil.which("rsvg-convert")
        ink = shutil.which("inkscape")
        if rsvg:
            proc = subprocess.run([rsvg, "-z", str(scale), "-o", str(png_path), str(svg_path)], capture_output=True)
            if proc.returncode == 0 and png_path.is_file() and png_path.stat().st_size > 0:
                backend = "rsvg-convert"
        elif ink:
            proc = subprocess.run([ink, str(svg_path), "--export-type=png", f"--export-filename={png_path}"], capture_output=True)
            if proc.returncode == 0 and png_path.is_file() and png_path.stat().st_size > 0:
                backend = "inkscape"

    if backend == "pillow_vector":
        render_svg_pillow(svg_path, png_path, scale=scale)

    # Validate PNG readability, non-blankness, and orientation
    with Image.open(png_path) as im:
        im.load()
        pw, ph = im.size
        extrema = im.convert("L").getextrema()
        non_blank = extrema[0] < extrema[1]
    svg_orient = "landscape" if vbw >= vbh else "portrait"
    png_orient = "landscape" if pw >= ph else "portrait"
    return {
        "svg": str(svg_path),
        "png": str(png_path),
        "backend": backend,
        "width": pw,
        "height": ph,
        "non_blank": non_blank,
        "svg_orientation": svg_orient,
        "png_orientation": png_orient,
        "orientation_match": svg_orient == png_orient,
    }


def make_contact_sheet(image_paths: List[Path], out_path: Path, labels: Optional[List[str]] = None) -> None:
    if not image_paths:
        return
    panels: List[Tuple[str, Image.Image]] = []
    for idx, p in enumerate(image_paths):
        im = Image.open(p).convert("RGB")
        scale = min(1.0, 720.0 / max(im.width, im.height))
        if scale < 1.0:
            im = im.resize((max(1, int(round(im.width * scale))), max(1, int(round(im.height * scale)))), Image.Resampling.LANCZOS)
        lbl = labels[idx] if labels and idx < len(labels) else p.name
        panels.append((lbl, im))

    cols = min(2, len(panels))
    rows = math.ceil(len(panels) / cols)
    cell_w = max(im.width for _, im in panels) + 32
    cell_h = max(im.height for _, im in panels) + 46
    sheet = Image.new("RGB", (cols * cell_w + 20, rows * cell_h + 20), (247, 248, 250))
    draw = ImageDraw.Draw(sheet)
    font = _choose_font("Series A B C", 16, bold=True)
    for idx, (lbl, im) in enumerate(panels):
        r, c = divmod(idx, cols)
        x = 20 + c * cell_w
        y = 16 + r * cell_h
        draw.text((x, y), lbl, fill=(25, 30, 40), font=font)
        sheet.paste(im, (x, y + 26))
        draw.rectangle([x - 1, y + 25, x + im.width, y + 26 + im.height], outline=(190, 195, 205))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, format="PNG")


def main() -> int:
    if len(sys.argv) < 3:
        print("Usage: svg_renderer.py <input.svg> <output.png>", file=sys.stderr)
        return 2
    info = render_svg_to_png(Path(sys.argv[1]), Path(sys.argv[2]))
    print(json.dumps(info, ensure_ascii=False))
    return 0 if info["non_blank"] and info["orientation_match"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
