"use strict";

let posePluginPromise;
let poseDrawing = Promise.resolve();
let scene = null;
const viewport = document.getElementById("libraryViewer");
const stage = viewport.parentElement;
const frame = document.createElement("div");
frame.className = "pose-frame";
stage.before(frame);
const tools = document.createElement("div");
tools.className = "pose-tools";
const nearby = document.createElement("div");
nearby.className = "pose-nearby";
const hover = document.createElement("div");
hover.className = "pose-hover";
stage.append(hover);
frame.append(tools, stage, nearby);
const refocus = document.getElementById("refocusPose");
tools.append(refocus);
refocus.className = "";
refocus.textContent = "리간드 중심";

function control(parent, text, action) {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = text;
  button.onclick = action;
  parent.append(button);
  return button;
}

function expand(active) {
  frame.classList.toggle("expanded", active);
  expandButton.textContent = active ? "축소" : "크게 보기";
  expandButton.setAttribute("aria-expanded", active);
}
control(tools, "전체 구조", () => focusPose(scene?.whole, 1));
const layers = {};
for (const [key, title] of [["polymer","단백질"], ["pocket","잔기"], ["surface","표면"]]) {
  layers[key] = control(tools, title, () => toggleLayer(key));
}
layers.surface.title = "선택한 포켓 잔기의 가우시안 표면";
const light = control(tools, "밝은 배경", () => {
  const active = light.getAttribute("aria-pressed") !== "true";
  light.setAttribute("aria-pressed", active);
  scene?.plugin.canvas3d.setProps({ renderer: { backgroundColor: active ? 0xf4f7fa : 0x102331 } });
});
light.setAttribute("aria-pressed", "false");
const expandButton = control(tools, "크게 보기", () => expand(!frame.classList.contains("expanded")));
document.addEventListener("keydown", e => {
  if (e.key === "Escape" && frame.classList.contains("expanded")) {
    expand(false);
    expandButton.focus();
  }
});
function setPoseVisible(visible) {
  refocus.hidden = tools.hidden = nearby.hidden = !visible;
  viewport.style.visibility = visible ? "visible" : "hidden";
  if (!visible) {
    expand(false);
    hover.textContent = "";
    scene = null;
  }
}
setPoseVisible(false);
function focusPose(sphere, extraRadius = 3, button) {
  if (!scene || !sphere) return;
  for (const b of nearby.querySelectorAll("button")) b.setAttribute("aria-pressed", b === button);
  scene.plugin.managers.camera.focusSphere(sphere, { minRadius: 4, extraRadius, durationMs: 250 });
}
refocus.onclick = () => focusPose(scene?.ligand);

async function toggleLayer(key) {
  const active = scene;
  if (!active) return;
  const button = layers[key];
  const on = button.getAttribute("aria-pressed") !== "true";
  if (key === "surface" && !active.surface) {
    button.disabled = true;
    button.textContent = "표면 생성 중…";
    // Serialize the optional mesh with pose replacement.
    poseDrawing = poseDrawing.then(async () => {
      if (active !== scene) return;
      active.surface = await active.plugin.builders.structure.representation.addRepresentation(active.site, {
        type: "gaussian-surface", color: "uniform", colorParams: { value: 0x62cfce },
        typeParams: { alpha: 0.22, resolution: 0.65, ignoreHydrogens: true },
      });
    });
    try { await poseDrawing; }
    catch {
      if (scene === active) hover.textContent = "포켓 표면을 만들 수 없습니다.";
      return;
    } finally {
      button.textContent = "표면";
      button.disabled = false;
    }
  }
  if (active !== scene || !active[key]) return;
  active.plugin.state.data.updateCellState(active[key].ref, { isHidden: !on });
  button.setAttribute("aria-pressed", on);
}

