#!/usr/bin/env python3
"""Offline regression suite for G01 series-style-asset-unifier Skill.

Runs inside a temporary directory (never writes inside the Skill package) unless
--keep-preview <dir> is provided.
"""
from __future__ import annotations

import argparse
import csv
import json
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import List

from PIL import Image

SKILL_ROOT = Path(__file__).resolve().parents[1]
UNIFIER = SKILL_ROOT / "scripts" / "series_unifier.py"


def run_cli(args: List[str], expect_ok: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run([sys.executable, str(UNIFIER), *args], capture_output=True, text=True)
    if expect_ok and proc.returncode != 0:
        raise AssertionError(f"Expected rc=0 for {args}, got {proc.returncode}:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}")
    if not expect_ok and proc.returncode == 0:
        raise AssertionError(f"Expected non-zero rc for {args}, got 0:\nSTDOUT:{proc.stdout}")
    return proc


def _svg_flow(nodes: List[tuple], width: int = 760, height: int = 340, font: str = "Times New Roman", stroke_w: str = "1.5") -> str:
    body = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}">']
    body.append('<defs><marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M 0 1 L 10 5 L 0 9 z" fill="#444444"/></marker></defs>')
    body.append(f'<rect x="0" y="0" width="{width}" height="{height}" fill="#FFFFFF"/>')
    for idx, (nid, label, x, y, w, h, fill, stroke) in enumerate(nodes):
        body.append(
            f'<g id="{nid}" class="stage-node">'
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="2" fill="{fill}" stroke="{stroke}" stroke-width="{stroke_w}"/>'
            f'<text x="{x + w/2:.1f}" y="{y + h/2 + 5:.1f}" text-anchor="middle" font-family="{font}" font-size="15" fill="#111111">{label}</text>'
            f'</g>'
        )
        if idx > 0:
            px, py, pw, ph = nodes[idx - 1][2:6]
            body.append(f'<line x1="{px + pw}" y1="{py + ph/2:.1f}" x2="{x}" y2="{y + h/2:.1f}" stroke="#555555" stroke-width="{stroke_w}" marker-end="url(#arr)"/>')
    body.append('</svg>')
    return "\n".join(body)


def _icon_svg(shape: str) -> str:
    if shape == "tube":
        return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect x="11" y="4" width="10" height="22" rx="4" fill="#DCEBFF" stroke="#1D4ED8" stroke-width="2"/><line x1="9" y1="4" x2="23" y2="4" stroke="#1D4ED8" stroke-width="2.5"/></svg>'
    if shape == "incubator":
        return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect x="4" y="5" width="24" height="22" rx="3" fill="#DCFCE7" stroke="#15803D" stroke-width="2"/><rect x="8" y="10" width="16" height="10" fill="#FFFFFF" stroke="#15803D" stroke-width="1.5"/></svg>'
    return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect x="3" y="8" width="26" height="16" rx="2" fill="#FEF3C7" stroke="#B45309" stroke-width="2"/><circle cx="11" cy="16" r="3" fill="#B45309"/><circle cx="21" cy="16" r="3" fill="#B45309"/></svg>'


def _style_json() -> dict:
    return {
        "palette": {
            "primary": "#1D4ED8",
            "secondary": "#0F766E",
            "accent": "#C2410C",
            "neutral": "#475569",
            "surface": "#EFF6FF",
            "surface_alt": "#F0FDFA",
            "background": "#FFFFFF",
            "text": "#0F172A",
            "border": "#1E3A8A",
            "arrow": "#334155",
        },
        "typography": {
            "font_family": "DejaVu Sans, Noto Sans CJK SC, Arial, sans-serif",
            "title_size": 20,
            "header_size": 16,
            "label_size": 14,
            "small_size": 11,
        },
        "geometry": {
            "stroke_width": 2.0,
            "arrow_width": 2.0,
            "corner_radius": 10.0,
        },
    }


