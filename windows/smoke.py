"""Exercise the packaged PDB lookup offline, with and without a cached file."""

import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch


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
