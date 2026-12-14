#!/usr/bin/env python3
"""Deterministic series style unification, asset reuse, terminology normalization & audit for G01.

Supports:
  Track A (SVG series + reusable SVG icon assets + style.json + terms.csv)
  Track B (Raster PNG/JPG series + generate_image workflow audit)

Subcommands:
  inventory     Scan /input, classify series figures vs asset icons, record baseline metrics
  build-spec    Normalize style.json, assets_map.json, terms.csv into reusable configs
  unify-svg     Apply style, asset <symbol>/<use> injection, and terms across series (+ --extra-svg)
  audit         Quantitatively audit cross-figure style, assets, terms, node counts, and PNG previews
  raster-plan   Build Track B raster style/asset plan from PNG/JPG series
  raster-audit  Verify Track B generated raster series figures and build contact sheet
  finalize      Deliver artifacts matching case.json output_contract and write result.json
  fail          Honest non-zero failure exit with result.json
"""
from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import json
import os
import re
import shutil
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import svg_renderer  # noqa: E402

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", XLINK_NS)

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_BLOCKED = 2

DEFAULT_STYLE = {
    "palette": {
        "primary": "#2563EB",
        "secondary": "#0D9488",
        "accent": "#EA580C",
        "neutral": "#64748B",
        "surface": "#EFF6FF",
        "surface_alt": "#F0FDFA",
        "background": "#FFFFFF",
        "text": "#0F172A",
        "border": "#1E3A8A",
        "arrow": "#334155",
    },
    "typography": {
        "font_family": "DejaVu Sans, Noto Sans CJK SC, Arial, sans-serif",
        "title_size": 20.0,
        "header_size": 16.0,
        "label_size": 14.0,
        "small_size": 11.0,
    },
    "geometry": {
        "stroke_width": 2.0,
        "arrow_width": 2.0,
        "corner_radius": 8.0,
    },
}


