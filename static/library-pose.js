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
const contextPanel = document.createElement("div");
frame.append(tools, stage, contextPanel, nearby);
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
const extra = document.createElement("details");
extra.className = "pose-extra";
const caption = document.createElement("summary");
caption.textContent = "측정 · 시점 · 이미지 저장";
const actions = document.createElement("div");
actions.className = "pose-tools";
const readout = document.createElement("p");
readout.setAttribute("role","status");
extra.append(caption, actions, readout);
stage.after(extra);
const overlay = document.createElement("canvas");
overlay.className = "pose-overlay";
overlay.setAttribute("aria-hidden","true");
stage.insertBefore(overlay,hover);
const pressed = button => button.getAttribute("aria-pressed") === "true";
function toggle(text, handler) {
  const b = control(actions, text, () => {
    b.setAttribute("aria-pressed", !pressed(b));
    handler(pressed(b));
  });
  b.setAttribute("aria-pressed","false");
  return b;
}
const residueLabels = toggle("잔기 이름", drawAnnotations);
const ruler = toggle("거리 측정", on => {
  if (!scene) return;
  scene.points = [];
  readout.textContent = on ? "확대하고 원자 두 개를 차례로 클릭하세요." : "";
  drawAnnotations();
});
const saveCamera = control(actions, "시점 저장", () => {
  scene.camera = scene.plugin.canvas3d.camera.getSnapshot();
  restoreCamera.disabled = false;
  readout.textContent = "현재 포즈의 시점을 저장했습니다. 포즈를 바꾸면 초기화됩니다.";
});
const restoreCamera = control(actions, "시점 복원", () => {
  if (scene?.camera) scene.plugin.canvas3d.camera.setState(scene.camera, 220);
});
const png = control(actions, "고해상도 PNG", exportPose);
let imagePass;

function measure(loci) {
  if (!scene || !pressed(ruler)) return;
  if (loci?.kind !== "element-loci" || !loci.elements.length) {
    readout.textContent = "막대 대신 원자의 중심을 클릭하세요.";
    return;
  }
  const loc = molstar.lib.structure.StructureElement.Loci.getFirstLocation(loci);
  if (!loc || loc.unit.kind !== 0) return;
  const { unit, element:i } = loc;
  const { residue, atom } = atomInfo(unit,i);
  const pos = unit.conformation;
  const xyz = [pos.x(i),pos.y(i),pos.z(i)];
  const label = (unit.model === scene.model ? "리간드" : residue) + " " + atom;
  const points = scene.points;
  if (points.length === 2) points.length = 0;
  if (points[0]?.xyz.every((x,j)=>x===xyz[j])) {
    readout.textContent = "다른 원자를 선택하세요.";
    return;
  }
  points.push({xyz,label});
  if (points.length === 1) readout.textContent = label + " 선택 · 두 번째 원자를 클릭하세요.";
  else {
    scene.distance = Math.hypot(...xyz.map((v,j)=>v-points[0].xyz[j])).toFixed(2)+" Å";
    readout.textContent = points[0].label+" ↔ "+label+" · "+scene.distance;
  }
  drawAnnotations();
}
function annotate(canvas, camera) {
  const ctx = canvas.getContext("2d");
  const {width, height} = canvas;
  const scale = Math.max(1, width/610);
  const project = xyz => {
    const p = camera.project([0,0,0,0],xyz);
    return [p[0]*width/camera.viewport.width, height-p[1]*height/camera.viewport.height];
  };
  ctx.save();
  ctx.font = "600 "+(12*scale)+"px system-ui";
  ctx.textAlign = "center";
  const boxes = [];
  function tag(x,y,text,priority=false) {
    const w = ctx.measureText(text).width/2+6*scale;
    if (x<0 || x>width || y<0 || y>height) return;
    x=Math.max(w,Math.min(width-w,x));
    y=Math.max(12*scale,Math.min(height-12*scale,y));
    if (!priority && boxes.some(([a,b,c])=>Math.abs(a-x)<w+c && Math.abs(b-y)<24*scale)) return;
    boxes.push([x,y,w]);
    ctx.fillStyle="#0b2539ed";
    ctx.fillRect(x-w,y-11*scale,w*2,22*scale);
    ctx.fillStyle=priority?"#ffee89":"#ffffff";
    ctx.fillText(text,x,y+4*scale);
  }
  if(scene.points.length) {
    const [a,b] = scene.points.map(p=>project(p.xyz));
    ctx.strokeStyle="#ffed63";
    ctx.lineWidth=2*scale;
    for (const [x,y] of [a,b].filter(Boolean)) {
      ctx.beginPath();ctx.arc(x,y,8*scale,0,Math.PI*2);ctx.stroke();
    }
    if (b) {
      ctx.beginPath();ctx.setLineDash([4*scale,3*scale]);ctx.moveTo(...a);ctx.lineTo(...b);ctx.stroke();
      tag((a[0]+b[0])/2,(a[1]+b[1])/2,scene.distance,true);
    }
  }
  if (pressed(residueLabels) && pressed(layers.pocket))
    for (const [label,atom] of scene.labels) tag(...project(atom.xyz),label);
  ctx.restore();
}
function drawAnnotations() {
  if (!scene) return;
  const w = stage.clientWidth, h = stage.clientHeight;
  if (!w || !h) return;
  if (!pressed(residueLabels) && !scene.points.length) {
    overlay.hidden = true;
    return;
  }
  overlay.hidden = false;
  const ratio = Math.min(2,window.devicePixelRatio);
  overlay.width=w*ratio; overlay.height=h*ratio;
  annotate(overlay,scene.plugin.canvas3d.camera);
}
function exportPose() {
  const active=scene;
  if (!active || png.disabled) return;
  png.disabled=true;
  readout.textContent="이미지 준비 중…";
  poseDrawing=poseDrawing.then(async()=>{
    if (active!==scene) return;
    const canvas=active.plugin.canvas3d;
    const aspect=stage.clientWidth/stage.clientHeight;
    const options={postprocessing:canvas.props.postprocessing, multiSample:{...canvas.props.multiSample,mode:"off"}};
    if (!imagePass) imagePass=canvas.getImagePass(options);
    else imagePass.setProps(options);
    const w=Math.round(2400*Math.min(1,aspect)),h=Math.round(2400*Math.min(1,1/aspect));
    const pixels=await imagePass.getImageData({shouldUpdate:false},w,h);
    if (scene!==active) return;
    const out=document.createElement("canvas");
    out.width=w;out.height=h;
    out.getContext("2d").putImageData(pixels,0,0);
    annotate(out,imagePass.camera || canvas.camera);
    const blob=await new Promise(resolve=>out.toBlob(resolve));
    if (!blob) throw Error("PNG");
    if (scene!==active) return;
    const a=document.createElement("a");
    a.download="PocketDock-"+active.name.replace(/[^a-zA-Z0-9가-힣_-]/g,"_").slice(0,60)+"-"+active.key+".png";
    a.href=URL.createObjectURL(blob);a.click();
    setTimeout(()=>URL.revokeObjectURL(a.href),1500);
    readout.textContent=w+" × "+h+" PNG 저장을 요청했습니다.";
  }).catch(error=>{
    console.error(error);
    if (scene===active) readout.textContent="이미지를 만들지 못했습니다. 화면을 줄이고 다시 시도하세요.";
  }).finally(()=>{png.disabled=false;});
}

