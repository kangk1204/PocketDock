"""Self-contained library reports built from already saved coordinates."""

import hashlib
import json
import re
from datetime import UTC, datetime
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import library_runs as runs
from catalog import ROOT
from library_catalog import CATEGORIES, PROFILES, structure_svg
from library_excel import STATES, compound_seconds, result_workbook, replay_summary
from runtime_paths import VERSION

STATIC = ROOT / "static"
VENDOR = STATIC / "vendor/molstar-5.13.1"


def report_data(run, rows):
    req = json.loads(run["request"])
    directory = runs.RUNS / run["id"]
    proteins = {}
    sites = {}
    items = []
    with runs.database() as db:
        poses = dict(
            db.execute(
                "SELECT cid,pose FROM outcomes WHERE job=? AND status='accepted'",
                (run["id"],),
            )
        )
    for row in rows:
        metrics = json.loads(row["metrics"] or "{}") or {}
        site = metrics.pop("representative", None)
        views = []
        item = {**row, "svg": structure_svg(row["input_smiles"]), "metrics": metrics, "views": views}
        item.pop("receptor_context", None)
        items.append(item)
        if row["status"] != "accepted":
            continue
        cid = row["cid"]
        candidates = site.get("candidates") if site else None
        if not candidates:
            candidates = [
                {
                    "id": site["pocket"] if site else req["pocket"],
                    "sid": site["structure"] if site else row["fixed"].get("sid"),
                    "method": (site or row["fixed"]).get("method"),
                    "label": (site or row["fixed"]).get("label"),
                    "energy": row["energy"],
                }
            ]
        alternatives = {}
        if len(candidates) > 1:
            try:
                alternatives = json.loads(
                    runs.views_path(directory, cid).read_text()
                )
            except (OSError, ValueError):
                pass  # Keep the representative accessible in incomplete archives.
        for candidate in candidates:
            pocket = candidate["id"]
            winner = not site or pocket == site["pocket"]
            view = {**candidate, "winner": winner}
            views.append(view)
            try:
                runs.validate_representative(req, {"representative": site, **metrics}, cid, row["energy"])
                source = site if winner else alternatives[str(pocket)]
                if source:
                    geometry = source
                else:
                    fixed = json.loads((directory / "site.json").read_text())
                    runs.check_fixed_site(req, fixed)
                    geometry = fixed["geometry"]
                sdf = runs.checked_pose(metrics if winner else {}, source,
                    poses[cid] if winner else source["pose"], cid, pocket, candidate["energy"])
                key = source["protein_sha256"] if source else "structure"
                if key not in proteins:
                    proteins[key] = runs.saved_protein(directory, source)
                if not winner:
                    view["legacy"] = runs.validate_alternative(
                        source, candidate, proteins[key], run["id"], cid, poses[cid])
                site_id = f"{key}-{pocket}"
                selection = geometry["selection"]
                if site_id in sites and sites[site_id]["selection"] != selection:
                    raise ValueError("저장된 포켓 잔기가 서로 다릅니다.")
                sites[site_id] = {"protein": key, "selection": selection}
                view["site"] = site_id
                view["sdf"] = sdf
                view["receptor_context"] = row.get("receptor_context") if winner else runs.pose_context(
                    proteins[key], source["selection"], source["pose"], {}, source, site)
            except (OSError, KeyError, ValueError, TypeError, AttributeError):
                view.pop("sdf", None)
                view.pop("site", None)
                view["error"] = "저장된 좌표 또는 원자 매핑을 확인할 수 없습니다."
    return {
        "rows": items,
        "proteins": proteins,
        "sites": sites,
        "states": STATES,
        "report_version": VERSION,
        "elapsed_seconds": run.get("elapsed_seconds"),
        "compound_seconds": compound_seconds(rows),
        "replay": replay_summary(run),
        "job": run["id"],
        "context": run.get("context"),
        "panel_hash": run.get("panel_hash"),
        "request": req,
        "category": CATEGORIES[req["category"]],
        "profile": PROFILES[req["profile"]],
        "status": run["status"],
        "exported": run["exported"],
    }


def html_report(run, rows):
    return standalone("report.html", report_data(run, rows), ["compound-facts.js", "library-pose.js", "report.js"])


def standalone(filename, payload, sources):
    data = json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).replace("<", r"\u003c")
    template = (STATIC / filename).read_text().replace(
        "</style>", (STATIC / "pose.css").read_text() + (STATIC / "receptor-context.css").read_text() + (STATIC / "result-split.css").read_text() + "\n</style>", 1
    )
    scripts = [
        VENDOR / "molstar.js", STATIC / "receptor-context.js", STATIC / "result-split.js",
        *(STATIC / name for name in sources),
    ]
    tags = []
    for path in scripts:
        source = re.sub(
            r"</script", r"<\\/script", path.read_text(), flags=re.IGNORECASE
        )
        tags.append(f"<script>{source}\n</script>")
    return (
        template
        + "\n<!-- "
        + (VENDOR / "LICENSE").read_text()
        + " -->\n"
        + '<script id="data" type="application/json">'
        + data
        + "</script>\n"
        + "\n".join(tags)
        + "\n</body></html>"
    ).encode()


def export_results(run, extension):
    run = dict(run, exported=datetime.now(UTC).isoformat(timespec="seconds"))
    request = json.loads(run["request"])
    if request.get("execution"):
        with runs.database() as db:
            run["elapsed_seconds"], _ = runs.parallel.stats(db, run["id"], run["status"] == "running")
    if request.get("pocket") and not request.get("engine"):
        try:
            metadata = json.loads((runs.RUNS / run["id"] / "site.json").read_text())
            request["engine"] = metadata.get("engine")
            run["request"] = json.dumps(request)
        except (OSError, ValueError):
            pass
    rows = runs.result_rows(run["id"], annotate=True)
    panel = sorted((row["cid"], row["input_smiles"]) for row in rows)
    run["panel_hash"] = hashlib.sha256(json.dumps(panel, separators=(",", ":")).encode()).hexdigest()
    target = request["accession"]
    base = f"pocketdock-{target}-{run['id']}"
    if extension == "xlsx":
        content = result_workbook(run, rows)
    elif extension == "html":
        content = html_report(run, rows)
    else:
        with BytesIO() as stream:
            with ZipFile(stream, "w", compression=ZIP_DEFLATED) as archive:
                hashes = []
                for suffix, render in ((".xlsx", result_workbook), (".html", html_report)):
                    content = render(run, rows)
                    archive.writestr(base + suffix, content)
                    hashes.append(f"{hashlib.sha256(content).hexdigest()}  {base}{suffix}\n")
                archive.writestr("SHA256SUMS.txt", "".join(hashes))
            content = stream.getvalue()
    return base + "." + extension, content
