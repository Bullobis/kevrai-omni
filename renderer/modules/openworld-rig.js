// renderer/modules/openworld-rig.js — 骨骼角色舞台（three.js + GLTFLoader + AnimationMixer）。
//
// 职责：把一个带骨骼的 GLB 载入画布，播放 Idle / Walk / Run，第三人称跟随相机，
// WASD / Shift / 鼠标拖动 / 滚轮控制。纯逻辑在 openworld-rig-logic.js。
//
// GLB 通过 ArrayBuffer 传入（调用方用 IPC 读文件），不在页面里发网络请求。
import * as THREE from "../vendor/three/three.module.js";
import { GLTFLoader } from "../vendor/three/GLTFLoader.js";
import { FBXLoader } from "../vendor/three/FBXLoader.js";
import {
  RIG_CLIPS,
  RIG_PART_BY_BONE,
  RIG_PARTS,
  cameraRig,
  facingFromInput,
  partColorsFromSpec,
  pickClip,
  stepRigPlayer,
} from "./openworld-rig-logic.js";
import { parseCharacterSpec } from "./openworld-logic.js";

const DEFAULT_BOUNDS = 12;

export class RigStage {
  constructor(canvas, opts = {}) {
    this.canvas = canvas;
    this.bounds = Number.isFinite(opts.bounds) ? opts.bounds : DEFAULT_BOUNDS;
    this.keys = {};
    this.player = { x: 0, z: 0, yaw: 0 };
    this.camera = { distance: 2.6, pitch: 0.22, height: 1.05 };
    this.playing = false;
    this.model = null;
    this.mixer = null;
    this.actions = {};
    this.current = null;
    this.partColors = partColorsFromSpec(parseCharacterSpec(""));
    this._raf = 0;
    this._last = 0;
    this._disposed = false;
    this.webgl = false;
    this.error = "";

    try {
      this.renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: false, preserveDrawingBuffer: true });
      this.renderer.setPixelRatio(Math.min(2, window.devicePixelRatio || 1));
      this.webgl = true;
    } catch (e) {
      this.error = String((e && e.message) || e);
      return;
    }

    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color(0x0b0e14);
    this.cam = new THREE.PerspectiveCamera(55, 16 / 9, 0.05, 400);

    this.scene.add(new THREE.HemisphereLight(0xdfe8ff, 0x30343c, 1.15));
    const sun = new THREE.DirectionalLight(0xffffff, 1.6);
    sun.position.set(4, 9, 6);
    this.scene.add(sun);
    this.sun = sun;

    // 地面 + 网格：判断站位和移动方向
    const ground = new THREE.Mesh(
      new THREE.PlaneGeometry(this.bounds * 2, this.bounds * 2),
      new THREE.MeshStandardMaterial({ color: 0x161a22, roughness: 0.95, metalness: 0 }),
    );
    ground.rotation.x = -Math.PI / 2;
    this.scene.add(ground);
    const grid = new THREE.GridHelper(this.bounds * 2, Math.round(this.bounds * 2), 0x4a5a78, 0x26303f);
    grid.position.y = 0.002;
    this.scene.add(grid);
    // 边界框，方便看出 clamp 生效
    const border = new THREE.LineSegments(
      new THREE.EdgesGeometry(new THREE.BoxGeometry(this.bounds * 2, 2.4, this.bounds * 2)),
      new THREE.LineBasicMaterial({ color: 0x2f3b52 }),
    );
    border.position.y = 1.2;
    this.scene.add(border);
    // 简易舞台的地面三件套；WorldStage 会拆掉它们换成真实地形。
    this._flatEnv = [ground, grid, border];

    this._bindInput();
    this.resize();
    this._applyCamera();
    this.render();
  }

  _bindInput() {
    const c = this.canvas;
    this._onKeyDown = (e) => {
      if (!this.playing) return;
      const k = (e.key || "").toLowerCase();
      if (k === "shift") { this.keys.shift = true; return; }
      if (["w", "a", "s", "d", "arrowup", "arrowdown", "arrowleft", "arrowright"].includes(k)) {
        const map = { arrowup: "w", arrowdown: "s", arrowleft: "a", arrowright: "d" };
        this.keys[map[k] || k] = true;
        e.preventDefault();
      }
    };
    this._onKeyUp = (e) => {
      const k = (e.key || "").toLowerCase();
      if (k === "shift") { this.keys.shift = false; return; }
      const map = { arrowup: "w", arrowdown: "s", arrowleft: "a", arrowright: "d" };
      delete this.keys[map[k] || k];
    };
    window.addEventListener("keydown", this._onKeyDown);
    window.addEventListener("keyup", this._onKeyUp);

    let drag = null;
    c.addEventListener("pointerdown", (e) => {
      drag = { x: e.clientX, y: e.clientY, yaw: this.player.yaw, pitch: this.camera.pitch };
      c.setPointerCapture?.(e.pointerId);
    });
    c.addEventListener("pointermove", (e) => {
      if (!drag) return;
      this.player.yaw = drag.yaw - (e.clientX - drag.x) * 0.006;
      this.camera.pitch = Math.max(-0.15, Math.min(1.1, drag.pitch + (e.clientY - drag.y) * 0.004));
      this._applyCamera();
      this.render();
    });
    const end = () => { drag = null; };
    c.addEventListener("pointerup", end);
    c.addEventListener("pointercancel", end);
    c.addEventListener("wheel", (e) => {
      e.preventDefault();
      this.camera.distance = Math.max(1.2, Math.min(12, this.camera.distance + Math.sign(e.deltaY) * 0.35));
      this._applyCamera();
      this.render();
    }, { passive: false });
    c.addEventListener("dblclick", () => this.reset());
    window.addEventListener("resize", () => { this.resize(); this.render(); });
  }

  resize() {
    if (!this.renderer) return;
    const rect = this.canvas.getBoundingClientRect();
    const w = Math.max(320, Math.round(rect.width || 640));
    const h = Math.max(240, Math.round(rect.height || w * 0.58));
    this.renderer.setSize(w, h, false);
    this.cam.aspect = w / h;
    this.cam.updateProjectionMatrix();
  }

  reset() {
    this.player = { x: 0, z: 0, yaw: 0 };
    this.camera = { distance: 2.6, pitch: 0.22, height: 1.05 };
    this._applyCamera();
    this.render();
  }

  /** 地面高度（米）。默认平地；WorldStage 覆盖成真实地形。 */
  groundHeightAt(_x, _z) {
    return 0;
  }

  /** 角色贴地（外部地形变化时调用）。 */
  snapToGround() {
    if (!this.model) return;
    this.model.position.y = this.groundHeightAt(this.player.x, this.player.z);
  }

  /** 载入 GLB（ArrayBuffer）。失败抛错，不静默降级。 */
  async loadGlb(arrayBuffer) {
    if (!this.webgl) throw new Error("WebGL 不可用");
    const loader = new GLTFLoader();
    const gltf = await new Promise((res, rej) => {
      loader.parse(arrayBuffer, "", res, rej);
    });
    return this._install(gltf.scene, gltf.animations || []);
  }

  /** 载入 FBX（ArrayBuffer）。FBXLoader.parse 是同步的。 */
  async loadFbx(arrayBuffer) {
    if (!this.webgl) throw new Error("WebGL 不可用");
    const loader = new FBXLoader();
    const root = loader.parse(arrayBuffer, "");
    return this._install(root, root.animations || []);
  }

  /** 统一安装：归一化尺寸、贴地、收集部位、挂 AnimationMixer。 */
  _install(root, animations) {
    this._clearModel();
    // 脚底贴地 + 归一到 1.7 米
    const box = new THREE.Box3().setFromObject(root);
    const size = box.getSize(new THREE.Vector3());
    const scale = 1.7 / (size.y || 1);
    root.scale.setScalar(scale);
    const after = new THREE.Box3().setFromObject(root);
    root.position.y -= after.min.y;
    this.model = root;
    this.scene.add(root);

    // 记录每个顶点属于哪个骨骼 → 部位，用于按文字描述上色
    this._boneParts = [];
    root.traverse((o) => {
      if (o.isSkinnedMesh) {
        const geo = o.geometry;
        const joints = geo.attributes.skinIndex;
        const skeleton = o.skeleton;
        if (joints && skeleton) {
          const parts = new Array(joints.count);
          for (let i = 0; i < joints.count; i++) {
            const bone = skeleton.bones[joints.getX(i)];
            parts[i] = RIG_PART_BY_BONE[bone?.name] || "outfit";
          }
          this._boneParts.push({ mesh: o, parts });
          o.frustumCulled = false; // 蒙皮网格的包围盒不跟随骨骼，关闭剔除
        }
      }
    });

    this.mixer = new THREE.AnimationMixer(root);
    this.actions = {};
    for (const clip of animations) {
      this.actions[clip.name] = this.mixer.clipAction(clip);
    }
    this.applyPartColors(this.partColors);
    this._play(RIG_CLIPS.idle, true);
    this._applyCamera();
    this.render();
    return {
      bones: this._countBones(),
      clips: Object.keys(this.actions),
      vertices: this._countVerts(),
      skinned: (this._boneParts || []).length,
    };
  }

  _countBones() {
    let n = 0;
    this.model?.traverse((o) => { if (o.isBone) n++; });
    return n;
  }

  _countVerts() {
    let n = 0;
    this.model?.traverse((o) => { if (o.isSkinnedMesh) n += o.geometry.attributes.position.count; });
    return n;
  }

  _clearModel() {
    if (this.model) {
      this.scene.remove(this.model);
      this.model.traverse((o) => {
        if (o.isMesh) {
          o.geometry?.dispose();
          const m = o.material;
          if (Array.isArray(m)) m.forEach((x) => x.dispose());
          else m?.dispose();
        }
      });
    }
    this.mixer = null;
    this.actions = {};
    this.current = null;
    this._boneParts = [];
    this.model = null;
  }

  /** 按部位上色。colors: { hair, skin, outfit, pants, shoes }（0..1 RGB）。 */
  applyPartColors(colors) {
    this.partColors = { ...this.partColors, ...(colors || {}) };
    for (const { mesh, parts } of this._boneParts || []) {
      const geo = mesh.geometry;
      const col = geo.attributes.color;
      if (!col) continue;
      for (let i = 0; i < parts.length; i++) {
        const rgb = this.partColors[parts[i]] || this.partColors.outfit;
        col.setXYZ(i, rgb[0], rgb[1], rgb[2]);
      }
      col.needsUpdate = true;
      if (mesh.material) mesh.material.vertexColors = true;
    }
    this.render();
  }

  /** 用一句文字描述改外观（发色/上衣/裤子/肤色）。 */
  applyPrompt(prompt) {
    const spec = parseCharacterSpec(prompt);
    this.applyPartColors(partColorsFromSpec(spec));
    return spec;
  }

  _play(name, immediate = false) {
    // 外部资产的 clip 名不一定是 Idle/Walk/Run：缺哪个就退回第一个可用 clip，
    // 绝不凭空造动作。UI 会把实际 clip 列表显示出来。
    const next = this.actions[name] || this.actions[RIG_CLIPS.idle] || Object.values(this.actions)[0];
    if (!next || this.current === next) return;
    next.reset().play();
    if (this.current && !immediate) this.current.crossFadeTo(next, 0.18, false);
    else if (this.current) this.current.stop();
    this.current = next;
  }

  enterPlay() {
    if (!this.webgl) return false;
    this.playing = true;
    this._last = performance.now();
    const loop = (now) => {
      if (this._disposed || !this.playing) return;
      const dt = Math.min(0.1, (now - this._last) / 1000);
      this._last = now;
      this.tick(dt);
      this._raf = requestAnimationFrame(loop);
    };
    this._raf = requestAnimationFrame(loop);
    return true;
  }

  exitPlay() {
    this.playing = false;
    this.keys = {};
    cancelAnimationFrame(this._raf);
  }

  tick(dt) {
    const next = stepRigPlayer(this.player, this.keys, dt, this.bounds);
    // player.yaw 是相机朝向，不能拿角色朝向覆盖它，否则相机会跟着转、
    // 移动方向也会反馈成弧线。角色朝向单独放 facing。
    const facing = facingFromInput(this.player, this.keys);
    this.player = {
      x: next.x,
      z: next.z,
      yaw: this.player.yaw,
      facing: next.moving ? facing : (this.player.facing ?? this.player.yaw),
    };
    this._play(pickClip(next.speed));
    if (this.mixer) this.mixer.update(dt);
    if (this.model) {
      // 模型默认朝 +z；rotY(facing + PI) 让它背对相机、朝移动方向
      this.model.position.x = this.player.x;
      this.model.position.z = this.player.z;
      this.model.position.y = this.groundHeightAt(this.player.x, this.player.z);
      this.model.rotation.y = this.player.facing + Math.PI;
    }
    this._applyCamera();
    this.render();
  }

  _applyCamera() {
    if (!this.cam) return;
    const r = cameraRig(this.player, this.camera);
    const gy = this.groundHeightAt(this.player.x, this.player.z);
    // 相机自身也要避开身后的坡，否则上坡时镜头会钻进地形。
    const camGround = this.groundHeightAt(r.x, r.z);
    const camY = Math.max(r.y + gy, camGround + 0.7);
    this.cam.position.set(r.x, camY, r.z);
    this.cam.lookAt(r.lookX, r.lookY + gy, r.lookZ);
  }

  render() {
    if (!this.renderer) return;
    this.renderer.render(this.scene, this.cam);
  }

  dispose() {
    this._disposed = true;
    this.exitPlay();
    window.removeEventListener("keydown", this._onKeyDown);
    window.removeEventListener("keyup", this._onKeyUp);
    this._clearModel();
    this.renderer?.dispose();
  }
}

export { RIG_CLIPS, RIG_PARTS };