class UnifierError(RuntimeError):
    """Domain or contract error."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _slug(s: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "-", s.strip().lower()).strip("-") or "item"


def _norm_hex(col: Optional[str]) -> Optional[str]:
    if not col:
        return None
    s = col.strip().lower()
    if s in ("none", "transparent") or s.startswith("url("):
        return None
    if s in svg_renderer.NAMED_COLORS:
        r, g, b, _ = svg_renderer.NAMED_COLORS[s]
        return f"#{r:02X}{g:02X}{b:02X}"
    if s.startswith("#"):
        hx = s[1:]
        if len(hx) == 3:
            hx = "".join(c * 2 for c in hx)
        if len(hx) >= 6:
            return f"#{hx[:6].upper()}"
    m = re.match(r"rgba?\(\s*([0-9.]+)\s*,\s*([0-9.]+)\s*,\s*([0-9.]+)", s)
    if m:
        r, g, b = int(float(m.group(1))), int(float(m.group(2))), int(float(m.group(3)))
        return f"#{r:02X}{g:02X}{b:02X}"
    return None


def _is_dark_neutral(hx: str) -> bool:
    r, g, b = int(hx[1:3], 16), int(hx[3:5], 16), int(hx[5:7], 16)
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    sat = max(r, g, b) - min(r, g, b)
    return lum < 95 and sat < 35


def _is_near_white(hx: str) -> bool:
    r, g, b = int(hx[1:3], 16), int(hx[3:5], 16), int(hx[5:7], 16)
    return r >= 244 and g >= 244 and b >= 244


def _num_attr(el: ET.Element, key: str, default: float = 0.0) -> float:
    return svg_renderer._parse_num(el.attrib.get(key), default)


def _element_text(el: ET.Element) -> str:
    parts: List[str] = []
    if el.text:
        parts.append(el.text)
    for c in el:
        if _local_tag(c.tag) == "tspan" and c.text:
            parts.append(c.text)
        if c.tail:
            parts.append(c.tail)
    return " ".join(p.strip() for p in parts if p.strip()) if len(parts) > 1 and any(_local_tag(c.tag) == "tspan" for c in el) else "".join(parts).strip()


def _parse_style_str(s: Optional[str]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not s:
        return out
    for part in s.split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            out[k.strip().lower()] = v.strip()
    return out


def _get_prop(el: ET.Element, key: str) -> Optional[str]:
    st = _parse_style_str(el.attrib.get("style"))
    return st.get(key) or el.attrib.get(key)


def _set_prop(el: ET.Element, key: str, val: str) -> None:
    st = _parse_style_str(el.attrib.get("style"))
    if key in st:
        st[key] = val
        el.attrib["style"] = "; ".join(f"{k}: {v}" for k, v in st.items())
    else:
        el.attrib[key] = val


def _rect_box(el: ET.Element) -> Tuple[float, float, float, float]:
    x = _num_attr(el, "x", 0.0)
    y = _num_attr(el, "y", 0.0)
    w = _num_attr(el, "width", 0.0)
    h = _num_attr(el, "height", 0.0)
    return (x, y, x + w, y + h)


def _find_node_groups_and_boxes(root: ET.Element, vbw: float, vbh: float) -> List[Dict[str, Any]]:
    """Detect semantic stage/node groups or standalone node shapes consistently."""
    nodes: List[Dict[str, Any]] = []
    canvas_area = max(1.0, vbw * vbh)

    def _walk(parent: ET.Element, tx: float, ty: float) -> None:
        for el in parent:
            tag = _local_tag(el.tag)
            if tag in ("defs", "style", "marker", "symbol", "title", "desc", "metadata"):
                continue
            mat = svg_renderer._parse_transform(el.attrib.get("transform"))
            ntx, nty = tx + mat[4], ty + mat[5]
            cls = el.attrib.get("class", "").lower()
            eid = el.attrib.get("id", "").lower()
            role = el.attrib.get("data-role", "").lower()

            if tag == "g" and "injected-asset" not in cls:
                is_node_g = any(k in cls or k in eid or k in role for k in ("node", "stage", "step", "box", "block", "module"))
                if is_node_g:
                    # Collect bounding box & labels inside this group
                    rects = [c for c in el.iter() if _local_tag(c.tag) == "rect"]
                    texts = [_element_text(c) for c in el.iter() if _local_tag(c.tag) == "text"]
                    box = None
                    if rects:
                        rx0, ry0, rx1, ry1 = _rect_box(rects[0])
                        box = [rx0 + ntx, ry0 + nty, rx1 + ntx, ry1 + nty]
                    nodes.append({
                        "element": el,
                        "id": el.attrib.get("id", ""),
                        "class": el.attrib.get("class", ""),
                        "texts": [t for t in texts if t],
                        "box": box,
                        "local_box": list(_rect_box(rects[0])) if rects else None,
                        "offset": (ntx, nty),
                    })
                    continue
                _walk(el, ntx, nty)

    _walk(root, 0.0, 0.0)
    if nodes:
        return nodes

    # Fallback: standalone non-background shapes
    def _walk_shapes(parent: ET.Element, tx: float, ty: float) -> None:
        for el in parent:
            tag = _local_tag(el.tag)
            if tag in ("defs", "style", "marker", "symbol", "title", "desc", "metadata"):
                continue
            mat = svg_renderer._parse_transform(el.attrib.get("transform"))
            ntx, nty = tx + mat[4], ty + mat[5]
            if tag == "g":
                if "injected-asset" in el.attrib.get("class", "").lower():
                    continue
                _walk_shapes(el, ntx, nty)
            elif tag == "rect":
                x0, y0, x1, y1 = _rect_box(el)
                area = max(0.0, (x1 - x0) * (y1 - y0))
                if 150.0 <= area < 0.72 * canvas_area:
                    nodes.append({
                        "element": el,
                        "id": el.attrib.get("id", ""),
                        "class": el.attrib.get("class", ""),
                        "texts": [],
                        "box": [x0 + ntx, y0 + nty, x1 + ntx, y1 + nty],
                        "local_box": [x0, y0, x1, y1],
                        "offset": (ntx, nty),
                    })
            elif tag in ("circle", "ellipse"):
                r = _num_attr(el, "r", _num_attr(el, "rx", 0.0))
                if r >= 10.0:
                    cx, cy = _num_attr(el, "cx"), _num_attr(el, "cy")
                    nodes.append({
                        "element": el,
                        "id": el.attrib.get("id", ""),
                        "class": el.attrib.get("class", ""),
                        "texts": [],
                        "box": [cx - r + ntx, cy - r + nty, cx + r + ntx, cy + r + nty],
                        "local_box": [cx - r, cy - r, cx + r, cy + r],
                        "offset": (ntx, nty),
                    })

    _walk_shapes(root, 0.0, 0.0)
    return nodes


def inspect_svg_metrics(svg_path: Path) -> Dict[str, Any]:
    tree = ET.parse(svg_path)
    root = tree.getroot()
    _, _, vbw, vbh, ow, oh = svg_renderer.parse_svg_geometry(svg_path)
    nodes = _find_node_groups_and_boxes(root, vbw, vbh)
    texts: List[str] = []
    fills: Set[str] = set()
    strokes: Set[str] = set()
    stroke_widths: Set[float] = set()
    font_families: Set[str] = set()
    font_sizes: Set[float] = set()
    image_count = 0
    marker_ids: List[str] = []
    use_assets: Dict[str, int] = {}

    for el in root.iter():
        tag = _local_tag(el.tag)
        if tag == "image":
            image_count += 1
        elif tag == "marker" and el.attrib.get("id"):
            marker_ids.append(el.attrib["id"])
        elif tag == "use":
            da = el.attrib.get("data-asset")
            href = (el.attrib.get("href") or el.attrib.get(f"{{{XLINK_NS}}}href") or "").lstrip("#")
            key = da or (href[6:] if href.startswith("asset-") else href)
            if key:
                use_assets[key] = use_assets.get(key, 0) + 1
        elif tag == "text":
            t = _element_text(el)
            if t:
                texts.append(t)
            ff = _get_prop(el, "font-family")
            if ff:
                font_families.add(ff.strip())
            fs = _get_prop(el, "font-size")
            if fs:
                font_sizes.add(round(svg_renderer._parse_num(fs, 14.0), 2))
        if tag in ("rect", "circle", "ellipse", "polygon", "path", "line", "polyline", "text"):
            fh = _norm_hex(_get_prop(el, "fill"))
            if fh:
                fills.add(fh)
            sh = _norm_hex(_get_prop(el, "stroke"))
            if sh:
                strokes.add(sh)
            sw = _get_prop(el, "stroke-width")
            if sw:
                stroke_widths.add(round(svg_renderer._parse_num(sw, 1.0), 2))

    return {
        "path": str(svg_path),
        "name": svg_path.name,
        "sha256": sha256_file(svg_path),
        "viewBox": [0, 0, vbw, vbh] if not root.attrib.get("viewBox") else root.attrib.get("viewBox"),
        "width": ow,
        "height": oh,
        "orientation": "landscape" if vbw >= vbh else "portrait",
        "node_count": len(nodes),
        "text_count": len(texts),
        "texts": texts,
        "fills": sorted(fills),
        "strokes": sorted(strokes),
        "stroke_widths": sorted(stroke_widths),
        "font_families": sorted(font_families),
        "font_sizes": sorted(font_sizes),
        "image_count": image_count,
        "marker_ids": marker_ids,
        "used_assets": use_assets,
    }


FIGURE_SCOPE_KEYS = {"figure", "figures", "target_figure", "series", "file_scope", "diagram", "canvas"}


def _extract_asset_filenames_from_map(raw: Any) -> Set[str]:
    names: Set[str] = set()
    if isinstance(raw, str):
        if raw.lower().endswith(".svg"):
            names.add(Path(raw).name.lower())
    elif isinstance(raw, list):
        for it in raw:
            names.update(_extract_asset_filenames_from_map(it))
    elif isinstance(raw, dict):
        for k, v in raw.items():
            kl = str(k).strip().lower()
            if kl in FIGURE_SCOPE_KEYS:
                continue
            if isinstance(v, str) and v.lower().endswith(".svg"):
                names.add(Path(v).name.lower())
            elif isinstance(k, str) and k.lower().endswith(".svg"):
                names.add(Path(k).name.lower())
            else:
                names.update(_extract_asset_filenames_from_map(v))
    return names


def cmd_inventory(args: argparse.Namespace) -> int:
    input_dir = Path(args.input).resolve()
    work_dir = Path(args.work).resolve()
    work_dir.mkdir(parents=True, exist_ok=True)

    case_path = input_dir / "case.json"
    case_data = read_json(case_path) if case_path.is_file() else {}
    case_id = case_data.get("case_id") or "series-case"

    all_files = [p for p in sorted(input_dir.rglob("*")) if p.is_file()]
    style_path: Optional[Path] = None
    assets_map_path: Optional[Path] = None
    terms_path: Optional[Path] = None
    task_md_path: Optional[Path] = None
    svg_files: List[Path] = []
    raster_files: List[Path] = []

    for p in all_files:
        nl = p.name.lower()
        if nl == "task.md" and task_md_path is None:
            task_md_path = p
        elif "style" in nl and p.suffix.lower() == ".json" and style_path is None:
            style_path = p
        elif ("asset" in nl or "map" in nl) and p.suffix.lower() == ".json" and "case" not in nl and "manifest" not in nl and assets_map_path is None:
            assets_map_path = p
        elif ("term" in nl or "glossary" in nl) and p.suffix.lower() in (".csv", ".json") and terms_path is None:
            terms_path = p
        elif p.suffix.lower() == ".svg":
            svg_files.append(p)
        elif p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
            raster_files.append(p)

    mapped_asset_names: Set[str] = set()
    if assets_map_path:
        mapped_asset_names = _extract_asset_filenames_from_map(read_json(assets_map_path))

    series_svgs: List[Path] = []
    asset_svgs: List[Path] = []
    has_series_named = any("series" in p.name.lower() or "fig" in p.name.lower() for p in svg_files)
    for p in svg_files:
        nl = p.name.lower()
        rel_l = str(p.relative_to(input_dir)).lower()
        if nl in mapped_asset_names or any(k in rel_l for k in ("asset", "icon", "symbol", "sample_tube", "incubator", "plate_reader")):
            asset_svgs.append(p)
        elif has_series_named and ("series" not in nl and "fig" not in nl and "panel" not in nl and "diagram" not in nl):
            asset_svgs.append(p)
        else:
            series_svgs.append(p)

    track = "svg" if series_svgs else ("raster" if raster_files else "unknown")
    if track == "unknown":
        raise UnifierError(f"No series SVG or raster figures found under {input_dir}")

    series_baselines = [inspect_svg_metrics(p) for p in series_svgs] if track == "svg" else []
    raster_baselines = []
    if track == "raster":
        for p in raster_files:
            with Image.open(p) as im:
                raster_baselines.append({
                    "path": str(p),
                    "name": p.name,
                    "sha256": sha256_file(p),
                    "width": im.width,
                    "height": im.height,
                    "orientation": "landscape" if im.width >= im.height else "portrait",
                })

    inv = {
        "case_id": case_id,
        "track": track,
        "input_dir": str(input_dir),
        "output_root": case_data.get("output_root", "/app/output"),
        "output_contract": case_data.get("output_contract", {}),
        "style_path": str(style_path) if style_path else None,
        "assets_map_path": str(assets_map_path) if assets_map_path else None,
        "terms_path": str(terms_path) if terms_path else None,
        "task_md_path": str(task_md_path) if task_md_path else None,
        "series_svgs": [str(p) for p in series_svgs],
        "asset_svgs": [str(p) for p in asset_svgs],
        "raster_files": [str(p) for p in raster_files],
        "series_baselines": series_baselines,
        "raster_baselines": raster_baselines,
        "created_at": utc_now(),
    }
    write_json(work_dir / "inventory.json", inv)
    print(json.dumps({
        "status": "ok",
        "case_id": case_id,
        "track": track,
        "series_count": len(series_svgs) or len(raster_files),
        "asset_count": len(asset_svgs),
        "has_terms": terms_path is not None,
    }, ensure_ascii=False))
    return EXIT_OK


def _normalize_style_spec(raw: Any) -> Dict[str, Any]:
    spec = copy.deepcopy(DEFAULT_STYLE)
    if not isinstance(raw, dict):
        return spec

    # Flatten 1-level lookup for aliases while preserving palette dict
    pal_src = raw.get("palette") or raw.get("colors") or raw.get("color_palette") or {}
    if isinstance(pal_src, list):
        keys = ["primary", "secondary", "accent", "neutral"]
        pal_src = {keys[i]: pal_src[i] for i in range(min(len(keys), len(pal_src)))}
    if isinstance(pal_src, dict):
        for k, v in pal_src.items():
            hx = _norm_hex(str(v))
            if hx:
                kl = k.lower()
                if kl in spec["palette"]:
                    spec["palette"][kl] = hx
                elif kl in ("bg", "canvas"):
                    spec["palette"]["background"] = hx
                elif kl in ("fg", "ink", "font", "font_color"):
                    spec["palette"]["text"] = hx
                elif kl in ("stroke", "outline", "line"):
                    spec["palette"]["border"] = hx
                elif kl in ("connector", "edge"):
                    spec["palette"]["arrow"] = hx
                else:
                    spec["palette"][kl] = hx
    # Top-level color shortcuts
    for k, target in (("primary_color", "primary"), ("secondary_color", "secondary"), ("accent_color", "accent"), ("background", "background"), ("bg_color", "background"), ("text_color", "text"), ("border_color", "border"), ("arrow_color", "arrow")):
        if isinstance(raw.get(k), str):
            hx = _norm_hex(raw[k])
            if hx:
                spec["palette"][target] = hx

    # Typography
    typo = raw.get("typography") or raw.get("font") or raw.get("fonts") or {}
    if isinstance(typo, str):
        spec["typography"]["font_family"] = typo
        typo = {}
    for src_d in (raw, typo):
        if not isinstance(src_d, dict):
            continue
        for k in ("font_family", "family", "font"):
            if isinstance(src_d.get(k), str) and src_d[k].strip():
                spec["typography"]["font_family"] = src_d[k].strip()
                break
        for tk, aliases in (
            ("title_size", ("title_size", "title_font_size")),
            ("header_size", ("header_size", "heading_size", "subtitle_size")),
            ("label_size", ("label_size", "body_size", "node_font_size", "font_size")),
            ("small_size", ("small_size", "caption_size", "annotation_size", "edge_font_size")),
        ):
            for ak in aliases:
                if isinstance(src_d.get(ak), (int, float)):
                    spec["typography"][tk] = float(src_d[ak])
                    break

    # Geometry
    geom = raw.get("geometry") or raw.get("stroke") or raw.get("shapes") or {}
    for src_d in (raw, geom):
        if not isinstance(src_d, dict):
            continue
        for gk, aliases in (
            ("stroke_width", ("stroke_width", "border_width", "line_width")),
            ("arrow_width", ("arrow_width", "connector_width", "edge_width")),
            ("corner_radius", ("corner_radius", "border_radius", "rx", "radius")),
        ):
            for ak in aliases:
                if isinstance(src_d.get(ak), (int, float)):
                    spec["geometry"][gk] = float(src_d[ak])
                    break

    spec["source_raw"] = raw
    return spec


def _normalize_asset_mappings(raw: Any, inv: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Normalize diverse assets_map.json structures into standard rules."""
    asset_by_name = {Path(p).name.lower(): Path(p) for p in inv.get("asset_svgs", [])}
    asset_by_stem = {Path(p).stem.lower(): Path(p) for p in inv.get("asset_svgs", [])}
    input_dir = Path(inv["input_dir"])

    def _resolve_asset(val: str) -> Optional[Path]:
        s = val.strip()
        cand = input_dir / s
        if cand.is_file():
            return cand
        bn = Path(s).name.lower()
        if bn in asset_by_name:
            return asset_by_name[bn]
        st = Path(s).stem.lower()
        if st in asset_by_stem:
            return asset_by_stem[st]
        for p in asset_by_name.values():
            if st in p.stem.lower():
                return p
        return None

    items: List[Any] = []
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, dict):
        for key in ("mappings", "assets", "rules", "bindings", "stages"):
            if key in raw:
                val = raw[key]
                if isinstance(val, list):
                    items = val
                elif isinstance(val, dict):
                    items = [{"stage": k, **(v if isinstance(v, dict) else {"asset": v})} for k, v in val.items()]
                break
        else:
            items = [{"stage": k, **(v if isinstance(v, dict) else {"asset": v})} for k, v in raw.items()]

    out: List[Dict[str, Any]] = []
    for idx, it in enumerate(items):
        if not isinstance(it, dict):
            continue
        asset_ref = ""
        for k in ("asset", "file", "icon", "svg", "asset_path", "path", "symbol", "name"):
            if isinstance(it.get(k), str) and it[k].strip():
                if _resolve_asset(it[k]) is not None or k != "name":
                    asset_ref = it[k].strip()
                    break
        resolved = _resolve_asset(asset_ref) if asset_ref else None
        if resolved is None:
            continue
        stage = ""
        for k in ("stage", "node", "node_id", "target", "label", "match", "role", "object"):
            if isinstance(it.get(k), str) and it[k].strip():
                stage = it[k].strip()
                break
        count = 1
        for k in ("count", "quantity", "num", "n", "repeat"):
            if isinstance(it.get(k), (int, float)) and int(it[k]) >= 1:
                count = int(it[k])
                break
        figure = str(it.get("figure") or it.get("file_scope") or "").strip() or None
        position = str(it.get("position") or it.get("placement") or "top-right").strip().lower()
        out.append({
            "id": str(it.get("id") or f"A{idx+1:02d}"),
            "asset_slug": _slug(resolved.stem),
            "asset_file": resolved.name,
            "asset_path": str(resolved),
            "stage_match": stage,
            "count": count,
            "figure": figure,
            "position": position,
        })
    return out