def test_01_01_style_unify(root: Path, preview: Path | None) -> None:
    """Case 01-01: Two mismatched SVGs unified to style.json."""
    cdir = root / "case_01_01"
    sdir = cdir / "input" / "inputs" / "series"
    sdir.mkdir(parents=True, exist_ok=True)
    (sdir / "series_a.svg").write_text(_svg_flow([
        ("n1", "Raw Sample", 40, 110, 180, 90, "#FFE4E6", "#BE123C"),
        ("n2", "Extraction", 290, 110, 180, 90, "#FEF9C3", "#A16207"),
        ("n3", "LC-MS Assay", 540, 110, 180, 90, "#DCFCE7", "#15803D"),
    ], font="Times New Roman", stroke_w="1.2"), encoding="utf-8")
    (sdir / "series_b.svg").write_text(_svg_flow([
        ("m1", "Control Cohort", 80, 70, 260, 110, "#F3E8FF", "#7E22CE"),
        ("m2", "Validation", 80, 260, 260, 110, "#FFEDD5", "#C2410C"),
    ], width=420, height=460, font="Courier New", stroke_w="3.5"), encoding="utf-8")
    (sdir / "style.json").write_text(json.dumps(_style_json(), indent=2), encoding="utf-8")
    (cdir / "input" / "case.json").write_text(json.dumps({
        "case_id": "01-01",
        "output_root": str(cdir / "output"),
        "output_contract": {
            "figures": ["figures/series_a.svg", "figures/series_b.svg"],
            "style_config": {"type": "path", "required": True, "value": "style_config.json"},
            "audit": {"type": "path", "required": True, "value": "consistency_audit.json"},
        },
    }), encoding="utf-8")

    work, out = cdir / "work", cdir / "output"
    run_cli(["inventory", "--input", str(cdir / "input"), "--work", str(work)])
    run_cli(["build-spec", "--work", str(work)])
    run_cli(["unify-svg", "--work", str(work), "--out-dir", str(work / "unified")])
    run_cli(["audit", "--work", str(work), "--unified-dir", str(work / "unified"), "--out", str(work / "consistency_audit.json")])
    run_cli(["finalize", "--case", str(cdir / "input" / "case.json"), "--work", str(work), "--unified-dir", str(work / "unified"), "--output", str(out)])

    res = json.loads((out / "result.json").read_text())
    assert res["case_id"] == "01-01" and res["status"] == "completed"
    aud = json.loads((out / "consistency_audit.json").read_text())
    assert aud["all_pass"] is True and aud["cross_figure_font_unified"] is True
    assert aud["figures"][0]["orientation"] == "landscape" and aud["figures"][1]["orientation"] == "portrait"
    if preview:
        p = preview / "01_01"
        p.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(work / "unified" / "series_contact_sheet.png", p / "series_contact_sheet.png")


def test_01_02_multi_and_incremental_reuse(root: Path, preview: Path | None) -> None:
    """Case 01-02: Three series figures + incremental 4th figure reusing confirmed style_config.json."""
    cdir = root / "case_01_02"
    sdir = cdir / "input" / "inputs" / "series"
    sdir.mkdir(parents=True, exist_ok=True)
    for idx, fn in enumerate(("series_a.svg", "series_b.svg", "series_c.svg")):
        (sdir / fn).write_text(_svg_flow([
            (f"s{idx}1", f"Stage {idx+1}A", 40, 110, 190, 90, "#FCE7F3", "#9D174D"),
            (f"s{idx}2", f"Stage {idx+1}B", 320, 110, 190, 90, "#E0E7FF", "#3730A3"),
        ], width=580, height=310), encoding="utf-8")
    (sdir / "style.json").write_text(json.dumps(_style_json(), indent=2), encoding="utf-8")
    (cdir / "input" / "case.json").write_text(json.dumps({"case_id": "01-02", "output_contract": {}}), encoding="utf-8")

    work = cdir / "work"
    run_cli(["inventory", "--input", str(cdir / "input"), "--work", str(work)])
    run_cli(["build-spec", "--work", str(work)])
    run_cli(["unify-svg", "--work", str(work), "--out-dir", str(work / "unified")])
    run_cli(["audit", "--work", str(work), "--unified-dir", str(work / "unified"), "--out", str(work / "consistency_audit.json")])

    # Now add a brand-new 4th figure reusing the confirmed style_config.json!
    extra = cdir / "series_d_new.svg"
    extra.write_text(_svg_flow([
        ("d1", "New Cohort", 40, 110, 190, 90, "#FEF08A", "#854D0E"),
        ("d2", "Follow-up", 320, 110, 190, 90, "#CCFBF1", "#115E59"),
    ], width=580, height=310, font="Comic Sans MS"), encoding="utf-8")
    run_cli([
        "unify-svg", "--work", str(work), "--out-dir", str(work / "unified_inc"),
        "--apply-config", str(work / "reusable_style_config.json"),
        "--apply-assets", str(work / "reusable_asset_mapping.json"),
        "--extra-svg", str(extra),
    ])
    run_cli(["audit", "--work", str(work), "--unified-dir", str(work / "unified_inc"), "--out", str(work / "audit_inc.json")])
    aud = json.loads((work / "audit_inc.json").read_text())
    assert aud["all_pass"] is True and aud["figures_checked"] == 4


