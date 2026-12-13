"""Read-only review of the selected pocket, independent of docking and ranking."""

import math
from collections import defaultdict
from statistics import mean

import gemmi

from quality import HEAVY_COUNTS, active_atoms, metadata
from structures import TOKEN, model, site_geometry
from receptor_context import describe


def summarize(resmap, targets, tokens, accession, predicted):
    incomplete, low, occupancy, values = [], [], [], []
    chains = defaultdict(dict)
    selected = set(tokens)
    for key, res in resmap.items():
        if accession not in targets[key] or not res.label_seq:
            continue
        chain = TOKEN.fullmatch(key)
        if chain:
            chains[chain[1]][res.label_seq] = (key, res)
    gaps = []
    for members in chains.values():
        previous = None
        for index, (key, res) in sorted(members.items()):
            ca = next((a for a in active_atoms(res) if a.name == "CA"), None)
            if previous:
                last_index, last_key, last_ca = previous
                if key in selected or last_key in selected:
                    if index > last_index + 1:
                        gaps.append(f"{last_key} → {key} · 좌표 공백")
                    elif ca and last_ca and ca.pos.dist(last_ca.pos) > 4.5:
                        gaps.append(f"{last_key} → {key} · Cα 간격 4.5 Å 초과")
            previous = index, key, ca

    for key in sorted(selected):
        res = resmap[key]
        atoms = active_atoms(res)
        names = {a.name for a in atoms}
        expected = HEAVY_COUNTS.get(
            gemmi.find_tabulated_residue(res.name).one_letter_code
        )
        if (
            not expected
            or not {"N", "CA", "C", "O"} <= names
            or len(names - {"OXT"}) < expected
        ):
            incomplete.append(key)
        if not predicted:
            occ = [a.occ for a in atoms if math.isfinite(a.occ)]
            occupancy.extend(occ)
            if occ and min(occ) < 0.5:
                low.append(key)
        values.extend(
            a.b_iso for a in atoms if a.name == "CA" and math.isfinite(a.b_iso)
        )
    return {
        "count": len(selected),
        "target_count": sum(accession in targets[t] for t in selected),
        "incomplete": incomplete,
        "low": low,
        "gaps": gaps,
        "min_occupancy": round(min(occupancy), 3) if occupancy else None,
        "ca_mean": round(mean(values), 2) if values else None,
        "ca_count": len(values),
    }


def review(row, accession):
    kind, sid = row["kind"], row["sid"]
    resmap, targets, *_ = model(kind, sid)
    predicted = kind == "AF2"
    stats, _ = metadata(kind, sid) if not predicted else ({}, set())
    geometry, pdb = site_geometry(row, accession)
    return dict(
        selection=geometry["selection"],
        receptor_context=describe(pdb, geometry["selection"], row),
        sid=sid,
        kind=kind,
        pocket=row["id"],
        accession=accession,
        **stats,
        **summarize(resmap, targets, row["residues"].split(), accession, predicted),
    )