def _normalize_terms_file(terms_path: Path) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    if terms_path.suffix.lower() == ".json":
        raw = read_json(terms_path)
        rows = raw.get("terms", raw) if isinstance(raw, dict) else raw
    else:
        with terms_path.open("r", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
    if not isinstance(rows, list):
        return out
    for r in rows:
        if not isinstance(r, dict):
            continue
        old_val, new_val = "", ""
        for k in ("old", "deprecated", "source", "from", "original", "variant", "nonstandard", "before"):
            for rk, rv in r.items():
                if rk.strip().lower() == k and isinstance(rv, str) and rv.strip():
                    old_val = rv.strip()
                    break
            if old_val:
                break
        for k in ("new", "canonical", "preferred", "target", "to", "standard", "after", "preferred_term"):
            for rk, rv in r.items():
                if rk.strip().lower() == k and isinstance(rv, str) and rv.strip():
                    new_val = rv.strip()
                    break
            if new_val:
                break
        if old_val and new_val and old_val != new_val:
            out.append({"old": old_val, "new": new_val})
    # Longest first to avoid partial prefix replacement
    out.sort(key=lambda x: len(x["old"]), reverse=True)
    return out


def cmd_build_spec(args: argparse.Namespace) -> int:
    work_dir = Path(args.work).resolve()
    inv = read_json(work_dir / "inventory.json")

    raw_style = read_json(Path(inv["style_path"])) if inv.get("style_path") else {}
    style_cfg = _normalize_style_spec(raw_style)
    style_cfg["case_id"] = inv["case_id"]

    raw_assets = read_json(Path(inv["assets_map_path"])) if inv.get("assets_map_path") else None
    asset_mappings = _normalize_asset_mappings(raw_assets, inv) if raw_assets is not None else []
    asset_cfg = {
        "case_id": inv["case_id"],
        "mappings": asset_mappings,
        "available_assets": [Path(p).name for p in inv.get("asset_svgs", [])],
    }

    terms = _normalize_terms_file(Path(inv["terms_path"])) if inv.get("terms_path") else []
    terms_cfg = {"case_id": inv["case_id"], "terms": terms}

    write_json(work_dir / "reusable_style_config.json", style_cfg)
    write_json(work_dir / "reusable_asset_mapping.json", asset_cfg)
    write_json(work_dir / "reusable_terms.json", terms_cfg)
    print(json.dumps({
        "status": "ok",
        "case_id": inv["case_id"],
        "palette_keys": list(style_cfg["palette"].keys()),
        "asset_mappings": len(asset_mappings),
        "terms_count": len(terms),
    }, ensure_ascii=False))
    return EXIT_OK


def _luminance(hx: str) -> float:
    r, g, b = int(hx[1:3], 16), int(hx[3:5], 16), int(hx[5:7], 16)
    return 0.299 * r + 0.587 * g + 0.114 * b


def _build_color_role_map(svg_paths: List[Path], style_cfg: Dict[str, Any]) -> Dict[str, str]:
    """Map legacy fill colors consistently across the series to style_cfg palette tokens."""
    pal = style_cfg["palette"]
    pal_values = {v.upper() for v in pal.values() if isinstance(v, str) and v.startswith("#")}
    # Prefer soft surface fills first so dark body text stays high-contrast
    raw_slots = [
        pal.get("surface", "#EFF6FF"),
        pal.get("surface_alt", pal.get("surface", "#F0FDFA")),
        pal.get("primary", "#2563EB"),
        pal.get("secondary", "#0D9488"),
        pal.get("accent", "#EA580C"),
        pal.get("neutral", "#64748B"),
    ]
    light_slots = [s.upper() for s in raw_slots if isinstance(s, str) and s.startswith("#") and _luminance(s) >= 165 and not _is_near_white(s)]
    other_slots = [s.upper() for s in raw_slots if isinstance(s, str) and s.startswith("#") and s.upper() not in light_slots and not _is_near_white(s)]
    surface_slots = (light_slots + other_slots) or ["#EFF6FF"]
    # When multiple surface tints exist, cycle light tints for light legacy boxes so text contrast stays crisp
    light_only = light_slots or surface_slots

    observed: List[str] = []
    for p in svg_paths:
        m = inspect_svg_metrics(p)
        for fh in m["fills"]:
            fu = fh.upper()
            if fu not in observed and not _is_near_white(fu) and not _is_dark_neutral(fu) and fu not in pal_values:
                observed.append(fu)
    cmap: Dict[str, str] = {}
    for idx, col in enumerate(observed):
        if _luminance(col) >= 150:
            cmap[col] = light_only[idx % len(light_only)]
        else:
            cmap[col] = surface_slots[idx % len(surface_slots)]
    return cmap


def _nearest_font_tier(size: float, typo: Dict[str, Any]) -> float:
    tiers = sorted({
        float(typo.get("small_size", 11.0)),
        float(typo.get("label_size", 14.0)),
        float(typo.get("header_size", 16.0)),
        float(typo.get("title_size", 20.0)),
    })
    return min(tiers, key=lambda t: abs(t - size))


def _apply_terms_to_text(text: str, terms: List[Dict[str, str]]) -> Tuple[str, List[Dict[str, str]]]:
    updated = text
    applied: List[Dict[str, str]] = []
    for t in terms:
        old_s, new_s = t["old"], t["new"]
        if re.fullmatch(r"[A-Za-z0-9_\-\s/]+", old_s):
            pat = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(old_s)}(?![A-Za-z0-9_])")
            new_txt, n = pat.subn(new_s, updated)
        else:
            n = updated.count(old_s)
            new_txt = updated.replace(old_s, new_s)
        if n > 0:
            updated = new_txt
            applied.append({"old": old_s, "new": new_s, "count": n})
    return updated, applied