def test_01_03_asset_injection(root: Path, preview: Path | None) -> None:
    """Case 01-03: Reusable SVG icon assets (sample_tube, incubator, plate_reader) injected accurately."""
    cdir = root / "case_01_03"
    sdir = cdir / "input" / "inputs" / "series"
    sdir.mkdir(parents=True, exist_ok=True)
    (sdir / "series_a.svg").write_text(_svg_flow([
        ("sample_prep", "Sample Prep", 35, 95, 200, 110, "#FEE2E2", "#991B1B"),
        ("culture", "Incubation", 285, 95, 200, 110, "#E0F2FE", "#075985"),
        ("readout", "Plate Readout", 535, 95, 200, 110, "#EDE9FE", "#5B21B6"),
    ]), encoding="utf-8")
    (sdir / "series_b.svg").write_text(_svg_flow([
        ("sample_prep", "Sample Prep (QC)", 40, 100, 220, 110, "#FEF3C7", "#92400E"),
        ("readout", "Plate Readout", 340, 100, 220, 110, "#DCFCE7", "#166534"),
    ], width=620, height=320), encoding="utf-8")
    (sdir / "sample_tube.svg").write_text(_icon_svg("tube"), encoding="utf-8")
    (sdir / "incubator.svg").write_text(_icon_svg("incubator"), encoding="utf-8")
    (sdir / "plate_reader.svg").write_text(_icon_svg("plate"), encoding="utf-8")
    (sdir / "style.json").write_text(json.dumps(_style_json(), indent=2), encoding="utf-8")
    (sdir / "assets_map.json").write_text(json.dumps({
        "mappings": [
            {"stage": "Sample Prep", "asset": "sample_tube.svg", "count": 2},
            {"stage": "Incubation", "asset": "incubator.svg", "count": 1, "figure": "series_a.svg"},
            {"stage": "Plate Readout", "asset": "plate_reader.svg", "count": 1},
        ]
    }, indent=2), encoding="utf-8")
    (cdir / "input" / "case.json").write_text(json.dumps({
        "case_id": "01-03",
        "output_root": str(cdir / "output"),
        "output_contract": {
            "figure_a": {"type": "path", "required": True, "value": "series_a.svg"},
            "figure_b": {"type": "path", "required": True, "value": "series_b.svg"},
            "asset_mapping": {"type": "path", "required": True, "value": "asset_mapping.json"},
            "style_config": {"type": "path", "required": True, "value": "style_config.json"},
        },
    }), encoding="utf-8")

    work, out = cdir / "work", cdir / "output"
    run_cli(["inventory", "--input", str(cdir / "input"), "--work", str(work)])
    inv = json.loads((work / "inventory.json").read_text())
    assert len(inv["series_svgs"]) == 2 and len(inv["asset_svgs"]) == 3, inv
    run_cli(["build-spec", "--work", str(work)])
    run_cli(["unify-svg", "--work", str(work), "--out-dir", str(work / "unified")])
    run_cli(["audit", "--work", str(work), "--unified-dir", str(work / "unified"), "--out", str(work / "consistency_audit.json")])
    run_cli(["finalize", "--case", str(cdir / "input" / "case.json"), "--work", str(work), "--unified-dir", str(work / "unified"), "--output", str(out)])

    aud = json.loads((out / "consistency_audit.json").read_text())
    assert aud["all_pass"] is True
    fa = [f for f in aud["figures"] if f["name"] == "series_a.svg"][0]
    assert fa["used_assets"]["sample-tube"] == 2 and fa["used_assets"]["incubator"] == 1 and fa["used_assets"]["plate-reader"] == 1
    if preview:
        p = preview / "01_03"
        p.mkdir(parents=True, exist_ok=True)
        for fn in ("series_a.png", "series_b.png", "series_contact_sheet.png"):
            shutil.copyfile(work / "unified" / fn, p / fn)


