"""Exercise the packaged PDB lookup offline, with and without a cached file."""

import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch


def check_parallel_vina(folder):
    """Offline process and file isolation check with synthetic inputs."""
    from concurrent.futures import ThreadPoolExecutor
    from docking import dock_site, prepare_ligand

    def single(index):
        path = folder / f"slot {index}"
        path.mkdir()
        (path / "receptor.pdbqt").write_text(
            "ATOM      1  CA  ALA A   1       0.000   0.000   0.000  1.00  0.00     0.000 C\n"
        )
        diameter = prepare_ligand({"format":"smiles", "ligand":"CCO"},path)
        manifest = dock_site(path, dict(accession="test",cpu=1,exhaustiveness=1),
                             dict(method="test"), dict(center=[0,0,0],selection=[]),
                             diameter, set(), "", fixed_size=[10,10,10])
        return manifest["energies"], (path / "poses.pdbqt").read_bytes()

    baseline = single(0)
    with ThreadPoolExecutor(max_workers=2) as pool:
        if list(pool.map(single, [1,2])) != [baseline, baseline]:
            raise RuntimeError("Concurrent Vina output mismatch")
    print("Concurrent Vina file isolation and serial comparison OK")


def check(root):
    # Run via python -I so a missing module cannot be supplied by the checkout.
    sys.path.insert(0, str(root))
    with TemporaryDirectory() as data:
        os.environ["POCKETDOCK_DATA"] = data
        import app
        import catalog
        import receptor_context
        import evaluation_worker
        from execution_settings import Preferences
        import screening
        import library_toxicity
        import launcher
        import library_api

        if (root / "tools" / launcher.LIBRARY_ZIP_NAME).is_file():
            launcher.import_team_library()
            if library_api.current_version() != library_api.LIBRARY_VERSION:
                raise RuntimeError("Bundled library was not activated")
            snapshot = library_api.require_skus(library_api.LIBRARY_VERSION)
            if snapshot.get("filter_version") != 4 or len(snapshot["rows"]) != 6814:
                raise RuntimeError("Unexpected team library")
        from docking import parse_smiles

        if not library_toxicity.FILES or parse_smiles("CCO").GetNumHeavyAtoms() != 3:
            raise RuntimeError("Missing library or ligand support")
        try:
            parse_smiles("C*O")
        except ValueError:
            pass
        else:
            raise RuntimeError("Ambiguous ligand was accepted")
        import structures

        if Preferences().threads(8) != 4:
            raise RuntimeError("Unexpected CPU default")
        import panel_parallel
        with patch.object(panel_parallel, "memory_slots", return_value=2):
            layout = panel_parallel.plan(dict(pocket=1,strategy="full",exhaustiveness=4),4,"auto",50)
        if (layout["workers"], layout["threads"]) != (2,2):
            raise RuntimeError("Unexpected CPU allocation")
        if "--with-vina" in sys.argv:
            check_parallel_vina(Path(data))
        for asset in ("result-split.js", "result-split.css", "preflight.js", "preflight.css", "receptor-context.js", "receptor-context.css", "settings.js", "evaluation-queue.js", "workbench-report.html", "workbench-report.js"):
            if not (root / "static" / asset).is_file():
                raise RuntimeError(f"Missing {asset}")
        for module in (app, receptor_context, evaluation_worker, catalog, screening, structures):
            if Path(module.__file__).resolve().parent != root:
                raise RuntimeError(f"Unexpected module path: {module.__file__}")
        evaluation_worker.check_worker(Path(data))
        print("Packaged worker startup OK")
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE proteins(acc, genes, name);
            CREATE TABLE structures(acc, kind, sid);
            INSERT INTO proteins VALUES ('P10451','SPP1 OPN','Osteopontin'),
                ('Q9BX95','SGPP1 SPP1','Sphingosine-1-phosphate phosphatase 1');
            INSERT INTO structures VALUES ('Q9BX95','AF','sample');
        """)
        with patch.object(app, "connect", return_value=db):
            hits = app.search("spp1")
        if ([(h["acc"], h["match"]) for h in hits] != [("P10451", "symbol"), ("Q9BX95", "alias")]
                or hits[0]["available"] or any(h["auto_select"] for h in hits)):
            raise RuntimeError("Ambiguous target selected automatically")
        print("Packaged target identity OK")
        with sqlite3.connect(catalog.DB) as disk:
            disk.executescript("""
                CREATE TABLE proteins(acc, genes, name);
                CREATE TABLE structures(acc, kind, sid);
                CREATE TABLE pockets(id, kind, sid, method, label, score, confidence, residues);
                INSERT INTO proteins VALUES ('Q02413','DSG1','Desmoglein-1');
                INSERT INTO structures VALUES ('Q02413','AF2','Q02413');
                INSERT INTO pockets VALUES (1,'AF2','Q02413','prank','1',0.6,75,'a b c d e');
            """)
        disk.close()
        counts = app.coverage("Q02413")
        if counts["passed"] != 0 or counts["excluded"] != 1:
            raise RuntimeError("Unexpected preflight result")
        print("Packaged pocket preflight OK")
        path = Path(data).resolve() / "cache" / "4nr8.cif"
        url = "https://files.rcsb.org/download/4NR8.cif"
        content = b"data_4NR8\n_entry.id 4NR8\n"
        with patch("requests.get") as get:
            response = get.return_value.__enter__.return_value
            response.iter_content.return_value = [content]
            for lookup in (structures.coordinates, screening.coordinates):
                if lookup("PDB", "4nr8") != (path, url) or path.read_bytes() != content:
                    raise RuntimeError("PDB lookup returned unexpected structure data")
            get.assert_called_once()
            if get.call_args.args[0] != url:
                raise RuntimeError("Unexpected PDB request URL")
        print("Packaged PDB lookup and cache OK")


if __name__ == "__main__":
    check(Path(sys.argv[1]).resolve())