def _ensure_defs(root: ET.Element) -> ET.Element:
    for c in root:
        if _local_tag(c.tag) == "defs":
            return c
    defs = ET.Element(f"{{{SVG_NS}}}defs")
    root.insert(0, defs)
    return defs


def _inject_unified_defs_and_style(root: ET.Element, style_cfg: Dict[str, Any]) -> None:
    pal = style_cfg["palette"]
    typo = style_cfg["typography"]
    geom = style_cfg["geometry"]
    defs = _ensure_defs(root)

    # Remove stale injected style/marker if re-running
    for c in list(root):
        if _local_tag(c.tag) == "style" and c.attrib.get("id") == "g01-unified-style":
            root.remove(c)
    for c in list(defs):
        if _local_tag(c.tag) == "marker" and c.attrib.get("id") == "arrow-unified":
            defs.remove(c)

    style_el = ET.Element(f"{{{SVG_NS}}}style", {"id": "g01-unified-style"})
    style_el.text = (
        f"text, tspan {{ font-family: {typo['font_family']}; }}\n"
        f".unified-arrow {{ stroke: {pal['arrow']}; stroke-width: {geom['arrow_width']}; fill: none; }}\n"
    )
    root.insert(1 if len(root) > 0 and _local_tag(root[0].tag) == "defs" else 0, style_el)

    marker = ET.SubElement(defs, f"{{{SVG_NS}}}marker", {
        "id": "arrow-unified",
        "viewBox": "0 0 10 10",
        "refX": "9",
        "refY": "5",
        "markerWidth": "7",
        "markerHeight": "7",
        "orient": "auto-start-reverse",
    })
    ET.SubElement(marker, f"{{{SVG_NS}}}path", {"d": "M 0 1 L 10 5 L 0 9 z", "fill": pal["arrow"]})


def _recolor_and_register_asset_symbol(defs: ET.Element, asset_path: Path, slug: str, style_cfg: Dict[str, Any]) -> Tuple[str, float, float]:
    sym_id = f"asset-{slug}"
    for c in list(defs):
        if _local_tag(c.tag) == "symbol" and c.attrib.get("id") == sym_id:
            defs.remove(c)

    atree = ET.parse(asset_path)
    aroot = atree.getroot()
    _, _, vb_w, vb_h, _, _ = svg_renderer.parse_svg_geometry(asset_path)
    vb = aroot.attrib.get("viewBox") or f"0 0 {vb_w:g} {vb_h:g}"
    sym = ET.SubElement(defs, f"{{{SVG_NS}}}symbol", {"id": sym_id, "viewBox": vb})

    pal = style_cfg["palette"]

    def _clone_clean(el: ET.Element, idx_prefix: str) -> ET.Element:
        tag = _local_tag(el.tag)
        new_el = ET.Element(f"{{{SVG_NS}}}{tag}")
        for k, v in el.attrib.items():
            if k == "id":
                new_el.attrib["id"] = f"{sym_id}-{v}"
            else:
                new_el.attrib[k] = v
        # Harmonize asset strokes/fills to series palette
        fh = _norm_hex(_get_prop(new_el, "fill"))
        if fh:
            _set_prop(new_el, "fill", pal["surface"] if _is_near_white(fh) else pal["primary"])
        sh = _norm_hex(_get_prop(new_el, "stroke"))
        if sh:
            _set_prop(new_el, "stroke", pal["border"])
        new_el.text = el.text
        new_el.tail = el.tail
        for ci, ch in enumerate(el):
            if _local_tag(ch.tag) not in ("defs", "style", "metadata", "title", "desc"):
                new_el.append(_clone_clean(ch, f"{idx_prefix}-{ci}"))
        return new_el

    for ci, child in enumerate(aroot):
        if _local_tag(child.tag) not in ("defs", "style", "metadata", "title", "desc"):
            sym.append(_clone_clean(child, str(ci)))
    return sym_id, vb_w, vb_h


def _match_node_for_mapping(nodes: List[Dict[str, Any]], stage_match: str) -> Optional[Dict[str, Any]]:
    if not stage_match:
        return nodes[0] if nodes else None
    key = stage_match.strip().lower()
    # 1. Exact id or class match
    for n in nodes:
        if n["id"].lower() == key or key in n["class"].lower().split():
            return n
    # 2. Text substring match
    for n in nodes:
        joined = " ".join(n["texts"]).lower()
        if key in joined or key in n["id"].lower():
            return n
    # 3. Token overlap
    tokens = [t for t in re.split(r"[\s_\-]+", key) if len(t) >= 2]
    for n in nodes:
        hay = (n["id"] + " " + n["class"] + " " + " ".join(n["texts"])).lower()
        if tokens and all(t in hay for t in tokens):
            return n
    return None


