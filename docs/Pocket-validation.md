# Exploratory pocket validation

Run `.venv/bin/python tools/audit_pocket_policies.py --inventory` from the checkout. It reads the local catalog. It never changes the release allowlist or the user's saved runs.

| Check | Standard | A · af2-score | B · af2-confidence |
|---|---:|---:|---:|
| Predicted pocket score | 0.50 | 0.40 | 0.50 |
| Mean pocket pLDDT, catalog and Cα coordinates | 80 | 80 | 70 |
| Minimum Cα pLDDT | 60 | 60 | 60 |

A and B are independent AlphaFold-only hypotheses. The experimental structure, contact, clash, missing atom, occupancy and removed-component checks stay unchanged. The standard thresholds are PocketDock operating choices. Local confidence does not establish ligand binding.

## What the inventory covers

In the local human catalog, 18,662 of 20,429 proteins have pocket entries. Of 2,910 with no standard candidate, 2,133 gain a catalog candidate under A and 612 under B. The overlap is 337, giving 2,408 distinct targets. No coordinate or pose validation is implied by these counts.

With PDB entries withheld, there are 301 possible A targets and 46 possible B targets with a BioLiP2 entry for the same accession. These are leads for reference curation. Verify chain, aligned residues, relevant co-crystallized ligand, reference quality and matched chemistry independently. Keep the experimental site out of the search. Drop no attempted target based on its outcome.

## Paired audit

Freeze the manifest before calculating results. Group homologs before splitting the development and holdout sets. Preselect one independent target per sequence group and arm. Use Python 3.11. The input JSON contains `version` set to `pocket-v1` and `cases`. Each case has an `accession`, `homology_group`, `split` (development or holdout), and `arm`. Holdout cases also have the following fields.

- `reference_pdb`, `reference_ligand`, and `mapping_digest` identify a reviewed experimental structure and a frozen residue mapping.
- `reference_sites` lists the AF2 pocket IDs independently matched to the co-crystal site. An empty list gives zero recovery. Define and freeze the matching rule during development.
- `af2_standard_passed` must be zero. `pool` contains distinct eligible AF2 pocket IDs. Freeze the search `budget` (one to three attempted sites) and `random_seed` for a uniform sample without replacement from the sorted pool.

The results JSON contains the manifest file's `manifest_sha256` and `pairs`, indexed by `arm/accession`. Each pair has `policy` and `random` records with `attempted` and `valid` pocket ID arrays, `seconds`, `clashes`, and `representative_rmsd_A` against the aligned experimental ligand (null if no pose passed). Use the same ligand, engine, seed, run parameters and coordinate checks for each paired comparison. Count a recovered site once if a valid pose belongs to a mapped reference site. Failed attempts consume budget.

Run `.venv/bin/python tools/audit_pocket_policies.py --manifest frozen.json --results paired.json`. The tool checks completeness, budget, split separation, and random selection. It treats externally reviewed reference mappings and group labels as inputs. Audit these against the original structures and sequences before release. No uploaded file can change the checks used in the app.

Each arm requires at least 30 independent holdout groups and a positive lower bound on paired recovery improvement. The simultaneous 95% interval uses exact marginal binomial bounds on gains and losses with Bonferroni adjustment for both arms. Inspect pose validity, clashes, representative RMSD and runtime before adding a passing arm to the release allowlist.

No reviewed paired holdout results are included. Both arms are disabled. Once a policy qualifies, Workbench can offer it explicitly for automatic comparison when the standard catalog pass count is zero. Panels always use standard checks. Manual selection skips automatic quality screening.
