"""Generate list-builder manifest (index.json) and GitLab Pages static bundle."""

from __future__ import annotations

import hashlib
import html
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .config import CATALOGUE_SPECS, GAME_SYSTEM_FILENAME, STATE_FILENAME, WAHAPEDIA_BASE_URL

MANIFEST_FILENAME = "index.json"
EXTRA_CATALOGUE_FILENAMES: tuple[str, ...] = ("Unaligned Forces.json",)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _catalogue_metrics(cat: dict[str, Any]) -> tuple[int, int, int]:
    """Return (unit_count, detachment_count, enhancement_count) for a parsed catalogue."""
    units = sum(
        1
        for se in cat.get("sharedSelectionEntries", [])
        if se.get("type") in ("unit", "model")
    )
    detachments = 0
    enhancements = 0
    for seg in cat.get("sharedSelectionEntryGroups", []):
        if seg.get("name") == "Detachment":
            detachments += len(seg.get("selectionEntries", []))
        elif seg.get("name") == "Enhancements":
            for sub in seg.get("selectionEntryGroups", []):
                enhancements += len(sub.get("selectionEntries", []))
    return units, detachments, enhancements


def build_manifest(repo_dir: Path) -> dict[str, Any]:
    """Build index.json describing the gameSystem and all BSData catalogues."""
    state_path = repo_dir / STATE_FILENAME
    state: dict[str, Any] = {}
    if state_path.exists():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            state = {}

    gs_path = repo_dir / GAME_SYSTEM_FILENAME
    gs_data = json.loads(gs_path.read_text(encoding="utf-8"))["gameSystem"]
    gs_entry = {
        "filename": GAME_SYSTEM_FILENAME,
        "urlPath": quote(GAME_SYSTEM_FILENAME),
        "id": gs_data["id"],
        "name": gs_data["name"],
        "revision": int(gs_data.get("revision", 1)),
        "battleScribeVersion": gs_data.get("battleScribeVersion", 2.03),
        "sizeBytes": gs_path.stat().st_size,
        "sha256": _sha256_file(gs_path),
    }

    spec_by_fn = {s.filename: s for s in CATALOGUE_SPECS}
    ordered_filenames = [s.filename for s in CATALOGUE_SPECS] + [
        fn for fn in EXTRA_CATALOGUE_FILENAMES if (repo_dir / fn).exists()
    ]

    catalogues: list[dict[str, Any]] = []
    for fn in ordered_filenames:
        p = repo_dir / fn
        if not p.exists():
            continue
        raw = json.loads(p.read_text(encoding="utf-8"))
        cat = raw.get("catalogue", {})
        units, dets, enhs = _catalogue_metrics(cat)
        spec = spec_by_fn.get(fn)
        catalogues.append(
            {
                "filename": fn,
                "urlPath": quote(fn),
                "id": cat.get("id", ""),
                "name": cat.get("name", fn),
                "revision": int(cat.get("revision", 1)),
                "library": bool(cat.get("library", False)),
                "factionIds": list(spec.faction_ids) if spec else [],
                "smChapter": spec.sm_chapter if spec else None,
                "catalogueLinks": [
                    {
                        "name": cl.get("name", ""),
                        "targetId": cl.get("targetId", ""),
                        "importRootEntries": bool(cl.get("importRootEntries", False)),
                    }
                    for cl in cat.get("catalogueLinks", [])
                ],
                "unitCount": units,
                "detachmentCount": dets,
                "enhancementCount": enhs,
                "sizeBytes": p.stat().st_size,
                "sha256": _sha256_file(p),
            }
        )

    return {
        "schemaVersion": 1,
        "wahapediaLastUpdate": state.get("wahapedia_last_update", ""),
        "sourceUrl": WAHAPEDIA_BASE_URL,
        "gameSystem": gs_entry,
        "catalogues": catalogues,
    }


def write_manifest(repo_dir: Path, out_path: Path | None = None) -> dict[str, Any]:
    """Build and write index.json."""
    manifest = build_manifest(repo_dir)
    target = out_path or (repo_dir / MANIFEST_FILENAME)
    target.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return manifest


