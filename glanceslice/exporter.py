"""Self-contained zero-backend static demo bundle exporter (`glanceslice export-demo`).

Produces a pure HTML + JSON + PNG folder ready for GitHub Pages, Cloudflare
Pages, or Netlify so judges/users can click through `MAP -> INDEX -> SOURCE`,
switch sheets, inspect generations, and verify verbatim Plane C anchors with
ZERO install and ZERO server!
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from .anchor_store import AnchorStore
from .hooks import generate_install_configs
from .security import validate_safe_id

STUDIO_HTML_PATH = Path(__file__).resolve().parents[1] / "studio" / "index.html"


def export_static_demo(
    store_root: str | Path,
    output_dir: str | Path,
    *,
    snapshot_ids: list[str] | None = None,
    code_dir: str | Path | None = None,
) -> dict[str, Any]:
    store = AnchorStore(store_root)
    out = Path(output_dir).resolve()
    data_dir = out / "data"
    manifests_dir = data_dir / "manifests"
    blobs_dir = data_dir / "blobs"
    images_dir = out / "images"
    for d in (manifests_dir, blobs_dir, images_dir):
        d.mkdir(parents=True, exist_ok=True)

    all_snaps = store.list_snapshots()
    chosen_ids = snapshot_ids if snapshot_ids else [s["snapshot_id"] for s in all_snaps]

    exported_index: list[dict[str, Any]] = []
    exported_blobs: set[str] = set()
    exported_images = 0

    for sid in chosen_ids:
        safe_sid = validate_safe_id(sid, "snapshot_id")
        try:
            manifest = store.load_snapshot(safe_sid)
        except FileNotFoundError:
            continue

        snap_img_dir = images_dir / safe_sid
        snap_img_dir.mkdir(parents=True, exist_ok=True)
        # Copy master_map.png
        mm_src = Path(manifest["master_map"]["path"])
        if mm_src.exists():
            shutil.copy2(mm_src, snap_img_dir / "master_map.png")
            exported_images += 1
        # Copy packed sheets & rewrite manifest paths to clean relative URLs
        rel_sheets: list[dict[str, Any]] = []
        for s in manifest.get("sheets", []):
            sp = Path(s["path"])
            if sp.exists():
                dest = snap_img_dir / sp.name
                shutil.copy2(sp, dest)
                exported_images += 1
                s_copy = dict(s)
                s_copy["rel_url"] = f"images/{safe_sid}/{sp.name}"
                s_copy["name"] = sp.name
                rel_sheets.append(s_copy)

        # Copy referenced lossless blobs so static client expands verbatim lines offline!
        for a in manifest.get("anchors", []):
            sha = a.get("file_sha256")
            if sha and sha not in exported_blobs:
                bp = store.blobs_dir / f"{sha}.txt"
                if bp.exists():
                    shutil.copy2(bp, blobs_dir / f"{sha}.txt")
                    exported_blobs.add(sha)

        manifest_copy = dict(manifest)
        manifest_copy["master_map"] = dict(manifest["master_map"], rel_url=f"images/{safe_sid}/master_map.png")
        manifest_copy["sheets"] = rel_sheets
        (manifests_dir / f"{safe_sid}.json").write_text(
            json.dumps(manifest_copy, ensure_ascii=False),
            encoding="utf-8",
        )
        exported_index.append(
            {
                "snapshot_id": safe_sid,
                "generation": manifest.get("generation", 1),
                "parent_snapshot_id": manifest.get("parent_snapshot_id"),
                "objective": manifest.get("control_plane", {}).get("objective", ""),
                "provider_profile": manifest.get("provider_profile", "auto"),
                "created_at": manifest.get("created_at", ""),
            }
        )

    (data_dir / "snapshots.json").write_text(
        json.dumps({"mode": "static", "snapshots": exported_index}, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    install_cfgs = generate_install_configs(
        code_dir or Path(__file__).resolve().parents[1],
        store_root,
    )
    (data_dir / "install_configs.json").write_text(json.dumps(install_cfgs, indent=2), encoding="utf-8")

    # Copy Studio HTML patched to auto-detect static mode
    html = STUDIO_HTML_PATH.read_text(encoding="utf-8").replace(
        "window.GLANCESLICE_STATIC = false;",
        "window.GLANCESLICE_STATIC = true;",
    )
    (out / "index.html").write_text(html, encoding="utf-8")

    total_kb = round(sum(f.stat().st_size for f in out.rglob("*") if f.is_file()) / 1024.0, 1)
    return {
        "output_dir": str(out),
        "snapshots_exported": len(exported_index),
        "blobs_exported": len(exported_blobs),
        "images_exported": exported_images,
        "total_bundle_kb": total_kb,
    }