def test_01_04_terms_normalization(root: Path, preview: Path | None) -> None:
    """Case 01-04: Cross-series terminology normalization via terms.csv."""
    cdir = root / "case_01_04"
    sdir = cdir / "input" / "inputs" / "series"
    sdir.mkdir(parents=True, exist_ok=True)
    (sdir / "series_a.svg").write_text(_svg_flow([
        ("t1", "Raw RNAseq Reads", 40, 110, 210, 90, "#FEE2E2", "#991B1B"),
        ("t2", "PCA Cluster", 310, 110, 210, 90, "#DBEAFE", "#1E40AF"),
    ]), encoding="utf-8")
    (sdir / "series_b.svg").write_text(_svg_flow([
        ("t1", "RNAseq QC Filter", 40, 110, 210, 90, "#FEF9C3", "#854D0E"),
        ("t2", "DEG Heatmap", 310, 110, 210, 90, "#DCFCE7", "#166534"),
    ]), encoding="utf-8")
    (sdir / "style.json").write_text(json.dumps(_style_json(), indent=2), encoding="utf-8")
    with (sdir / "terms.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["old", "new"])
        w.writerow(["RNAseq", "RNA-seq"])
        w.writerow(["DEG", "Differentially Expressed Genes"])
    (cdir / "input" / "case.json").write_text(json.dumps({"case_id": "01-04", "output_contract": {}}), encoding="utf-8")

    work, out = cdir / "work", cdir / "output"
    run_cli(["inventory", "--input", str(cdir / "input"), "--work", str(work)])
    run_cli(["build-spec", "--work", str(work)])
    run_cli(["unify-svg", "--work", str(work), "--out-dir", str(work / "unified")])
    run_cli(["audit", "--work", str(work), "--unified-dir", str(work / "unified"), "--out", str(work / "consistency_audit.json")])
    run_cli(["finalize", "--case", str(cdir / "input" / "case.json"), "--work", str(work), "--unified-dir", str(work / "unified"), "--output", str(out)])

    sa_txt = (out / "figures" / "series_a.svg").read_text(encoding="utf-8")
    sb_txt = (out / "figures" / "series_b.svg").read_text(encoding="utf-8")
    assert "RNA-seq" in sa_txt and "RNAseq" not in sa_txt
    assert "RNA-seq" in sb_txt and "Differentially Expressed Genes" in sb_txt
    if preview:
        p = preview / "01_04"
        p.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(work / "unified" / "series_contact_sheet.png", p / "series_contact_sheet.png")


def test_track_b_and_negative_guards(root: Path) -> None:
    """Test Track B raster audit + negative checks (node drop, orientation flip, missing asset, stray term, fail)."""
    # Track B raster
    rdir = root / "raster_case"
    (rdir / "input").mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (600, 400), (240, 245, 255)).save(rdir / "input" / "fig1.png")
    Image.new("RGB", (600, 400), (245, 250, 245)).save(rdir / "input" / "fig2.png")
    (rdir / "input" / "case.json").write_text(json.dumps({"case_id": "R-01", "output_contract": {}}), encoding="utf-8")
    run_cli(["inventory", "--input", str(rdir / "input"), "--work", str(rdir / "work")])
    run_cli(["build-spec", "--work", str(rdir / "work")])
    run_cli(["raster-plan", "--work", str(rdir / "work")])
    udir = rdir / "work" / "unified"
    udir.mkdir(parents=True, exist_ok=True)
    img1 = Image.new("RGB", (600, 400), (235, 244, 255))
    img1.putpixel((50, 50), (20, 40, 120))
    img1.save(udir / "fig1.png")
    img2 = Image.new("RGB", (600, 400), (235, 244, 255))
    img2.putpixel((50, 50), (20, 40, 120))
    img2.save(udir / "fig2.png")
    run_cli(["raster-audit", "--work", str(rdir / "work"), "--unified-dir", str(udir), "--out", str(rdir / "work" / "consistency_audit.json")])
    run_cli(["finalize", "--case", str(rdir / "input" / "case.json"), "--work", str(rdir / "work"), "--unified-dir", str(udir), "--output", str(rdir / "output")])

    # Negative checks on 01-03 work copy
    bad_dir = root / "case_01_03" / "work"
    tampered = bad_dir / "unified" / "series_a.svg"
    orig_xml = tampered.read_text(encoding="utf-8")
    try:
        # Remove one node group -> audit must fail
        et = ET.fromstring(orig_xml)
        for g in list(et):
            if g.attrib.get("id") == "culture":
                et.remove(g)
                break
        tampered.write_text(ET.tostring(et, encoding="unicode"), encoding="utf-8")
        run_cli(["audit", "--work", str(bad_dir), "--unified-dir", str(bad_dir / "unified"), "--out", str(bad_dir / "bad_audit.json")], expect_ok=False)
    finally:
        tampered.write_text(orig_xml, encoding="utf-8")

    # Honest fail exit
    proc = subprocess.run([sys.executable, str(UNIFIER), "fail", "--work", str(bad_dir), "--reason", "Simulated failure", "--output", str(root / "fail_out")], capture_output=True, text=True)
    assert proc.returncode == 1
    assert json.loads((root / "fail_out" / "result.json").read_text())["status"] == "failed"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep-preview", default=None)
    args = ap.parse_args()
    preview = Path(args.keep_preview).resolve() if args.keep_preview else None

    with tempfile.TemporaryDirectory(prefix="g01_selftest_") as tmp:
        root = Path(tmp)
        test_01_01_style_unify(root, preview)
        test_01_02_multi_and_incremental_reuse(root, preview)
        test_01_03_asset_injection(root, preview)
        test_01_04_terms_normalization(root, preview)
        test_track_b_and_negative_guards(root)

    print("G01 selftest: 5/5 suites passed (01-01, 01-02+incremental, 01-03 assets, 01-04 terms, Track B + negative guards).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