function atomInfo(unit, index) {
  const h = unit.model.atomicHierarchy;
  const r = h.residueAtomSegments.index[index];
  const c = h.chainAtomSegments.index[index];
  const residue = [h.chains.auth_asym_id.value(c), h.atoms.auth_comp_id.value(index),
    h.residues.auth_seq_id.value(r) + (h.residues.pdbx_PDB_ins_code.value(r) || "")].join(" ");
  return { residue, atom: h.atoms.auth_atom_id.value(index) };
}

function heavyAtoms(structure) {
  const atoms = [];
  for (const unit of structure.units) {
    if (unit.kind !== 0) continue;
    for (const i of unit.elements) {
      if (["H", "D"].includes(unit.model.atomicHierarchy.atoms.type_symbol.value(i))) continue;
      const pos = unit.conformation;
      atoms.push({ unit, i, xyz: [pos.x(i), pos.y(i), pos.z(i)] });
    }
  }
  return atoms;
}

function showNeighbors(site, ligand) {
  nearby.replaceChildren();
  if (!site) return;
  const closest = new Map();
  const atoms = heavyAtoms(ligand);
  for (const { unit, i, xyz } of heavyAtoms(site)) {
    const { residue, atom } = atomInfo(unit, i);
    for (const other of atoms) {
      const d = Math.hypot(...xyz.map((v, j) => v - other.xyz[j]));
      if (d > 5 || d >= (closest.get(residue)?.d ?? Infinity)) continue;
      const center = xyz.map((v, j) => (v + other.xyz[j]) / 2);
      closest.set(residue, { residue, atom, d, center });
    }
  }
  const rows = [...closest.values()].sort((a,b) => a.d - b.d).slice(0, 6);
  const note = document.createElement("p");
  note.textContent = rows.length ? "포켓 잔기 · 리간드와 가장 가까운 중원자 간 거리 (5 Å 이내, 최대 6개). 선택하면 확대됩니다." :
    "선택한 포켓에 리간드와 5 Å 이내인 중원자가 없습니다.";
  nearby.append(note);
  for (const { residue, atom, d, center } of rows) {
    const button = control(nearby, residue + " · " + d.toFixed(2) + " Å",
      () => focusPose({center, radius: d / 2}, 2, button));
    button.setAttribute("aria-pressed", "false");
    button.title = residue + " " + atom + " · 리간드까지의 최단 거리";
  }
}


async function createPosePlugin() {
  if (!window.molstar) {
    await new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = "/static/vendor/molstar-5.13.1/molstar.js";
      script.onload = resolve;
      script.onerror = () => { script.remove(); reject(Error("Mol* 뷰어를 불러올 수 없습니다.")); };
      document.head.append(script);
    });
  }
  const { PluginContext, DefaultPluginSpec } = molstar.lib.plugin;
  const plugin = new PluginContext(DefaultPluginSpec());
  const surface = document.getElementById("libraryViewer");
  try {
    await plugin.init();
    if (!await plugin.mountAsync(surface)) throw Error("이 브라우저에서 WebGL 3D 화면을 열 수 없습니다.");
    plugin.canvas3d.setProps({ renderer: { backgroundColor: 0x102331 }, cameraResetDurationMs: 0,
      camera: { mode: "orthographic" },
      postprocessing: { occlusion: { name: "on", params: {
        multiScale: { name: "off", params: {} }, color: 0x07121d, transparentThreshold: 0.4,
        blurDepthBias: 0.5, samples: 16, radius: 4, bias: 0.8, blurKernelSize: 11, resolutionScale: 0.5,
      } } }, });
    plugin.behaviors.interaction.hover.subscribe(({ current }) => {
      hover.textContent = "";
      const loci = current?.loci;
      if (!scene || loci?.kind !== "element-loci" || !loci.elements.length) return;
      const loc = molstar.lib.structure.StructureElement.Loci.getFirstLocation(loci);
      if (!loc || loc.unit.kind !== 0) return;
      const { residue, atom } = atomInfo(loc.unit, loc.element);
      hover.textContent = (loc.unit.model === scene.model ? scene.name : residue) + " · " + atom;
    });
    new ResizeObserver(() => plugin.handleResize()).observe(surface);
    return plugin;
  } catch (error) {
    plugin.dispose();
    throw error;
  }
}

