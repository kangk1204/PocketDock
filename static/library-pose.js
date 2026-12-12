"use strict";

let posePluginPromise;
let poseDrawing = Promise.resolve();
let ligandFocus = null;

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
    plugin.canvas3d.setProps({ renderer: { backgroundColor: 0x172e31 }, cameraResetDurationMs: 0 });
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
    ligandFocus = null;
    await plugin.clear();
    const builder = plugin.builders.structure;
    let ligand;
    await plugin.dataTransaction(async () => {
      const receptor = await loadPoseStructure(plugin, view.protein, "pdb", "단백질");
      const polymer = await builder.tryCreateComponentStatic(receptor, "polymer");
      if (polymer) await builder.representation.addRepresentation(polymer, {
        type: "cartoon", color: "uniform", colorParams: { value: 0x69a69f }, typeParams: { alpha: 0.32 },
      });
      const pocket = await pocketComponent(builder, receptor, view.selection);
      if (pocket) await builder.representation.addRepresentation(pocket, {
        type: "ball-and-stick", color: "uniform", colorParams: { value: 0xc08a48 },
        typeParams: { sizeFactor: 0.10, alpha: 0.65, ignoreHydrogens: true },
      });
      ligand = await loadPoseStructure(plugin, view.pose_sdf, "sdf", name);
      await builder.representation.addRepresentation(ligand, {
        type: "ball-and-stick", color: "element-symbol",
        colorParams: { carbonColor: { name: "uniform", params: { value: 0xe976aa } } },
        typeParams: { sizeFactor: 0.30, multipleBonds: "symmetric" },
      });
    }, { rethrowErrors: true });
    if (!current()) return;
    ligandFocus = ligand.data.boundary.sphere;
    plugin.managers.camera.focusSphere(ligandFocus, { minRadius: 4, extraRadius: 3, durationMs: 0 });
  });
  poseDrawing = draw;
  return draw;
}

document.getElementById("refocusPose").addEventListener("click", async () => {
  const plugin = await posePluginPromise;
  if (ligandFocus && plugin) plugin.managers.camera.focusSphere(ligandFocus, { minRadius: 4, extraRadius: 3, durationMs: 200 });
});
