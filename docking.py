"""Run one isolated small-molecule docking job and preserve reproducible inputs."""

import hashlib
import json
import re
import subprocess
import sys
import time
from contextlib import closing
from os import fstat
from zipfile import ZIP_DEFLATED, ZipFile

import gemmi
import numpy as np
from meeko import MoleculePreparation, PDBQTWriterLegacy
from rdkit import Chem
from rdkit.Chem import AllChem

from catalog import DATA, connect
import pocket_policy
from interactions import contact_report
from pose_rmsd import pose_dispersion
from runtime_paths import VINA
from structures import site_geometry

JOBS = DATA / "jobs"


def vina_percent(log, *, since=None):
    """Read Vina's progress ruler if this log belongs to the active calculation."""
    try:
        with log.open("rb") as stream:
            if since is not None and fstat(stream.fileno()).st_mtime < since:
                return None
            match = re.search(rb"^([|][-|]+)\r?\n([*]+)", stream.read(8192), re.MULTILINE)
    except FileNotFoundError:
        return None
    if match:
        return min(100, 100 * len(match[2]) // len(match[1]))
    return None


def read_state(path):
    """Validate fields shared by the journal, history and progress updates."""
    data = json.loads(path.read_text())
    if not isinstance(data, dict) or not isinstance(data.get("status"), str):
        raise ValueError("워크벤치 상태를 읽을 수 없습니다.")
    created = data.get("submitted_at")
    events = data.get("recent_steps", [])
    # Unix seconds in the range supported by the date display (1970–9999).
    if created is not None and (type(created) not in (int, float) or not 0 <= created < 253402300800):
        raise ValueError("작업 접수 시각을 읽을 수 없습니다.")
    if not isinstance(events, list) or any(
        not isinstance(event, dict) or not isinstance(event.get("step"), str) for event in events
    ):
        raise ValueError("작업 진행 단계를 읽을 수 없습니다.")
    if data.get("winner") is not None and not isinstance(data["winner"], dict):
        raise ValueError("저장된 포켓 정보를 읽을 수 없습니다.")
    return data


def read_input(folder, result=None):
    raw = (folder / "request.json").read_bytes()
    req = json.loads(raw)
    if not isinstance(req, dict) or not isinstance(req.get("accession"), str):
        raise ValueError("워크벤치 표적 정보를 읽을 수 없습니다.")
    if result is not None:
        if not isinstance(result, dict) or result.get("job", folder.name) != folder.name:
            raise ValueError("다른 실행의 결과입니다.")
        if pocket_policy.fields(result) != pocket_policy.fields(req):
            raise ValueError("저장된 포켓 기준과 입력이 일치하지 않습니다.")
        if result.get("accession") != req["accession"]:
            raise ValueError("저장된 표적과 실행 입력이 일치하지 않습니다.")
        if "input_sha256" in result and result["input_sha256"] != hashlib.sha256(raw).hexdigest():
            raise ValueError("저장된 리간드와 실행 입력이 일치하지 않습니다.")
    return req


def pose_energies(poses):
    energies = [
        float(x) for x in re.findall(r"^REMARK VINA RESULT:[ \t]+(\S+)", poses, re.M)
    ]
    if not energies or not all(np.isfinite(energies)):
        raise ValueError("Vina 결과에서 유효한 포즈 점수를 찾을 수 없습니다.")
    return energies


def verified_result(folder, progress):
    """Read one completed result, checking the available bindings before display."""
    info = json.loads((folder / "result.json").read_text())
    req = read_input(folder, info)
    site = info["pocket"]
    winner = progress.get("winner") or {}
    if (site["id"] != (req.get("pocket") or winner.get("id"))
            or any(winner[k] != site[k] for k in ("id", "sid", "kind") if k in winner)):
        raise ValueError("저장한 구조와 실행 조건이 일치하지 않습니다.")
    if (info.get("comparison") or {}).get("top") != progress.get("top"):
        raise ValueError("저장된 후보 목록과 비교 결과가 일치하지 않습니다.")
    raw = (folder / "poses.pdbqt").read_bytes()
    if "pose_sha256" in info and info["pose_sha256"] != hashlib.sha256(raw).hexdigest():
        raise ValueError("저장한 포즈의 해시가 일치하지 않습니다.")
    pose = raw.decode().replace("\r\n", "\n")
    energies = pose_energies(pose)
    if (energies != info["energies"] or energies != progress["energies"]
            or winner.get("energy", energies[0]) != energies[0]):
        raise ValueError("저장된 포즈와 점수가 일치하지 않습니다.")
    protein = (folder / "structure.pdb").read_bytes()
    if info.get("structure_sha256") != hashlib.sha256(protein).hexdigest():
        raise ValueError("저장한 단백질 구조가 일치하지 않습니다.")
    return req, info, protein.decode(), pose


def state(folder, status, step, **more):
    path = folder / "state.json"
    now = time.time()
    previous = read_state(path) if path.exists() else {}
    created = previous.get("submitted_at") or (
        path.stat().st_mtime if previous else now
    )
    events = previous.get("recent_steps", [])
    if not events or events[-1]["step"] != step:
        events = (events + [{"at": now, "step": step}])[-8:]
    payload = dict(
        status=status,
        step=step,
        submitted_at=created,
        updated_at=now,
        recent_steps=events,
        **more,
    )
    tmp = folder / "state.tmp"
    tmp.write_text(json.dumps(payload, ensure_ascii=False))
    tmp.replace(path)


def _checked_ligand(mol):
    if mol.HasQuery() or any(a.GetAtomicNum() == 0 for a in mol.GetAtoms()):
        raise ValueError("와일드카드나 검색 조건 대신 실제 원자와 결합을 입력하세요.")
    if mol.GetNumConformers() and mol.GetConformer().Is3D():
        coords = mol.GetConformer().GetPositions()
        positions = {tuple(coords[a.GetIdx()]) for a in mol.GetAtoms() if a.GetAtomicNum() > 1}
        if len(positions) != mol.GetNumHeavyAtoms():
            raise ValueError("3D 좌표가 같은 중원자가 있습니다. SDF 파일을 확인하세요.")
    return mol


def parse_smiles(text):
    text = text.strip()
    if not text or not text.isascii() or not text.isprintable() or re.search(r"\s", text):
        raise ValueError("공백·줄바꿈·이름 없이 SMILES 한 개만 입력하세요.")
    params = Chem.SmilesParserParams()
    params.parseName = False
    params.allowCXSMILES = False
    mol = Chem.MolFromSmiles(text, params)
    if (mol is None or not 2 <= mol.GetNumHeavyAtoms() <= 128
            or len(Chem.GetMolFrags(mol)) != 1 or not any(a.GetAtomicNum() == 6 for a in mol.GetAtoms())):
        raise ValueError("단일 유기 소분자의 SMILES를 확인하세요 (중원자 2–128개).")
    return _checked_ligand(mol)


def parse_sdf(text):
    """One complete MOL block, optional SD fields and one optional terminator."""
    parts = re.split(r"(?m)^\$\$\$\$[ \t]*$", text.replace("\r\n", "\n").replace("\r", "\n"))
    if len(parts) > 2 or (len(parts) == 2 and parts[1].strip()):
        raise ValueError("SDF에는 한 개의 분자만 넣어 주세요.")
    blocks = re.split(r"(?m)^M  END[ \t]*$", parts[0])
    if len(blocks) != 2:
        raise ValueError("분자 종료 표시를 확인하세요. 한 파일에 한 구조만 지원합니다.")
    for field in re.split(r"\n[ \t]*\n+", blocks[1].strip()):
        if field and not re.match(r"^>.*<[^>]+>", field):
            raise ValueError("분자 뒤에 해석할 수 없는 데이터가 있습니다.")
    mol = Chem.MolFromMolBlock(blocks[0] + "M  END\n", removeHs=False, strictParsing=True)
    if (mol is None or not 2 <= mol.GetNumHeavyAtoms() <= 128
            or len(Chem.GetMolFrags(mol)) != 1 or not any(a.GetAtomicNum() == 6 for a in mol.GetAtoms())
            or not np.isfinite(mol.GetConformer().GetPositions()).all()):
        raise ValueError("SDF 구조와 좌표를 확인하세요. 유기 소분자 한 개만 지원합니다.")
    return _checked_ligand(mol)


def prepare_ligand(payload, folder):
    text = payload["ligand"].strip()
    if payload["format"] == "smiles":
        mol = parse_smiles(text)
        (folder / "input.smi").write_text(text + "\n")
    else:
        (folder / "input.sdf").write_text(payload["ligand"])
        mol = parse_sdf(payload["ligand"])
    mol = Chem.AddHs(mol, addCoords=True)
    if not mol.GetNumConformers() or not mol.GetConformer().Is3D():
        params = AllChem.ETKDGv3()
        params.randomSeed = 42
        if AllChem.EmbedMolecule(mol, params) < 0:
            raise ValueError("리간드의 3D 구조 생성에 실패했습니다.")
        if AllChem.MMFFHasAllMoleculeParams(mol):
            AllChem.MMFFOptimizeMolecule(mol)
    (folder / "ligand.sdf").write_text(Chem.MolToMolBlock(mol) + "\n$$$$\n")
    setup = MoleculePreparation().prepare(mol)
    if len(setup) != 1:
        raise ValueError("단일 리간드의 PDBQT를 준비할 수 없습니다.")
    block, ok, error = PDBQTWriterLegacy.write_string(setup[0])
    if not ok:
        raise ValueError(f"리간드 PDBQT 변환 실패. {error[:250]}")
    (folder / "ligand.pdbqt").write_text(block)
    coords = mol.GetConformer().GetPositions()[
        [a.GetIdx() for a in mol.GetAtoms() if a.GetAtomicNum() > 1]
    ]
    return float(np.linalg.norm(coords[:, None, :] - coords[None, :, :], axis=2).max())


def execute(cmd, folder, log, timeout):
    with (folder / log).open("w") as out:
        result = subprocess.run(
            cmd, cwd=folder, stdout=out, stderr=subprocess.STDOUT, timeout=timeout
        )
    if result.returncode:
        details = (folder / log).read_text(errors="replace")[-850:]
        raise ValueError(f"{log} 단계 실패. {details}")


def prepare_receptor(folder, pdb):
    (folder / "receptor.pdbqt").unlink(missing_ok=True)
    (folder / "structure.pdb").write_bytes(pdb.encode())
    protein = [
        line
        for line in pdb.splitlines()
        if line.startswith("TER ")
        or (
            line.startswith("ATOM  ")
            and gemmi.find_tabulated_residue(line[17:20].strip()).is_amino_acid()
        )
    ]
    (folder / "protein.pdb").write_text("\n".join(protein) + "\nEND\n")
    execute(
        [
            sys.executable, "-m", "meeko.cli.mk_prepare_receptor",
            "--read_pdb",
            "protein.pdb",
            "--default_altloc",
            "A",
            "-a",
            "-p",
            "receptor.pdbqt",
        ],
        folder,
        "receptor.log",
        240,
    )
    rec = (folder / "receptor.pdbqt").read_text()
    present = {
        (l[21].strip(), int(l[22:26]), l[26].strip())
        for l in rec.splitlines()
        if l.startswith(("ATOM", "HETATM"))
    }
    return present


def dock_site(folder, req, row, geo, diameter, present, pdb, fixed_size=None):
    if any(
        (r["chain"], r["resi"], r["icode"]) not in present for r in geo["selection"]
    ):
        raise ValueError(
            "수용체 준비 중 포켓 잔기가 제외되었습니다. 다른 구조나 포켓을 선택하세요."
        )
    size = (
        fixed_size
        if fixed_size is not None
        else [
            round(max(s + 2 * req["padding"], diameter + 2 * req["padding"]), 3)
            for s in geo["span"]
        ]
    )
    if max(size) > 80 or np.prod(size) > 125000:
        raise ValueError(
            "검색 박스가 너무 큽니다. 더 작은 포켓을 선택하거나 여백을 줄여 주세요."
        )
    options = dict(zip(("center_x", "center_y", "center_z"), geo["center"]))
    options.update(dict(zip(("size_x", "size_y", "size_z"), size)))
    options.update(exhaustiveness=req["exhaustiveness"], num_modes=9, seed=42, cpu=req.get("cpu", 2))
    (folder / "vina.conf").write_text(
        "\n".join(f"{k} = {v}" for k, v in options.items()) + "\n"
    )
    (folder / "poses.pdbqt").unlink(missing_ok=True)
    execute(
        [
            str(VINA),
            "--receptor",
            "receptor.pdbqt",
            "--ligand",
            "ligand.pdbqt",
            "--config",
            "vina.conf",
            "--out",
            "poses.pdbqt",
        ],
        folder,
        "vina.log",
        1200,
    )
    poses = (folder / "poses.pdbqt").read_text()
    energies = pose_energies(poses)
    manifest = dict(
        accession=req["accession"],
        pocket=row,
        geometry=geo,
        vina=options,
        energies=energies,
        units="angstrom, kcal/mol",
        engine="AutoDock Vina 1.2.7",
        catalog="HOTPocket v2, BioLiP2"
        if row["method"] == "BioLiP2"
        else "HOTPocket v2, Feature Set B",
        structure_sha256=hashlib.sha256(pdb.encode()).hexdigest(),
        preparation="First model, amino acid ATOM records, altloc A, rigid protein. Heteroatoms including metals, cofactors, ligands and waters excluded. Meeko 0.8.0; input ligand charge retained.",
    )
    return manifest


def finish(folder, manifest, **summary):
    if "receptor_context" not in manifest and (folder / "structure.pdb").is_file():
        from receptor_context import describe
        manifest["receptor_context"] = describe(
            (folder / "structure.pdb").read_text(), manifest["geometry"]["selection"],
            manifest["pocket"], (folder / "poses.pdbqt").read_text())
    state(
        folder,
        "running",
        "대표 포즈 및 결과 파일 저장" if summary else "결과 파일 저장",
        phase="save",
        **summary,
    )
    if not summary:
        summary.update(
            pose_dispersion(
                folder / "poses.pdbqt", len(manifest["energies"]), include_values=True
            )
        )
        manifest.update(summary)
    try:
        manifest["interactions"] = contact_report(folder)
    except (OSError, ValueError) as exc:
        manifest["interaction_error"] = str(exc)
    if (folder / "request.json").is_file():
        manifest.update(pocket_policy.fields(json.loads((folder / "request.json").read_text())))
        manifest["job"] = folder.name
        manifest["input_sha256"] = hashlib.sha256((folder / "request.json").read_bytes()).hexdigest()
    manifest["pose_sha256"] = hashlib.sha256((folder / "poses.pdbqt").read_bytes()).hexdigest()
    (folder / "result.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False)
    )
    with ZipFile(folder / "result.zip", "w", ZIP_DEFLATED) as z:
        hashes = []
        for p in sorted(folder.iterdir()):
            if p.name == "worker.log":
                continue  # Startup diagnostics may contain local installation paths.
            if (
                p.suffix in (".smi", ".sdf", ".pdbqt", ".pdb", ".log", ".conf", ".csv")
                or p.name == "result.json"
            ):
                content = p.read_bytes()
                z.writestr(p.name, content)
                hashes.append(f"{hashlib.sha256(content).hexdigest()}  {p.name}\n")
        z.writestr("SHA256SUMS.txt", "".join(hashes))
    state(
        folder,
        "complete",
        "도킹 완료",
        energies=manifest["energies"],
        center=manifest["geometry"]["center"],
        size=[manifest["vina"]["size_" + axis] for axis in "xyz"],
        **summary,
    )


def run(folder):
    req = json.loads((folder / "request.json").read_text())
    pocket_policy.check(req)
    state(folder, "running", "리간드 3D 구조 준비", phase="prepare")
    diameter = prepare_ligand(req, folder)
    if req.get("mode", "manual") != "manual":
        from screening import screen

        screen(folder, req, diameter)
        return
    with closing(connect()) as db:
        row = dict(
            db.execute("SELECT * FROM pockets WHERE id=?", (req["pocket"],)).fetchone()
        )
    state(folder, "running", "수용체 준비 및 포켓 좌표 확인", phase="compute")
    geo, pdb = site_geometry(row, req["accession"])
    present = prepare_receptor(folder, pdb)
    state(folder, "running", "AutoDock Vina 탐색", phase="dock", vina_log="vina.log")
    finish(folder, dock_site(folder, req, row, geo, diameter, present, pdb))


if __name__ == "__main__":
    directory = JOBS / sys.argv[1]
    try:
        run(directory)
    except Exception as exc:
        state(directory, "failed", "도킹 실패", error=str(exc)[:1300])
        raise