function setPoseVisible(visible) {
  extra.hidden = !visible;
  if (!visible) contextPanel.replaceChildren();
  if (!visible) {
    overlay.hidden = true;
    ruler.setAttribute("aria-pressed",false);
    readout.textContent="";
    restoreCamera.disabled=true;
  }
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
  drawAnnotations();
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
    plugin.canvas3d.didDraw.subscribe(drawAnnotations);
    plugin.canvas3d.interaction.click.subscribe(({current})=>measure(current?.loci));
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
    const next = { plugin, name, key:view.pocket_id || "pose", points:[], labels:[] };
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
      next.contextLayers = {};
      next.contextLayers.pose = await builder.representation.addRepresentation(ligand, {
        type: "ball-and-stick", color: "element-symbol",
        colorParams: { carbonColor: { name: "uniform", params: { value: 0xff69a6 } } },
        typeParams: { sizeFactor: 0.32, ignoreHydrogens: true, multipleBonds: "symmetric" },
      });
    }, { rethrowErrors: true });
    if (!current()) return;
    next.ligand = ligand.data.boundary.sphere;
    next.model = ligand.data.units[0].model;
    showNeighbors(next.site?.data, ligand.data);
    if (next.site) {
      const residues=new Map();
      for (const point of heavyAtoms(next.site.data)) {
        const {residue,atom}=atomInfo(point.unit,point.i);
        if (atom==="CA" || !residues.has(residue)) residues.set(residue,point);
      }
      next.labels=[...residues];
    }
    for (const [key,button] of Object.entries(layers)) {
      button.hidden = key === "surface" ? !next.site : !next[key];
      button.setAttribute("aria-pressed", !!next[key]);
    }
    scene = next;
    ReceptorContext.mount(contextPanel, view.receptor_context, view.protein,
      (key, on, lines, color, zoom) => {
        const change = poseDrawing.catch(() => {}).then(async () => {
          if (next !== scene || !current()) return;
          if (!next.contextLayers[key]) {
            const original = await loadPoseStructure(plugin, lines.join("\n")+"\nEND\n", "pdb", "원본 성분");
            next.contextLayers[key] = await builder.representation.addRepresentation(original, {
              type:"spacefill", color:"uniform", colorParams:{value:parseInt(color.slice(1),16)},
              typeParams:{sizeFactor:0.36, ignoreHydrogens:true}
            });
          }
          if (next !== scene || !current()) return;
          plugin.state.data.updateCellState(next.contextLayers[key].ref, {isHidden:!on});
          if (zoom) {
            const points = zoom.map(row => [30,38,46].map(i => Number(row.slice(i,i+8))));
            const center = [0,1,2].map(i => points.reduce((s,p)=>s+p[i],0)/points.length);
            const radius = Math.max(...points.map(p=>Math.hypot(...p.map((v,i)=>v-center[i]))));
            focusPose({center,radius}, 3);
          }
        });
        poseDrawing = change.catch(() => {});
        return change;
      });
    plugin.managers.camera.focusSphere(scene.ligand, { minRadius: 4, extraRadius: 3, durationMs: 0 });
  });
  poseDrawing = draw;
  return draw;
}