def _unify_single_svg(
    svg_path: Path,
    out_svg: Path,
    style_cfg: Dict[str, Any],
    color_role_map: Dict[str, str],
    asset_mappings: List[Dict[str, Any]],
    terms: List[Dict[str, str]],
) -> Dict[str, Any]:
    tree = ET.parse(svg_path)
    root = tree.getroot()
    _, _, vbw, vbh, _, _ = svg_renderer.parse_svg_geometry(svg_path)
    if not root.attrib.get("viewBox"):
        root.attrib["viewBox"] = f"0 0 {vbw:g} {vbh:g}"

    pal = style_cfg["palette"]
    typo = style_cfg["typography"]
    geom = style_cfg["geometry"]
    pal_set = {v.upper() for v in pal.values() if isinstance(v, str) and v.startswith("#")}
    canvas_area = max(1.0, vbw * vbh)

    _inject_unified_defs_and_style(root, style_cfg)
    defs = _ensure_defs(root)

    # Unify existing markers to arrow color
    for el in root.iter():
        if _local_tag(el.tag) == "marker" and el.attrib.get("id") != "arrow-unified":
            for mc in el.iter():
                if _local_tag(mc.tag) in ("path", "polygon", "polyline"):
                    if _norm_hex(_get_prop(mc, "fill")):
                        _set_prop(mc, "fill", pal["arrow"])
                    if _norm_hex(_get_prop(mc, "stroke")):
                        _set_prop(mc, "stroke", pal["arrow"])

    terms_applied: List[Dict[str, str]] = []

    # Normalize styles & terminology across existing elements (skip <defs>)
    def _style_walk(el: ET.Element) -> None:
        tag = _local_tag(el.tag)
        if tag in ("defs", "style", "marker", "symbol"):
            return
        if tag in ("rect", "circle", "ellipse", "polygon"):
            # Check if full-canvas background rect
            is_bg = False
            if tag == "rect":
                x0, y0, x1, y1 = _rect_box(el)
                if (x1 - x0) * (y1 - y0) >= 0.85 * canvas_area:
                    is_bg = True
                    _set_prop(el, "fill", pal["background"])
                    if _norm_hex(_get_prop(el, "stroke")):
                        _set_prop(el, "stroke", pal["border"])
            if not is_bg:
                fh = _norm_hex(_get_prop(el, "fill"))
                if fh:
                    fu = fh.upper()
                    if _is_near_white(fu):
                        _set_prop(el, "fill", pal["surface"])
                    elif _is_dark_neutral(fu):
                        _set_prop(el, "fill", pal["primary"])
                    elif fu in color_role_map:
                        _set_prop(el, "fill", color_role_map[fu])
                    elif fu not in pal_set:
                        _set_prop(el, "fill", pal["surface"])
                sh = _norm_hex(_get_prop(el, "stroke"))
                if sh:
                    _set_prop(el, "stroke", pal["border"])
                    _set_prop(el, "stroke-width", f"{geom['stroke_width']:g}")
                if tag == "rect" and geom.get("corner_radius") is not None:
                    _set_prop(el, "rx", f"{geom['corner_radius']:g}")
                    _set_prop(el, "ry", f"{geom['corner_radius']:g}")

        elif tag in ("line", "polyline", "path"):
            sh = _norm_hex(_get_prop(el, "stroke"))
            fh = _norm_hex(_get_prop(el, "fill"))
            has_marker = bool(_get_prop(el, "marker-end") or _get_prop(el, "marker-start"))
            if sh or has_marker or tag in ("line", "polyline"):
                _set_prop(el, "stroke", pal["arrow"])
                _set_prop(el, "stroke-width", f"{geom['arrow_width']:g}")
                if _get_prop(el, "marker-end") and _get_prop(el, "marker-end") != "none":
                    _set_prop(el, "marker-end", "url(#arrow-unified)")
            if fh and not has_marker and tag == "path":
                fu = fh.upper()
                _set_prop(el, "fill", color_role_map.get(fu, pal["primary"] if fu not in pal_set else fu))

        elif tag in ("text", "tspan"):
            _set_prop(el, "font-family", typo["font_family"])
            fh = _norm_hex(_get_prop(el, "fill"))
            if fh or tag == "text":
                _set_prop(el, "fill", pal["text"])
            fs = _get_prop(el, "font-size")
            if fs:
                cur_sz = svg_renderer._parse_num(fs, float(typo["label_size"]))
                _set_prop(el, "font-size", f"{_nearest_font_tier(cur_sz, typo):g}")
            elif tag == "text":
                _set_prop(el, "font-size", f"{float(typo['label_size']):g}")

            if terms:
                if el.text:
                    nt, ap = _apply_terms_to_text(el.text, terms)
                    el.text = nt
                    terms_applied.extend(ap)
                if el.tail:
                    nt, ap = _apply_terms_to_text(el.tail, terms)
                    el.tail = nt
                    terms_applied.extend(ap)

        for ch in el:
            _style_walk(ch)

    for child in root:
        _style_walk(child)

    # Post-pass 1: ensure text contrast on dark node fills & wrap/fit long labels inside node rects
    from PIL import ImageDraw as _IDraw  # noqa: E402
    _dummy_draw = _IDraw.Draw(Image.new("RGB", (8, 8)))
    nodes_after = _find_node_groups_and_boxes(root, vbw, vbh)
    min_fs = max(9.0, float(typo.get("small_size", 11.0)) - 1.5)
    for nd in nodes_after:
        container = nd["element"]
        if _local_tag(container.tag) != "g" or not nd.get("local_box"):
            continue
        bx0, by0, bx1, by1 = nd["local_box"]
        box_w = max(20.0, bx1 - bx0)
        box_h = max(20.0, by1 - by0)
        rects = [c for c in container if _local_tag(c.tag) == "rect"]
        box_fill = _norm_hex(_get_prop(rects[0], "fill")) if rects else None
        is_dark_box = bool(box_fill and _luminance(box_fill) < 130)

        for tel in list(container.iter()):
            if _local_tag(tel.tag) != "text":
                continue
            if is_dark_box:
                _set_prop(tel, "fill", pal.get("background", "#FFFFFF"))
            # Fit text width cleanly inside box_w - 14
            txt_content = _element_text(tel)
            if not txt_content:
                continue
            cur_fs = svg_renderer._parse_num(_get_prop(tel, "font-size"), float(typo["label_size"]))
            avail_w = max(16.0, box_w - 14.0)
            fits_single = False
            chosen_fs = cur_fs
            for cand_fs in [cur_fs, max(min_fs, cur_fs - 2.0), min_fs]:
                font = svg_renderer._choose_font(txt_content, int(round(cand_fs)))
                bb = _dummy_draw.textbbox((0, 0), txt_content, font=font)
                if (bb[2] - bb[0]) <= avail_w:
                    chosen_fs = cand_fs
                    fits_single = True
                    break
            _set_prop(tel, "font-size", f"{chosen_fs:g}")
            if not fits_single and " " in txt_content and not any(_local_tag(c.tag) == "tspan" for c in tel):
                words = txt_content.split()
                best_split = None
                for sp in range(1, len(words)):
                    l1 = " ".join(words[:sp])
                    l2 = " ".join(words[sp:])
                    diff_len = abs(len(l1) - len(l2))
                    if best_split is None or diff_len < best_split[0]:
                        best_split = (diff_len, l1, l2)
                if best_split is not None:
                    _, l1, l2 = best_split
                    tx = _num_attr(tel, "x", (bx0 + bx1) / 2.0)
                    cy = (by0 + by1) / 2.0
                    lh = chosen_fs * 1.25
                    tel.text = None
                    for c in list(tel):
                        tel.remove(c)
                    ts1 = ET.SubElement(tel, f"{{{SVG_NS}}}tspan", {"x": f"{tx:g}", "y": f"{cy - lh * 0.35:.1f}"})
                    ts1.text = l1
                    ts2 = ET.SubElement(tel, f"{{{SVG_NS}}}tspan", {"x": f"{tx:g}", "y": f"{cy + lh * 0.65:.1f}"})
                    ts2.text = l2

    # Asset reuse & injection (after style unification so symbols inherit unified palette)
    nodes = _find_node_groups_and_boxes(root, vbw, vbh)
    asset_report: List[Dict[str, Any]] = []
    # Count already existing <use>
    existing_counts: Dict[str, int] = {}
    for el in root.iter():
        if _local_tag(el.tag) == "use":
            da = el.attrib.get("data-asset")
            href = (el.attrib.get("href") or el.attrib.get(f"{{{XLINK_NS}}}href") or "").lstrip("#")
            key = da or (href[6:] if href.startswith("asset-") else href)
            if key:
                existing_counts[key] = existing_counts.get(key, 0) + 1

    for m in asset_mappings:
        if m.get("figure") and m["figure"].lower() != svg_path.name.lower():
            continue
        apath = Path(m["asset_path"])
        if not apath.is_file():
            continue
        slug = m["asset_slug"]
        sym_id, avw, avh = _recolor_and_register_asset_symbol(defs, apath, slug, style_cfg)
        target_node = _match_node_for_mapping(nodes, m["stage_match"])
        req_count = int(m["count"])
        cur_count = existing_counts.get(slug, 0)
        to_add = max(0, req_count - cur_count)

        if target_node is not None and target_node.get("box") is not None and to_add > 0:
            bx0, by0, bx1, by1 = target_node["box"]
            bw = max(20.0, bx1 - bx0)
            bh = max(20.0, by1 - by0)
            icon_sz = max(14.0, min(26.0, bh * 0.34, (bw * 0.45) / max(1, to_add)))
            gap = 4.0
            # Place non-overlapping badge row at top-right or top-left inside box
            container = target_node["element"]
            use_parent = container if _local_tag(container.tag) == "g" else root
            ox, oy = target_node["offset"] if use_parent is container else (0.0, 0.0)
            # If parent is the node group, convert global box to local coords
            lx1 = bx1 - ox
            ly0 = by0 - oy
            lx0 = bx0 - ox
            ly1 = by1 - oy

            asset_g = ET.SubElement(use_parent, f"{{{SVG_NS}}}g", {"class": "injected-asset", "data-asset": slug})
            for idx in range(to_add):
                if m.get("position") == "left":
                    ix = lx0 + 6.0 + idx * (icon_sz + gap)
                    iy = ly0 + max(4.0, (bh - icon_sz) / 2.0)
                else:
                    ix = lx1 - 6.0 - (to_add - idx) * icon_sz - (to_add - 1 - idx) * gap
                    iy = ly0 + 5.0
                ET.SubElement(asset_g, f"{{{SVG_NS}}}use", {
                    "href": f"#{sym_id}",
                    f"{{{XLINK_NS}}}href": f"#{sym_id}",
                    "data-asset": slug,
                    "x": f"{ix:.1f}",
                    "y": f"{iy:.1f}",
                    "width": f"{icon_sz:.1f}",
                    "height": f"{icon_sz:.1f}",
                })
            # Slightly shift centered text downward if icon sits at top-right/top and overlaps upper band
            if _local_tag(container.tag) == "g" and m.get("position") != "left":
                for tel in container.iter():
                    if _local_tag(tel.tag) == "text":
                        ty = _num_attr(tel, "y", 0.0)
                        if ly0 <= ty <= ly0 + icon_sz + 14.0 and ly0 + bh > ty + 12.0:
                            tel.attrib["y"] = f"{min(ly1 - 8.0, ty + icon_sz * 0.42):.1f}"
            existing_counts[slug] = cur_count + to_add
        elif to_add > 0:
            # Fallback placement inside canvas footer if no box matched
            asset_g = ET.SubElement(root, f"{{{SVG_NS}}}g", {"class": "injected-asset", "data-asset": slug})
            for idx in range(to_add):
                ix = 16.0 + idx * 28.0
                iy = max(8.0, vbh - 34.0)
                ET.SubElement(asset_g, f"{{{SVG_NS}}}use", {
                    "href": f"#{sym_id}",
                    f"{{{XLINK_NS}}}href": f"#{sym_id}",
                    "data-asset": slug,
                    "x": f"{ix:.1f}",
                    "y": f"{iy:.1f}",
                    "width": "22",
                    "height": "22",
                })
            existing_counts[slug] = cur_count + to_add

        asset_report.append({
            "asset": m["asset_file"],
            "slug": slug,
            "stage_match": m["stage_match"],
            "matched_node": target_node["id"] if target_node else None,
            "required_count": req_count,
            "final_count": existing_counts.get(slug, 0),
        })

    out_svg.parent.mkdir(parents=True, exist_ok=True)
    tree.write(out_svg, encoding="unicode", xml_declaration=True)
    return {
        "svg": str(out_svg),
        "terms_applied": terms_applied,
        "assets": asset_report,
    }