async function loadPoseStructure(plugin, data, format, label) {
  const raw = await plugin.builders.data.rawData({ data, label });
  const builder = plugin.builders.structure;
  const trajectory = await builder.parseTrajectory(raw, format);
  const model = await builder.createModel(trajectory);
  return builder.createStructure(model, { name: "model", params: {} });
}

async function pocketComponent(builder, receptor, residues) {
  const { Queries, QueryContext, StructureProperties, StructureSelection, StructureElement } = molstar.lib.structure;
  const residueKey = (chain, number, insertion) => JSON.stringify([chain, number, insertion || ""]);
  const keys = new Set(residues.map(r => residueKey(r.chain, r.resi, r.icode)));
  const query = Queries.generators.atoms({ residueTest: ({ element }) => keys.has(residueKey(
    StructureProperties.chain.auth_asym_id(element),
    StructureProperties.residue.auth_seq_id(element),
    StructureProperties.residue.pdbx_PDB_ins_code(element),
  )) });
  const selection = query(new QueryContext(receptor.data));
  const bundle = StructureElement.Bundle.fromLoci(StructureSelection.toLociWithSourceUnits(selection));
  return builder.tryCreateComponent(receptor, {
    type: { name: "bundle", params: bundle }, nullIfEmpty: true, label: "포켓 잔기",
  }, "pocket");
}

function drawLibraryPose(view, name, current) {
  // Mol* mutates one scene asynchronously. Only the latest selection may reveal it.
  const draw = poseDrawing.catch(() => {}).then(async () => {
    if (!current()) return;
    if (!posePluginPromise) posePluginPromise = createPosePlugin().catch(error => {
      posePluginPromise = null;
      throw error;
    });
    const plugin = await posePluginPromise;
    if (!current()) return;
    const next = { plugin, name };
    await plugin.clear();
    const builder = plugin.builders.structure;
    let ligand;
    await plugin.dataTransaction(async () => {
      const receptor = await loadPoseStructure(plugin, view.protein, "pdb", "단백질");
      const polymer = await builder.tryCreateComponentStatic(receptor, "polymer");
      next.whole = receptor.data.boundary.sphere;
      if (polymer) next.polymer = await builder.representation.addRepresentation(polymer, {
        type: "cartoon", color: "uniform", colorParams: { value: 0x69a69f }, typeParams: { alpha: 0.32 },
      });
      const pocket = await pocketComponent(builder, receptor, view.selection);
      next.site = pocket;
      if (pocket) next.pocket = await builder.representation.addRepresentation(pocket, {
        type: "ball-and-stick", color: "element-symbol",
        colorParams: { carbonColor: { name: "uniform", params: { value: 0xe4ad62 } } },
        typeParams: { sizeFactor: 0.13, alpha: 0.88, ignoreHydrogens: true },
      });
      ligand = await loadPoseStructure(plugin, view.pose_sdf, "sdf", name);
      await builder.representation.addRepresentation(ligand, {
        type: "ball-and-stick", color: "element-symbol",
        colorParams: { carbonColor: { name: "uniform", params: { value: 0xff69a6 } } },
        typeParams: { sizeFactor: 0.32, ignoreHydrogens: true, multipleBonds: "symmetric" },
      });
    }, { rethrowErrors: true });
    if (!current()) return;
    next.ligand = ligand.data.boundary.sphere;
    next.model = ligand.data.units[0].model;
    showNeighbors(next.site?.data, ligand.data);
    for (const [key,button] of Object.entries(layers)) {
      button.hidden = key === "surface" ? !next.site : !next[key];
      button.setAttribute("aria-pressed", !!next[key]);
    }
    scene = next;
    plugin.managers.camera.focusSphere(scene.ligand, { minRadius: 4, extraRadius: 3, durationMs: 0 });
  });
  poseDrawing = draw;
  return draw;
}