def build_pages_site(repo_dir: Path, public_dir: Path) -> dict[str, Any]:
    """Assemble a static GitLab Pages directory with index.json, catalogues, and index.html."""
    if public_dir.exists():
        shutil.rmtree(public_dir)
    public_dir.mkdir(parents=True, exist_ok=True)

    manifest = build_manifest(repo_dir)
    (public_dir / MANIFEST_FILENAME).write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    shutil.copy2(repo_dir / GAME_SYSTEM_FILENAME, public_dir / GAME_SYSTEM_FILENAME)
    for cat in manifest["catalogues"]:
        src = repo_dir / cat["filename"]
        if src.exists():
            shutil.copy2(src, public_dir / cat["filename"])

    built_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    playable = [c for c in manifest["catalogues"] if not c["library"]]
    libraries = [c for c in manifest["catalogues"] if c["library"]]

    def _rows(items: list[dict[str, Any]]) -> str:
        out = []
        for c in items:
            fn = html.escape(c["filename"])
            href = html.escape(c["urlPath"])
            name = html.escape(c["name"])
            cid = html.escape(c["id"])
            out.append(
                f"<tr>"
                f'<td><a href="{href}">{name}</a></td>'
                f"<td><code>{cid}</code></td>"
                f"<td>{c['unitCount']}</td>"
                f"<td>{c['detachmentCount']}</td>"
                f"<td>{c['enhancementCount']}</td>"
                f"<td>r{c['revision']}</td>"
                f"<td>{c['sizeBytes'] // 1024} KB</td>"
                f"</tr>"
            )
        return "\n".join(out)

    waha_ts = html.escape(manifest.get("wahapediaLastUpdate") or "unknown")
    gs = manifest["gameSystem"]
    page_html = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Warhammer 40,000 11e BSData JSON Feed</title>
  <style>
    body {{ font-family: system-ui, -apple-system, sans-serif; max-width: 1100px; margin: 2rem auto; padding: 0 1rem; color: #1b1f24; line-height: 1.5; }}
    h1, h2 {{ margin-top: 1.5rem; }}
    .meta {{ background: #f6f8fa; border: 1px solid #d0d7de; border-radius: 6px; padding: 1rem; }}
    table {{ width: 100%; border-collapse: collapse; margin-top: 0.75rem; font-size: 0.92rem; }}
    th, td {{ text-align: left; padding: 0.45rem 0.6rem; border-bottom: 1px solid #d8dee4; }}
    th {{ background: #f6f8fa; }}
    code {{ background: #f6f8fa; padding: 0.1rem 0.3rem; border-radius: 4px; font-size: 0.85rem; }}
    a {{ color: #0969da; text-decoration: none; }}
    a:hover {{ text-decoration: underline; }}
  </style>
</head>
<body>
  <h1>Warhammer 40,000 11th Edition — BSData JSON Data Feed</h1>
  <div class="meta">
    <p><strong>Powered by Wahapedia</strong> &middot; Wahapedia export timestamp: <code>{waha_ts}</code> &middot; Pages built: <code>{built_at}</code></p>
    <p>
      Manifest: <a href="index.json"><code>index.json</code></a> &middot;
      GameSystem: <a href="{html.escape(gs['urlPath'])}"><code>{html.escape(gs['filename'])}</code></a> (r{gs['revision']})
    </p>
  </div>

  <h2>Playable Faction Catalogues ({len(playable)})</h2>
  <table>
    <thead><tr><th>Catalogue</th><th>ID</th><th>Units</th><th>Detachments</th><th>Enhancements</th><th>Rev</th><th>Size</th></tr></thead>
    <tbody>
      {_rows(playable)}
    </tbody>
  </table>

  <h2>Shared Library Catalogues ({len(libraries)})</h2>
  <table>
    <thead><tr><th>Catalogue</th><th>ID</th><th>Units</th><th>Detachments</th><th>Enhancements</th><th>Rev</th><th>Size</th></tr></thead>
    <tbody>
      {_rows(libraries)}
    </tbody>
  </table>
</body>
</html>
"""
    (public_dir / "index.html").write_text(page_html, encoding="utf-8")
    return manifest