def cmd_unify_svg(args: argparse.Namespace) -> int:
    work_dir = Path(args.work).resolve()
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    inv = read_json(work_dir / "inventory.json")
    style_cfg = read_json(Path(args.apply_config).resolve()) if args.apply_config else read_json(work_dir / "reusable_style_config.json")
    asset_cfg = read_json(Path(args.apply_assets).resolve()) if args.apply_assets else read_json(work_dir / "reusable_asset_mapping.json")
    terms_cfg = read_json(work_dir / "reusable_terms.json") if (work_dir / "reusable_terms.json").is_file() else {"terms": []}

    svg_inputs = [Path(p) for p in inv.get("series_svgs", [])]
    extra_svgs = [Path(p).resolve() for p in (args.extra_svg or [])]
    all_svgs = svg_inputs + extra_svgs
    if not all_svgs:
        raise UnifierError("No SVG inputs to unify")

    color_role_map = _build_color_role_map(all_svgs, style_cfg)
    asset_mappings = asset_cfg.get("mappings", [])
    terms = terms_cfg.get("terms", [])

    unified_records: List[Dict[str, Any]] = []
    png_paths: List[Path] = []
    png_labels: List[str] = []

    for p in all_svgs:
        out_svg = out_dir / p.name
        out_png = out_dir / f"{p.stem}.png"
        u_info = _unify_single_svg(p, out_svg, style_cfg, color_role_map, asset_mappings, terms)
        r_info = svg_renderer.render_svg_to_png(out_svg, out_png)
        metrics = inspect_svg_metrics(out_svg)
        unified_records.append({
            "source_svg": str(p),
            "unified_svg": str(out_svg),
            "preview_png": str(out_png),
            "render": r_info,
            "metrics": metrics,
            "terms_applied": u_info["terms_applied"],
            "assets": u_info["assets"],
        })
        png_paths.append(out_png)
        png_labels.append(p.name)

    contact_path = out_dir / "series_contact_sheet.png"
    svg_renderer.make_contact_sheet(png_paths, contact_path, labels=png_labels)

    manifest = {
        "case_id": inv["case_id"],
        "track": "svg",
        "color_role_map": color_role_map,
        "figures": unified_records,
        "contact_sheet": str(contact_path),
        "updated_at": utc_now(),
    }
    write_json(work_dir / "unified_manifest.json", manifest)
    write_json(work_dir / "asset_injection_report.json", {
        "case_id": inv["case_id"],
        "figures": [{"name": r["metrics"]["name"], "assets": r["assets"]} for r in unified_records],
    })
    write_json(work_dir / "terms_audit.json", {
        "case_id": inv["case_id"],
        "figures": [{"name": r["metrics"]["name"], "terms_applied": r["terms_applied"]} for r in unified_records],
    })
    print(json.dumps({"status": "ok", "unified_count": len(unified_records), "contact_sheet": str(contact_path)}, ensure_ascii=False))
    return EXIT_OK


def cmd_audit(args: argparse.Namespace) -> int:
    work_dir = Path(args.work).resolve()
    inv = read_json(work_dir / "inventory.json")
    style_cfg = read_json(work_dir / "reusable_style_config.json")
    asset_cfg = read_json(work_dir / "reusable_asset_mapping.json")
    terms_cfg = read_json(work_dir / "reusable_terms.json")
    manifest = read_json(work_dir / "unified_manifest.json")

    baselines_by_name = {b["name"]: b for b in inv.get("series_baselines", [])}
    pal = style_cfg["palette"]
    allowed_colors = {v.upper() for v in pal.values() if isinstance(v, str) and v.startswith("#")}
    expected_ff = style_cfg["typography"]["font_family"]
    terms = terms_cfg.get("terms", [])
    mappings = asset_cfg.get("mappings", [])

    failures: List[str] = []
    fig_reports: List[Dict[str, Any]] = []
    observed_fonts: Set[str] = set()

    for rec in manifest.get("figures", []):
        svg_p = Path(rec["unified_svg"])
        png_p = Path(rec["preview_png"])
        m = inspect_svg_metrics(svg_p)
        base = baselines_by_name.get(m["name"])
        if base is None:
            # Extra figure added incrementally via --extra-svg
            base = inspect_svg_metrics(Path(rec["source_svg"]))

        node_ok = m["node_count"] == base["node_count"]
        orient_ok = m["orientation"] == base["orientation"]
        ff_ok = all(ff == expected_ff for ff in m["font_families"]) if m["font_families"] else True
        observed_fonts.update(m["font_families"])
        stray_colors = [c for c in (m["fills"] + m["strokes"]) if c.upper() not in allowed_colors]
        colors_ok = len(stray_colors) == 0
        editable_ok = m["image_count"] == 0 and m["text_count"] > 0

        # Check deprecated terms remaining
        remaining_terms: List[str] = []
        for t in terms:
            old_s = t["old"]
            for txt in m["texts"]:
                if re.fullmatch(r"[A-Za-z0-9_\-\s/]+", old_s):
                    if re.search(rf"(?<![A-Za-z0-9_]){re.escape(old_s)}(?![A-Za-z0-9_])", txt):
                        remaining_terms.append(old_s)
                elif old_s in txt:
                    remaining_terms.append(old_s)
        terms_ok = len(remaining_terms) == 0

        # Check asset symbols & broken hrefs
        root = ET.parse(svg_p).getroot()
        defined_ids = {el.attrib["id"] for el in root.iter() if el.attrib.get("id")}
        broken_refs = []
        for el in root.iter():
            if _local_tag(el.tag) == "use":
                ref = (el.attrib.get("href") or el.attrib.get(f"{{{XLINK_NS}}}href") or "").lstrip("#")
                if ref and ref not in defined_ids:
                    broken_refs.append(ref)

        # PNG preview check
        png_ok = False
        if png_p.is_file() and png_p.stat().st_size > 0:
            with Image.open(png_p) as pim:
                pim.load()
                ext = pim.convert("L").getextrema()
                png_orient = "landscape" if pim.width >= pim.height else "portrait"
                png_ok = (ext[0] < ext[1]) and (png_orient == m["orientation"])

        if not node_ok:
            failures.append(f"{m['name']}: node_count changed {base['node_count']} -> {m['node_count']}")
        if not orient_ok:
            failures.append(f"{m['name']}: orientation changed {base['orientation']} -> {m['orientation']}")
        if not ff_ok:
            failures.append(f"{m['name']}: font_family mismatch {m['font_families']} != [{expected_ff}]")
        if not colors_ok:
            failures.append(f"{m['name']}: stray unmapped colors {stray_colors}")
        if not editable_ok:
            failures.append(f"{m['name']}: SVG editability failed (image_count={m['image_count']}, text_count={m['text_count']})")
        if not terms_ok:
            failures.append(f"{m['name']}: deprecated terms remain {sorted(set(remaining_terms))}")
        if broken_refs:
            failures.append(f"{m['name']}: broken <use> hrefs {broken_refs}")
        if not png_ok:
            failures.append(f"{m['name']}: invalid or orientation-mismatched PNG preview")

        fig_reports.append({
            "name": m["name"],
            "node_count_before": base["node_count"],
            "node_count_after": m["node_count"],
            "orientation": m["orientation"],
            "font_families": m["font_families"],
            "stray_colors": stray_colors,
            "used_assets": m["used_assets"],
            "remaining_terms": sorted(set(remaining_terms)),
            "png_ok": png_ok,
            "pass": node_ok and orient_ok and ff_ok and colors_ok and editable_ok and terms_ok and not broken_refs and png_ok,
        })

    # Series-wide asset compliance check
    asset_checks: List[Dict[str, Any]] = []
    for mp in mappings:
        slug = mp["asset_slug"]
        req = int(mp["count"])
        scoped = [r for r in fig_reports if not mp.get("figure") or r["name"].lower() == mp["figure"].lower()]
        # Each targeted figure or total across series should match
        matched_figs = [r["name"] for r in scoped if r["used_assets"].get(slug, 0) >= req]
        ok = len(matched_figs) > 0
        if not ok:
            failures.append(f"Asset '{mp['asset_file']}' (required count={req} at stage '{mp['stage_match']}') missing in series")
        asset_checks.append({
            "asset": mp["asset_file"],
            "slug": slug,
            "required_count": req,
            "matched_figures": matched_figs,
            "pass": ok,
        })

    cross_font_ok = len(observed_fonts) <= 1
    if not cross_font_ok:
        failures.append(f"Cross-figure font_families not unified: {sorted(observed_fonts)}")

    all_pass = len(failures) == 0 and len(fig_reports) > 0
    audit = {
        "case_id": inv["case_id"],
        "track": "svg",
        "figures_checked": len(fig_reports),
        "figures": fig_reports,
        "asset_checks": asset_checks,
        "cross_figure_font_unified": cross_font_ok,
        "failures": failures,
        "all_pass": all_pass,
        "audited_at": utc_now(),
    }
    write_json(Path(args.out).resolve(), audit)
    print(json.dumps({"status": "ok" if all_pass else "failed", "all_pass": all_pass, "figures_checked": len(fig_reports), "failures": failures}, ensure_ascii=False))
    return EXIT_OK if all_pass else EXIT_FAIL


def cmd_raster_plan(args: argparse.Namespace) -> int:
    work_dir = Path(args.work).resolve()
    inv = read_json(work_dir / "inventory.json")
    style_cfg = read_json(work_dir / "reusable_style_config.json")
    raster_dir = work_dir / "raster_inputs"
    raster_dir.mkdir(parents=True, exist_ok=True)
    for b in inv.get("raster_baselines", []):
        src = Path(b["path"])
        shutil.copyfile(src, raster_dir / src.name)
    plan = {
        "case_id": inv["case_id"],
        "track": "raster",
        "palette": style_cfg["palette"],
        "typography": style_cfg["typography"],
        "figures": inv.get("raster_baselines", []),
        "prompt_rule": "Pass the chosen style reference image + required asset images into generate_image(..., detail='fine'), keep exact palette, typography, aspect ratio, node counts, and scientific labels.",
    }
    write_json(work_dir / "raster_plan.json", plan)
    print(json.dumps({"status": "ok", "track": "raster", "figures": len(plan["figures"])}, ensure_ascii=False))
    return EXIT_OK


def cmd_raster_audit(args: argparse.Namespace) -> int:
    work_dir = Path(args.work).resolve()
    inv = read_json(work_dir / "inventory.json")
    out_dir = Path(args.unified_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    baselines = {b["name"]: b for b in inv.get("raster_baselines", [])}
    cand_imgs = sorted([p for p in out_dir.iterdir() if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg") and p.name != "series_contact_sheet.png"])
    failures: List[str] = []
    fig_reports: List[Dict[str, Any]] = []
    for p in cand_imgs:
        with Image.open(p) as im:
            im.load()
            orient = "landscape" if im.width >= im.height else "portrait"
            ext = im.convert("L").getextrema()
            non_blank = ext[0] < ext[1]
            base = baselines.get(p.name)
            orient_ok = (orient == base["orientation"]) if base else True
            if not non_blank:
                failures.append(f"{p.name}: blank raster image")
            if not orient_ok:
                failures.append(f"{p.name}: orientation changed {base['orientation']} -> {orient}")
            fig_reports.append({"name": p.name, "width": im.width, "height": im.height, "orientation": orient, "pass": non_blank and orient_ok})
    if not fig_reports:
        failures.append("No candidate raster figures found")
    svg_renderer.make_contact_sheet(cand_imgs, out_dir / "series_contact_sheet.png")
    all_pass = len(failures) == 0
    audit = {"case_id": inv["case_id"], "track": "raster", "figures": fig_reports, "failures": failures, "all_pass": all_pass, "audited_at": utc_now()}
    write_json(Path(args.out).resolve(), audit)
    print(json.dumps({"status": "ok" if all_pass else "failed", "all_pass": all_pass, "failures": failures}, ensure_ascii=False))
    return EXIT_OK if all_pass else EXIT_FAIL


def _contract_relpath(spec: Any) -> Optional[str]:
    if isinstance(spec, str) and spec.strip():
        return spec.strip()
    if isinstance(spec, dict):
        for k in ("value", "path", "default", "file"):
            if isinstance(spec.get(k), str) and spec[k].strip():
                return spec[k].strip()
    return None


def cmd_finalize(args: argparse.Namespace) -> int:
    work_dir = Path(args.work).resolve()
    inv = read_json(work_dir / "inventory.json")
    case_path = Path(args.case).resolve() if args.case and Path(args.case).is_file() else None
    case = read_json(case_path) if case_path else {}
    case_id = case.get("case_id") or inv["case_id"]
    contract = case.get("output_contract") or inv.get("output_contract") or {}

    audit_path = Path(args.audit).resolve() if args.audit else (work_dir / "consistency_audit.json")
    audit = read_json(audit_path)
    if audit.get("all_pass") is not True:
        raise UnifierError(f"Cannot finalize when audit all_pass != True: {audit.get('failures')}")

    unified_dir = Path(args.unified_dir).resolve()
    output_root = Path(args.output or case.get("output_root") or "/app/output").resolve()
    output_root.mkdir(parents=True, exist_ok=True)

    style_cfg_p = work_dir / "reusable_style_config.json"
    asset_map_p = work_dir / "reusable_asset_mapping.json"
    manifest_p = work_dir / "unified_manifest.json"
    manifest = read_json(manifest_p) if manifest_p.is_file() else {"figures": []}

    unified_svgs = sorted(unified_dir.glob("*.svg"))
    unified_pngs = sorted([p for p in unified_dir.glob("*.png") if p.name != "series_contact_sheet.png"])
    contact_sheet = unified_dir / "series_contact_sheet.png"

    # Auto-generate concise changes.md if caller didn't supply one
    changes_p = Path(args.changes).resolve() if args.changes else (work_dir / "changes.md")
    if not changes_p.is_file():
        lines = [
            f"# Series Style & Asset Unification Summary ({case_id})",
            "",
            f"- Track: `{audit.get('track', 'svg')}`",
            f"- Figures unified: {len(unified_svgs) or len(unified_pngs)}",
            f"- Audit all_pass: `{audit.get('all_pass')}`",
            "",
            "## Figures",
        ]
        for fg in audit.get("figures", []):
            lines.append(f"- `{fg['name']}`: orientation={fg['orientation']}, nodes={fg.get('node_count_after', 'N/A')}, assets={fg.get('used_assets', {})}")
        changes_p.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Known single-file mapping
    single_sources: Dict[str, Path] = {
        "style_config": style_cfg_p,
        "style": style_cfg_p,
        "style_rules": style_cfg_p,
        "asset_mapping": asset_map_p,
        "assets_map": asset_map_p,
        "asset_map": asset_map_p,
        "audit": audit_path,
        "consistency_audit": audit_path,
        "changes": changes_p,
        "contact_sheet": contact_sheet,
        "comparison": contact_sheet,
    }
    for sp in unified_svgs:
        single_sources[sp.stem] = sp
        single_sources[f"{sp.stem}_svg"] = sp
    for pp in unified_pngs:
        single_sources[f"{pp.stem}_png"] = pp
    if unified_svgs:
        single_sources.setdefault("figure_svg", unified_svgs[0])
    if unified_pngs:
        single_sources.setdefault("figure", unified_pngs[0])
        single_sources.setdefault("figure_png", unified_pngs[0])

    extra_map: Dict[str, Path] = {}
    for item in args.extra or []:
        if "=" in item:
            ek, ep = item.split("=", 1)
            extra_map[ek.strip()] = Path(ep.strip()).resolve()
    single_sources.update(extra_map)

    delivered_fields: Dict[str, Any] = {}
    delivered_artifacts: Dict[str, Any] = {}

    def _copy_out(src: Path, rel: str) -> str:
        dst = output_root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        if not dst.is_file() or dst.stat().st_size == 0:
            raise UnifierError(f"Empty or missing output file: {dst}")
        delivered_artifacts[rel] = {"path": str(dst), "sha256": sha256_file(dst), "bytes": dst.stat().st_size}
        return rel

    for key, spec in contract.items():
        is_req = True if not isinstance(spec, dict) else bool(spec.get("required", True))
        kl = key.lower()
        # List-type contract field (e.g. figures: ["figures/series_a.svg", ...])
        if isinstance(spec, list) or (isinstance(spec, dict) and spec.get("type") == "array"):
            target_list = spec if isinstance(spec, list) else spec.get("value")
            if isinstance(target_list, list) and target_list:
                out_rels = []
                for rel in target_list:
                    bn = Path(str(rel)).name
                    cand = unified_dir / bn
                    if cand.is_file():
                        out_rels.append(_copy_out(cand, str(rel)))
                    elif is_req:
                        raise UnifierError(f"Contract array item '{rel}' not found in {unified_dir}")
                delivered_fields[key] = out_rels
            else:
                src_pool = unified_pngs if "png" in kl or "preview" in kl else (unified_svgs or unified_pngs)
                delivered_fields[key] = [_copy_out(p, f"figures/{p.name}") for p in src_pool]
            continue

        rel = _contract_relpath(spec)
        if rel is None:
            if is_req and kl in ("figures", "previews", "outputs"):
                src_pool = unified_pngs if "png" in kl or "preview" in kl else (unified_svgs or unified_pngs)
                delivered_fields[key] = [_copy_out(p, f"figures/{p.name}") for p in src_pool]
                continue
            elif is_req:
                raise UnifierError(f"Required contract field '{key}' has no path value")
            continue

        # Match by filename inside unified_dir or single_sources
        cand_by_name = unified_dir / Path(rel).name
        src = cand_by_name if cand_by_name.is_file() else single_sources.get(key)
        if src is None and rel.endswith(".svg") and unified_svgs:
            src = unified_svgs[0]
        if src is None and rel.endswith(".png") and unified_pngs:
            src = unified_pngs[0]
        if src is None or not src.is_file():
            if is_req:
                raise UnifierError(f"Missing artifact for required contract field '{key}' -> '{rel}'")
            continue
        delivered_fields[key] = _copy_out(src, rel)

    # Always also deliver full unified series figures, previews, style_config, asset_mapping, audit, changes into output_root
    figures_delivered: List[Dict[str, str]] = []
    for sp in unified_svgs:
        rel_svg = f"figures/{sp.name}"
        _copy_out(sp, rel_svg)
        pp = unified_dir / f"{sp.stem}.png"
        rel_png = f"figures/{pp.name}" if pp.is_file() else ""
        if pp.is_file():
            _copy_out(pp, rel_png)
        figures_delivered.append({"svg": rel_svg, "png": rel_png})

    if not unified_svgs:
        for pp in unified_pngs:
            rel_png = f"figures/{pp.name}"
            _copy_out(pp, rel_png)
            figures_delivered.append({"svg": "", "png": rel_png})

    style_rel = delivered_fields.get("style_config") or _copy_out(style_cfg_p, "style_config.json")
    asset_rel = delivered_fields.get("asset_mapping") or _copy_out(asset_map_p, "asset_mapping.json")
    audit_rel = delivered_fields.get("consistency_audit") or delivered_fields.get("audit") or _copy_out(audit_path, "consistency_audit.json")
    changes_rel = delivered_fields.get("changes") or _copy_out(changes_p, "changes.md")
    if contact_sheet.is_file():
        _copy_out(contact_sheet, "series_contact_sheet.png")

    result = {
        "case_id": case_id,
        "status": "completed",
        "track": audit.get("track", "svg"),
        **delivered_fields,
        "figures_delivered": figures_delivered,
        "style_config": style_rel,
        "asset_mapping": asset_rel,
        "consistency_audit": audit_rel,
        "changes": changes_rel,
        "artifacts": delivered_artifacts,
        "consistency_summary": {
            "figures_checked": audit.get("figures_checked", len(figures_delivered)),
            "cross_figure_font_unified": audit.get("cross_figure_font_unified", True),
            "all_pass": audit.get("all_pass"),
        },
        "finalized_at": utc_now(),
    }
    write_json(output_root / "result.json", result)
    print(json.dumps({"status": "completed", "case_id": case_id, "output_root": str(output_root), "figures": len(figures_delivered)}, ensure_ascii=False))
    return EXIT_OK


def cmd_fail(args: argparse.Namespace) -> int:
    case_path = Path(args.case).resolve() if args.case and Path(args.case).is_file() else None
    case = read_json(case_path) if case_path else {}
    case_id = case.get("case_id") or "unknown"
    output_root = Path(args.output or case.get("output_root") or "/app/output").resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    result = {
        "case_id": case_id,
        "status": "failed",
        "reason": args.reason,
        "finalized_at": utc_now(),
    }
    write_json(output_root / "result.json", result)
    print(json.dumps({"status": "failed", "case_id": case_id, "reason": args.reason}, ensure_ascii=False))
    return EXIT_FAIL


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="G01 series style & asset unifier")
    sub = p.add_subparsers(dest="cmd", required=True)

    inv = sub.add_parser("inventory")
    inv.add_argument("--input", required=True)
    inv.add_argument("--work", required=True)

    bs = sub.add_parser("build-spec")
    bs.add_argument("--work", required=True)

    us = sub.add_parser("unify-svg")
    us.add_argument("--work", required=True)
    us.add_argument("--out-dir", required=True)
    us.add_argument("--apply-config", default=None)
    us.add_argument("--apply-assets", default=None)
    us.add_argument("--extra-svg", action="append")

    au = sub.add_parser("audit")
    au.add_argument("--work", required=True)
    au.add_argument("--unified-dir", required=True)
    au.add_argument("--out", required=True)

    rp = sub.add_parser("raster-plan")
    rp.add_argument("--work", required=True)

    ra = sub.add_parser("raster-audit")
    ra.add_argument("--work", required=True)
    ra.add_argument("--unified-dir", required=True)
    ra.add_argument("--out", required=True)

    fn = sub.add_parser("finalize")
    fn.add_argument("--case", default=None)
    fn.add_argument("--work", required=True)
    fn.add_argument("--unified-dir", required=True)
    fn.add_argument("--audit", default=None)
    fn.add_argument("--output", default=None)
    fn.add_argument("--changes", default=None)
    fn.add_argument("--extra", action="append")

    fl = sub.add_parser("fail")
    fl.add_argument("--case", default=None)
    fl.add_argument("--work", required=True)
    fl.add_argument("--reason", required=True)
    fl.add_argument("--output", default=None)
    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        dispatch = {
            "inventory": cmd_inventory,
            "build-spec": cmd_build_spec,
            "unify-svg": cmd_unify_svg,
            "audit": cmd_audit,
            "raster-plan": cmd_raster_plan,
            "raster-audit": cmd_raster_audit,
            "finalize": cmd_finalize,
            "fail": cmd_fail,
        }
        return dispatch[args.cmd](args)
    except UnifierError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_BLOCKED
    except Exception as exc:
        print(f"UNEXPECTED ERROR: {exc}", file=sys.stderr)
        return EXIT_BLOCKED


if __name__ == "__main__":
    raise SystemExit(main())
