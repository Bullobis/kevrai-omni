// renderer/modules/openworld-world3d.js — 可漫游 3D 世界舞台。
//
// 在 RigStage 之上加：程序化地形、天空、水面、远山、树石景物、带阴影的日照，
// 以及可放进同一场景的 PLY 点云。角色仍然用 GLB/FBX + AnimationMixer，
// 第三人称 WASD 行走，脚下高度来自真实地形。
//
// 原则：不下载模型、不假装生成。地形和景物是本地确定性生成；
// 点云来自用户选择的 PLY；人物来自 GLB/FBX。
import * as THREE from "../vendor/three/three.module.js";
import { RigStage } from "./openworld-rig.js";
import { parseBinaryPly } from "./openworld-ply.js";
import {
  cloudTransform,
  mulberry32,
  scatterProps,
  sceneTransform,
  terrainHeight,
  valueNoise2D,
} from "./openworld-world3d-logic.js";

const WORLD_SIZE = 180;

export class WorldStage extends RigStage {
  constructor(canvas, opts = {}) {
    super(canvas, { ...opts, bounds: Number.isFinite(opts.bounds) ? opts.bounds : 26 });
    this.worldSeed = Number.isFinite(opts.seed) ? opts.seed : 11;
    // 默认朝向湖面与木栈道，而不是对着一片空草地。
    this.player = { x: 0, z: 0, yaw: 0.9, facing: 0.9 };
    this.worldGroup = null;
    this.cloud = null;
    this.cloudInfo = null;
    // 同一块画布上的四种世界来源：程序化世界 / 外部 Mesh / 点云 / 全景街景。
    // presentation 只控制可见性，渲染器、场景、相机和输入始终只有一套。
    this.presentation = "world";
    this.panoMesh = null;
    this.flatMesh = null;
    this.panoTexture = null;
    this.panoKind = "";
    this.avatarPoints = null;
    this._autoSpin = false;
    this._spinRaf = 0;
    this._sceneMeshes = [];
    this._groundRay = new THREE.Raycaster();
    this._groundOrigin = new THREE.Vector3();
    this._groundDir = new THREE.Vector3(0, -1, 0);
    if (!this.webgl) return;

    // 世界视角比角色舞台更远：看得见地形起伏和地平线
    this.camera = { distance: 4.8, pitch: 0.28, height: 1.55 };

    // 拆掉 RigStage 的空地台，换成真实世界
    for (const obj of this._flatEnv || []) {
      this.scene.remove(obj);
      obj.geometry?.dispose();
      if (Array.isArray(obj.material)) obj.material.forEach((m) => m.dispose());
      else obj.material?.dispose();
    }
    this._flatEnv = [];

    this.scene.background = new THREE.Color(0xaacbe2);
    this.scene.fog = new THREE.Fog(0xc4d6e4, 45, 195);
    this.renderer.shadowMap.enabled = true;
    this.renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
    this.renderer.toneMappingExposure = 1.05;

    this._buildSky();
    this._buildWorld(this.worldSeed);
    this._makeBlobShadow();
    this._applyCamera();
    this.render();
  }

  _buildSky() {
    const sky = new THREE.Mesh(
      new THREE.SphereGeometry(270, 32, 16),
      new THREE.ShaderMaterial({
        side: THREE.BackSide,
        depthWrite: false,
        uniforms: {
          top: { value: new THREE.Color(0x3f7fbf) },
          mid: { value: new THREE.Color(0x9fc3df) },
          low: { value: new THREE.Color(0xdfe6df) },
        },
        vertexShader: `
          varying float vY;
          void main() {
            vY = normalize(position).y;
            gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
          }
        `,
        fragmentShader: `
          uniform vec3 top; uniform vec3 mid; uniform vec3 low;
          varying float vY;
          void main() {
            float h = clamp(vY, -0.2, 1.0);
            vec3 c = h > 0.16 ? mix(mid, top, smoothstep(0.16, 0.85, h))
                              : mix(low, mid, smoothstep(-0.2, 0.16, h));
            gl_FragColor = vec4(c, 1.0);
          }
        `,
      }),
    );
    this.scene.add(sky);

    const sunDisk = new THREE.Mesh(
      new THREE.SphereGeometry(2.6, 16, 12),
      new THREE.MeshBasicMaterial({ color: 0xfff3cf, fog: false }),
    );
    sunDisk.position.set(52, 68, -78);
    this.scene.add(sunDisk);

    // 远景云层：低多边形团块，保持轻量，不抢地形
    const cloudMat = new THREE.MeshBasicMaterial({
      color: 0xffffff,
      transparent: true,
      opacity: 0.62,
      depthWrite: false,
      fog: false,
    });
    for (let i = 0; i < 9; i++) {
      const cloud = new THREE.Group();
      const a = (i / 9) * Math.PI * 2 + 0.4;
      const r = 72 + ((i * 23) % 58);
      cloud.position.set(Math.cos(a) * r, 30 + ((i * 13) % 22), Math.sin(a) * r);
      cloud.scale.setScalar(0.8 + ((i * 7) % 5) * 0.16);
      const puffs = [
        [0, 0, 0, 7.5, 2.6, 4.2],
        [-6, -0.6, 1, 5.5, 2.0, 3.2],
        [6, -0.5, -1, 5.8, 2.1, 3.4],
      ];
      for (const [x, y, z, sx, sy, sz] of puffs) {
        const puff = new THREE.Mesh(new THREE.SphereGeometry(1, 10, 8), cloudMat);
        puff.position.set(x, y, z);
        puff.scale.set(sx, sy, sz);
        cloud.add(puff);
      }
      this.scene.add(cloud);
    }

    if (this.sun) {
      this.sun.position.set(24, 38, 18);
      this.sun.intensity = 2.1;
      this.sun.color.set(0xfff1d6);
      this.sun.castShadow = true;
      this.sun.shadow.mapSize.set(1024, 1024);
      this.sun.shadow.camera.left = -20;
      this.sun.shadow.camera.right = 20;
      this.sun.shadow.camera.top = 20;
      this.sun.shadow.camera.bottom = -20;
      this.sun.shadow.camera.near = 1;
      this.sun.shadow.camera.far = 110;
      this.sun.shadow.bias = -0.0004;
      this.sun.shadow.normalBias = 0.02;
      this.scene.add(this.sun.target);
    }
  }

  _buildWorld(seed) {
    this._disposeWorld();
    const group = new THREE.Group();
    group.name = "world";
    this.worldGroup = group;
    this.scene.add(group);

    group.add(this._makeTerrain());
    group.add(this._makeWater());
    group.add(this._makeMountains(seed));
    group.add(this._makePath());
    group.add(this._makeMeadow(seed));
    group.add(this._makeDock());
    group.add(this._makeCabin());

    // 给木屋留一块空地，否则它会被树完全挡住。
    const props = scatterProps(seed, 58, { bounds: 30, minRadius: 5.5 }).filter(
      (p) => Math.hypot(p.x - 9, p.z - 7) > 4.3,
    );
    group.add(this._makeProps(props));
    this.colliders = props.map((p) => ({ x: p.x, z: p.z, r: 0.34 + p.scale * 0.36 }));
    this.colliders.push({ x: 9, z: 7, r: 2.8 });
    this.propCount = props.length;
    this.treeCount = props.filter((p) => p.type === "tree").length;
    this.rockCount = this.propCount - this.treeCount;
  }

  _makeTerrain() {
    const geo = new THREE.PlaneGeometry(WORLD_SIZE, WORLD_SIZE, 200, 200);
    geo.rotateX(-Math.PI / 2);
    const pos = geo.attributes.position;
    const colors = new Float32Array(pos.count * 3);
    const grass = new THREE.Color(0x6d7f57);
    const grass2 = new THREE.Color(0x7d8a5f);
    const high = new THREE.Color(0x8f8a70);
    const dirt = new THREE.Color(0x8a7356);
    const c = new THREE.Color();
    for (let i = 0; i < pos.count; i++) {
      const x = pos.getX(i);
      const z = pos.getZ(i);
      const y = terrainHeight(x, z);
      pos.setY(i, y);
      const blend = valueNoise2D(x, z, 41, 11);
      c.copy(grass).lerp(grass2, blend);
      if (y > 0.55) c.lerp(high, Math.min(1, (y - 0.55) / 1.2));
      const d = Math.hypot(x, z);
      if (d < 3.2) c.lerp(dirt, (1 - d / 3.2) * 0.85);
      colors[i * 3] = c.r;
      colors[i * 3 + 1] = c.g;
      colors[i * 3 + 2] = c.b;
    }
    geo.setAttribute("color", new THREE.BufferAttribute(colors, 3));
    geo.computeVertexNormals();
    const mesh = new THREE.Mesh(
      geo,
      new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.96, metalness: 0 }),
    );
    mesh.receiveShadow = true;
    return mesh;
  }

  _makeWater() {
    const geo = new THREE.CircleGeometry(120, 64);
    geo.rotateX(-Math.PI / 2);
    const mat = new THREE.MeshStandardMaterial({
      color: 0x2f6f86,
      roughness: 0.22,
      metalness: 0.15,
      transparent: true,
      opacity: 0.82,
    });
    const mesh = new THREE.Mesh(geo, mat);
    mesh.position.y = -0.78;
    mesh.receiveShadow = true;
    return mesh;
  }

  _makeMountains(seed) {
    const g = new THREE.Group();
    const layers = [
      { r: 138, n: 40, h: [20, 38], base: [16, 26], colors: [0x9db3c4, 0xa9bccb, 0x91a9bb] },
      { r: 110, n: 36, h: [15, 29], base: [14, 22], colors: [0x8199ac, 0x8da4b6, 0x768fa3] },
      { r: 86, n: 28, h: [10, 21], base: [11, 18], colors: [0x6d879a, 0x7a92a3, 0x647f93] },
    ];
    for (const layer of layers) {
      const mats = layer.colors.map(
        (color) => new THREE.MeshStandardMaterial({ color, roughness: 1, flatShading: true }),
      );
      for (let i = 0; i < layer.n; i++) {
        const a = (i / layer.n) * Math.PI * 2 + (seed % 11) * 0.07 + layer.r * 0.01;
        const jitter = ((i * 37 + seed * 13) % 11) / 11;
        const r = layer.r + jitter * 18;
        const h = layer.h[0] + ((i * 17 + seed * 5) % 100) / 100 * (layer.h[1] - layer.h[0]);
        const base = layer.base[0] + ((i * 11 + seed) % 100) / 100 * (layer.base[1] - layer.base[0]);
        const cone = new THREE.Mesh(new THREE.ConeGeometry(base, h, 5), mats[i % mats.length]);
        cone.position.set(Math.cos(a) * r, h / 2 - 3.2, Math.sin(a) * r);
        cone.rotation.y = a + jitter;
        g.add(cone);
      }
    }
    return g;
  }

  _makeMeadow(seed) {
    const group = new THREE.Group();
    const rand = mulberry32(seed * 977 + 13);
    const dummy = new THREE.Object3D();
    const tint = new THREE.Color();

    const count = 900;
    const blade = new THREE.ConeGeometry(0.05, 0.52, 3);
    blade.translate(0, 0.26, 0);
    const grassMat = new THREE.MeshStandardMaterial({ color: 0xffffff, roughness: 1 });
    const grass = new THREE.InstancedMesh(blade, grassMat, count);
    const a = new THREE.Color(0x587a45);
    const b = new THREE.Color(0x8c9c60);
    let n = 0;
    for (let i = 0; i < count * 3 && n < count; i++) {
      const ang = rand() * Math.PI * 2;
      const r = 1.2 + Math.sqrt(rand()) * 48;
      const x = Math.cos(ang) * r;
      const z = Math.sin(ang) * r;
      const y = terrainHeight(x, z);
      if (y < -0.72) continue;
      if ((this._pathPoints || []).some((q) => (x - q.x) ** 2 + (z - q.z) ** 2 < 0.72 ** 2)) continue;
      dummy.position.set(x, y, z);
      dummy.rotation.set(0, rand() * Math.PI * 2, 0);
      const sc = 0.7 + rand() * 0.9;
      dummy.scale.set(sc, sc * (0.8 + rand() * 0.6), sc);
      dummy.updateMatrix();
      grass.setMatrixAt(n, dummy.matrix);
      tint.copy(a).lerp(b, rand());
      grass.setColorAt(n, tint);
      n++;
    }
    grass.count = n;
    grass.instanceMatrix.needsUpdate = true;
    if (grass.instanceColor) grass.instanceColor.needsUpdate = true;
    grass.castShadow = false;
    grass.receiveShadow = false;
    group.add(grass);

    const flowerCount = 140;
    const head = new THREE.SphereGeometry(0.06, 6, 4);
    const flowerMat = new THREE.MeshStandardMaterial({ color: 0xffffff, roughness: 0.8 });
    const flowers = new THREE.InstancedMesh(head, flowerMat, flowerCount);
    const petals = [0xf4d35e, 0xf7f2df, 0xb98bc9, 0xe98b7a];
    let nf = 0;
    for (let i = 0; i < flowerCount * 2 && nf < flowerCount; i++) {
      const ang = rand() * Math.PI * 2;
      const r = 2 + Math.sqrt(rand()) * 32;
      const x = Math.cos(ang) * r;
      const z = Math.sin(ang) * r;
      const y = terrainHeight(x, z);
      if ((this._pathPoints || []).some((q) => (x - q.x) ** 2 + (z - q.z) ** 2 < 0.8 ** 2)) continue;
      dummy.position.set(x, Math.max(y, -0.7) + 0.26, z);
      dummy.rotation.set(0, 0, 0);
      dummy.scale.setScalar(0.8 + rand() * 0.7);
      dummy.updateMatrix();
      flowers.setMatrixAt(nf, dummy.matrix);
      flowers.setColorAt(nf, tint.setHex(petals[(nf * 7) % petals.length]));
      nf++;
    }
    flowers.count = nf;
    flowers.instanceMatrix.needsUpdate = true;
    if (flowers.instanceColor) flowers.instanceColor.needsUpdate = true;
    group.add(flowers);

    return group;
  }

  _makePath() {
    const curve = new THREE.CatmullRomCurve3([
      new THREE.Vector3(0, 0, 2.2),
      new THREE.Vector3(-2.2, 0, 1.6),
      new THREE.Vector3(-4.8, 0, 1.1),
      new THREE.Vector3(-7.0, 0, 0.55),
      new THREE.Vector3(-8.5, 0, 0),
    ]);
    const N = 72;
    const half = 0.62;
    const pos = [];
    const idx = [];
    this._pathPoints = [];
    for (let i = 0; i <= N; i++) {
      const p = curve.getPoint(i / N);
      this._pathPoints.push({ x: p.x, z: p.z });
      const t = curve.getTangent(i / N).normalize();
      const sx = -t.z * half;
      const sz = t.x * half;
      const y = terrainHeight(p.x, p.z) + 0.028;
      pos.push(p.x + sx, y, p.z + sz, p.x - sx, y, p.z - sz);
      if (i < N) {
        const a = i * 2;
        idx.push(a, a + 1, a + 2, a + 1, a + 3, a + 2);
      }
    }
    const geo = new THREE.BufferGeometry();
    geo.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3));
    geo.setIndex(idx);
    geo.computeVertexNormals();
    const mesh = new THREE.Mesh(
      geo,
      new THREE.MeshStandardMaterial({
        color: 0x9a8260,
        roughness: 1,
        polygonOffset: true,
        polygonOffsetFactor: -1,
      }),
    );
    mesh.receiveShadow = true;
    return mesh;
  }

  _makeDock() {
    const g = new THREE.Group();
    const wood = new THREE.MeshStandardMaterial({ color: 0x6e5741, roughness: 0.92 });
    const woodDark = new THREE.MeshStandardMaterial({ color: 0x57432f, roughness: 0.95 });
    const plankGeo = new THREE.BoxGeometry(0.62, 0.12, 2.5);
    for (let i = 0; i < 11; i++) {
      const plank = new THREE.Mesh(plankGeo, i % 2 ? wood : woodDark);
      plank.position.set(-8.75 - i * 0.68, -0.2, 0);
      plank.castShadow = true;
      plank.receiveShadow = true;
      g.add(plank);
    }
    const postGeo = new THREE.CylinderGeometry(0.12, 0.14, 1.5, 7);
    for (const x of [-9.1, -12.1, -15.1]) {
      for (const z of [-1.05, 1.05]) {
        const post = new THREE.Mesh(postGeo, woodDark);
        post.position.set(x, -0.78, z);
        post.castShadow = true;
        g.add(post);
      }
    }
    return g;
  }

  _makeCabin() {
    const g = new THREE.Group();
    const y = terrainHeight(9, 7);
    g.position.set(9, y, 7);
    g.rotation.y = Math.atan2(-9, -7);
    const wall = new THREE.MeshStandardMaterial({ color: 0x8a6c4e, roughness: 0.94 });
    const roof = new THREE.MeshStandardMaterial({ color: 0x5a3f35, roughness: 0.96, flatShading: true });
    const trim = new THREE.MeshStandardMaterial({ color: 0x4f3a2a, roughness: 0.9 });

    const body = new THREE.Mesh(new THREE.BoxGeometry(3.9, 2.5, 3.3), wall);
    body.position.y = 1.25;
    body.castShadow = true;
    body.receiveShadow = true;
    g.add(body);

    const top = new THREE.Mesh(new THREE.ConeGeometry(3.15, 1.55, 4), roof);
    top.position.y = 3.25;
    top.rotation.y = Math.PI / 4;
    top.castShadow = true;
    g.add(top);

    const door = new THREE.Mesh(new THREE.BoxGeometry(0.92, 1.65, 0.08), trim);
    door.position.set(0, 0.83, 1.68);
    g.add(door);

    const windowMat = new THREE.MeshStandardMaterial({
      color: 0xffd27a,
      emissive: 0xffb347,
      emissiveIntensity: 0.55,
      roughness: 0.4,
    });
    const win = new THREE.Mesh(new THREE.BoxGeometry(0.62, 0.62, 0.06), windowMat);
    win.position.set(1.1, 1.45, 1.68);
    g.add(win);

    const chimney = new THREE.Mesh(new THREE.BoxGeometry(0.5, 1.3, 0.5), trim);
    chimney.position.set(-1.0, 3.6, -0.8);
    chimney.castShadow = true;
    g.add(chimney);
    return g;
  }

  _makeProps(props) {
    const group = new THREE.Group();
    const trunkGeo = new THREE.CylinderGeometry(0.12, 0.18, 1.3, 6);
    const trunkMat = new THREE.MeshStandardMaterial({ color: 0x5a4433, roughness: 1 });
    const leafGeo = new THREE.ConeGeometry(0.95, 1.5, 7);
    const leafMats = [0x3f6b3a, 0x4b7a40, 0x315c34].map(
      (color) => new THREE.MeshStandardMaterial({ color, roughness: 0.95, flatShading: true }),
    );
    const rockGeo = new THREE.DodecahedronGeometry(0.62, 0);
    const rockMat = new THREE.MeshStandardMaterial({ color: 0x7b7c74, roughness: 1, flatShading: true });

    for (const p of props) {
      const y = terrainHeight(p.x, p.z);
      if (p.type === "tree") {
        const tree = new THREE.Group();
        const trunk = new THREE.Mesh(trunkGeo, trunkMat);
        trunk.position.y = 0.65;
        trunk.castShadow = true;
        tree.add(trunk);
        for (let k = 0; k < 3; k++) {
          const leaf = new THREE.Mesh(leafGeo, leafMats[k % leafMats.length]);
          leaf.position.y = 1.15 + k * 0.62;
          leaf.scale.setScalar(1 - k * 0.2);
          leaf.castShadow = true;
          tree.add(leaf);
        }
        tree.position.set(p.x, y, p.z);
        tree.rotation.y = p.rot;
        tree.scale.setScalar(p.scale);
        group.add(tree);
      } else {
        const rock = new THREE.Mesh(rockGeo, rockMat);
        rock.position.set(p.x, y + 0.18 * p.scale, p.z);
        rock.rotation.set(p.rot * 0.4, p.rot, p.rot * 0.2);
        rock.scale.set(p.scale, p.scale * 0.7, p.scale * 0.9);
        rock.castShadow = true;
        rock.receiveShadow = true;
        group.add(rock);
      }
    }
    return group;
  }

  _disposeWorld() {
    if (!this.worldGroup) return;
    this.scene.remove(this.worldGroup);
    this.worldGroup.traverse((o) => {
      if (o.isMesh) {
        o.geometry?.dispose();
        const m = o.material;
        if (Array.isArray(m)) m.forEach((x) => x.dispose());
        else m?.dispose();
      }
    });
    this.worldGroup = null;
  }

  groundHeightAt(x, z) {
    // 外部 Mesh 场景：真正向下打一条射线，取脚下最高的表面。
    // 以前这里固定返回 0，二楼、台阶和坡道都会穿模；现在至少尊重真实几何。
    if (this.sceneGroup && this._sceneMeshes.length) {
      this._groundOrigin.set(x, 80, z);
      this._groundRay.set(this._groundOrigin, this._groundDir);
      this._groundRay.far = 160;
      const hits = this._groundRay.intersectObjects(this._sceneMeshes, false);
      if (hits.length) return hits[0].point.y;
      return 0;
    }
    // 木栈道是可走的地面，否则角色会在岸边被深水挡住。
    if (x <= -8.45 && x >= -15.55 && Math.abs(z) <= 1.2) return -0.14;
    return terrainHeight(x, z);
  }

  /** 切换世界来源；所有来源共用同一个 WebGLRenderer、Scene、Camera 和 canvas。 */
  setPresentation(mode) {
    this.presentation = mode;
    const pano = mode === "pano";
    if (this.worldGroup) this.worldGroup.visible = mode === "world" || mode === "cloud";
    if (this.sceneGroup) this.sceneGroup.visible = mode === "scene";
    if (this.cloud) this.cloud.visible = mode === "cloud" || mode === "world";
    if (this.panoMesh) this.panoMesh.visible = pano && this.panoKind === "sphere";
    if (this.flatMesh) this.flatMesh.visible = pano && this.panoKind === "flat";
    if (this.model) this.model.visible = !pano;
    if (this._blob) this._blob.visible = !pano && !!this.model;
    this.panoMode = pano;
    this._applyCamera();
    this.render();
    return this.presentation;
  }

  /** 载入全景街景到同一张画布：球体内壁贴图，不再另起一个 2D 查看器。 */
  async loadPanorama(url) {
    if (!this.webgl) throw new Error("WebGL 不可用");
    const tex = await new THREE.TextureLoader().loadAsync(url);
    tex.colorSpace = THREE.SRGBColorSpace;
    tex.magFilter = THREE.LinearFilter;
    tex.minFilter = THREE.LinearFilter;
    tex.generateMipmaps = false;
    if (!this.panoMesh) {
      const geo = new THREE.SphereGeometry(240, 64, 40);
      const mat = new THREE.MeshBasicMaterial({ map: tex, side: THREE.BackSide, depthWrite: false, fog: false });
      this.panoMesh = new THREE.Mesh(geo, mat);
      this.panoMesh.renderOrder = -10;
      this.scene.add(this.panoMesh);
    } else {
      this.panoTexture?.dispose();
      this.panoMesh.material.map = tex;
      this.panoMesh.material.needsUpdate = true;
    }
    this.panoTexture = tex;
    this.panoKind = "sphere";
    if (this.flatMesh) this.flatMesh.visible = false;
    this.player = { x: 0, z: 0, yaw: 0, facing: 0 };
    this.camera.pitch = 0;
    this.setPresentation("pano");
    return { width: tex.image?.width || 0, height: tex.image?.height || 0 };
  }

  /** 普通透视街景照片：贴在同一场景里的一块平面上，不做球面拉伸。 */
  async loadFlatImage(url) {
    if (!this.webgl) throw new Error("WebGL 不可用");
    const tex = await new THREE.TextureLoader().loadAsync(url);
    tex.colorSpace = THREE.SRGBColorSpace;
    tex.minFilter = THREE.LinearFilter;
    tex.generateMipmaps = false;
    const aspect = (tex.image?.width || 16) / (tex.image?.height || 9);
    const height = 5.2;
    if (!this.flatMesh) {
      const mat = new THREE.MeshBasicMaterial({ map: tex, side: THREE.DoubleSide, fog: false });
      this.flatMesh = new THREE.Mesh(new THREE.PlaneGeometry(height * aspect, height), mat);
      this.flatMesh.position.set(0, 2.6, 8);
      this.scene.add(this.flatMesh);
    } else {
      this.flatMesh.material.map?.dispose();
      this.flatMesh.geometry?.dispose();
      this.flatMesh.geometry = new THREE.PlaneGeometry(height * aspect, height);
      this.flatMesh.material.map = tex;
      this.flatMesh.material.needsUpdate = true;
    }
    if (this.panoMesh) this.panoMesh.visible = false;
    this.panoKind = "flat";
    this.player = { x: 0, z: 0, yaw: 0, facing: 0 };
    this.camera.pitch = 0;
    this.setPresentation("pano");
    return { width: tex.image?.width || 0, height: tex.image?.height || 0 };
  }

  clearCloud() {
    if (!this.cloud) return;
    this.scene.remove(this.cloud);
    this.cloud.geometry?.dispose();
    this.cloud.material?.dispose();
    this.cloud = null;
    this.cloudInfo = null;
  }

  /** 载入调用方已经算好的点数组（单图深度视差），与 PLY 走同一套 Three.js 点云。 */
  loadPoints(positions, colors) {
    if (!this.webgl) throw new Error("WebGL 不可用");
    const n = Math.floor(positions.length / 3);
    if (!n) throw new Error("点云为空");
    const cloud = { positions: new Float32Array(positions), colors: new Float32Array(colors), count: n };
    const t = cloudTransform(cloud, { targetSize: 14 });
    this._installCloud(t, n);
    return { points: n, size: t.span, height: t.height };
  }

  _installCloud(t, count) {
    const geo = new THREE.BufferGeometry();
    geo.setAttribute("position", new THREE.BufferAttribute(t.positions, 3));
    geo.setAttribute("color", new THREE.BufferAttribute(t.colors, 3));
    geo.computeBoundingSphere();
    const mat = new THREE.PointsMaterial({
      size: 0.05,
      vertexColors: true,
      sizeAttenuation: true,
      transparent: true,
      opacity: 0.96,
      depthWrite: true,
    });
    const points = new THREE.Points(geo, mat);
    points.position.set(0, 0.06, -9);
    points.name = "point-cloud";
    this.clearCloud();
    this.cloud = points;
    this.scene.add(points);
    this.cloudInfo = { points: count, size: t.span, height: t.height };
    this.setPresentation("cloud");
  }

  /** 文字捏人的点阵角色：仍在同一个 Three.js 场景里，跟角色一起移动。 */
  setPointAvatar(positions, colors) {
    if (!this.webgl) throw new Error("WebGL 不可用");
    if (this.avatarPoints) {
      this.scene.remove(this.avatarPoints);
      this.avatarPoints.geometry?.dispose();
      this.avatarPoints.material?.dispose();
      this.avatarPoints = null;
    }
    const geo = new THREE.BufferGeometry();
    geo.setAttribute("position", new THREE.BufferAttribute(new Float32Array(positions), 3));
    geo.setAttribute("color", new THREE.BufferAttribute(new Float32Array(colors), 3));
    const mat = new THREE.PointsMaterial({ size: 0.055, vertexColors: true, sizeAttenuation: true });
    const pts = new THREE.Points(geo, mat);
    pts.position.set(0, this.groundHeightAt(0, 0), 0);
    this.avatarPoints = pts;
    this.scene.add(pts);
    this.setPresentation("cloud");
    return { count: Math.floor(positions.length / 3) };
  }

  setAutoRotate(on) {
    this._autoSpin = Boolean(on);
    cancelAnimationFrame(this._spinRaf);
    if (!this._autoSpin) return;
    const spin = () => {
      if (!this._autoSpin || this._disposed) return;
      this.player.yaw += 0.004;
      this._applyCamera();
      this.render();
      this._spinRaf = requestAnimationFrame(spin);
    };
    this._spinRaf = requestAnimationFrame(spin);
  }

  _applyCamera() {
    if (!this.cam) return;
    if (this.panoMode) {
      const cp = Math.cos(this.camera.pitch);
      this.cam.position.set(0, 1.65, 0);
      this.cam.lookAt(
        Math.sin(this.player.yaw) * cp,
        1.65 + Math.sin(this.camera.pitch),
        Math.cos(this.player.yaw) * cp,
      );
      return;
    }
    super._applyCamera();
  }

  reset() {
    this.player = { x: 0, z: 0, yaw: 0.9, facing: 0.9 };
    this.camera = { distance: 4.8, pitch: 0.28, height: 1.55 };
    this._prevPlayer = { x: 0, z: 0 };
    if (this.model) {
      this.model.position.set(0, this.groundHeightAt(0, 0), 0);
      this.model.rotation.y = this.player.facing + Math.PI;
    }
    this._applyCamera();
    this.render();
  }

  enterPlay() {
    this._prevPlayer = { x: this.player.x, z: this.player.z };
    return super.enterPlay();
  }

  /** 重新生成一个世界：同 seed 同结果。 */
  reroll(seed = this.worldSeed + 1) {
    this._disposeSceneGroup();
    this.worldSeed = seed;
    this._buildWorld(seed);
    if (this.cloud) {
      this.cloud.position.y = this.groundHeightAt(this.cloud.position.x, this.cloud.position.z) + 0.06;
    }
    this.setPresentation(this.cloud ? "cloud" : "world");
    this.snapToGround();
    this._applyCamera();
    this.render();
    return this.worldStats();
  }

  /** 载入 PLY 点云，放进同一世界；返回点数与尺寸。 */
  loadCloud(bytes) {
    if (!this.webgl) throw new Error("WebGL 不可用");
    const cloud = parseBinaryPly(bytes, { normalize: false });
    const t = cloudTransform(cloud, { targetSize: 14 });
    this._installCloud(t, t.count);
    return this.cloudInfo;
  }

  /**
   * v4.19.0 增量：载入外部 Mesh 场景（HY-World 2.0 导出的 GLB / OBJ，
   * 或内置示例房间）。替换程序化世界；角色仍在其中 WASD 行走。
   * 不假装生成：这里只做真实文件的解析与归一化。
   */
  async loadSceneGlb(arrayBuffer) {
    if (!this.webgl) throw new Error("WebGL 不可用");
    const { GLTFLoader } = await import("../vendor/three/GLTFLoader.js");
    const gltf = await new GLTFLoader().parseAsync(arrayBuffer, "");
    return this._installScene(gltf.scene, "glb");
  }

  loadSceneObj(text) {
    if (!this.webgl) throw new Error("WebGL 不可用");
    return import("../vendor/three/OBJLoader.js").then(({ OBJLoader }) => {
      const root = new OBJLoader().parse(text);
      return this._installScene(root, "obj");
    });
  }

  _installScene(root, kind) {
    const box = new THREE.Box3().setFromObject(root);
    if (box.isEmpty()) throw new Error("场景为空（没有网格）");
    const t = sceneTransform(
      { min: box.min.toArray(), max: box.max.toArray() },
      { targetSize: 20 },
    );
    if (!t) throw new Error("场景包围盒非法");
    this._disposeWorld();
    this.clearCloud();
    this._disposeSceneGroup();
    root.scale.setScalar(t.scale);
    root.position.set(t.offset[0], t.offset[1], t.offset[2]);
    let meshes = 0, verts = 0;
    this._sceneMeshes = [];
    root.traverse((o) => {
      if (o.isMesh) {
        meshes += 1;
        verts += o.geometry?.attributes?.position?.count || 0;
        o.castShadow = true;
        o.receiveShadow = true;
        this._sceneMeshes.push(o);
      }
    });
    if (!meshes) throw new Error("场景为空（没有网格）");
    this.sceneGroup = root;
    this.sceneMode = kind;
    this.scene.add(root);
    this.player = { x: 0, z: 0, yaw: this.player.yaw, facing: this.player.facing };
    this.setPresentation("scene");
    this.snapToGround();
    this._applyCamera();
    this.render();
    return { kind, meshes, vertices: verts, size: 20 };
  }

  _disposeSceneGroup() {
    if (!this.sceneGroup) return;
    this.scene.remove(this.sceneGroup);
    this.sceneGroup.traverse((o) => {
      if (o.isMesh) {
        o.geometry?.dispose();
        const m = o.material;
        if (Array.isArray(m)) m.forEach((x) => x.dispose());
        else m?.dispose();
      }
    });
    this.sceneGroup = null;
    this.sceneMode = "";
    this._sceneMeshes = [];
  }

  _makeBlobShadow() {
    const geo = new THREE.CircleGeometry(0.62, 28);
    const mat = new THREE.MeshBasicMaterial({
      color: 0x1d2418,
      transparent: true,
      opacity: 0.32,
      depthWrite: false,
      polygonOffset: true,
      polygonOffsetFactor: -2,
    });
    const blob = new THREE.Mesh(geo, mat);
    blob.rotation.x = -Math.PI / 2;
    blob.renderOrder = 2;
    this.scene.add(blob);
    this._blob = blob;
  }

  tick(dt) {
    if (this.panoMode) {
      this._applyCamera();
      this.render();
      return;
    }
    const prev = this._prevPlayer || { x: this.player.x, z: this.player.z };
    super.tick(dt);
    const p = this.player;
    const blocked =
      this.groundHeightAt(p.x, p.z) < -0.56 ||
      (this.colliders || []).some((c) => (p.x - c.x) ** 2 + (p.z - c.z) ** 2 < c.r * c.r);
    if (blocked) {
      p.x = prev.x;
      p.z = prev.z;
      if (this.model) {
        this.model.position.x = prev.x;
        this.model.position.z = prev.z;
        this.model.position.y = this.groundHeightAt(prev.x, prev.z);
      }
    }
    this._prevPlayer = { x: p.x, z: p.z };
    if (this.avatarPoints) {
      this.avatarPoints.position.set(p.x, this.groundHeightAt(p.x, p.z), p.z);
      this.avatarPoints.rotation.y = this.player.facing + Math.PI;
    }
    if (this._blob) {
      const visible = !!this.model;
      this._blob.visible = visible;
      if (visible) {
        const { x, z } = this.model.position;
        this._blob.position.set(x, this.groundHeightAt(x, z) + 0.02, z);
        if (this.sun) {
          this.sun.position.set(x + 22, 34, z + 16);
          this.sun.target.position.set(x, 0, z);
          this.sun.target.updateMatrixWorld();
        }
      }
    }
  }

  _install(root, animations) {
    const stats = super._install(root, animations);
    root.traverse((o) => {
      if (o.isMesh) {
        o.castShadow = true;
        o.receiveShadow = true;
      }
    });
    this.snapToGround();
    if (this.model) this.model.rotation.y = this.player.facing + Math.PI;
    return stats;
  }

  worldStats() {
    const out = {
      seed: this.worldSeed,
      trees: this.treeCount || 0,
      rocks: this.rockCount || 0,
      bounds: this.bounds,
      cloud: this.cloudInfo ? this.cloudInfo.points : 0,
      presentation: this.presentation,
    };
    if (this.sceneGroup) out.scene = this.sceneMode;
    return out;
  }

  dispose() {
    this.setAutoRotate(false);
    this._disposeWorld();
    this.clearCloud();
    if (this.avatarPoints) {
      this.scene.remove(this.avatarPoints);
      this.avatarPoints.geometry?.dispose();
      this.avatarPoints.material?.dispose();
      this.avatarPoints = null;
    }
    if (this.panoMesh) {
      this.scene.remove(this.panoMesh);
      this.panoMesh.geometry?.dispose();
      this.panoMesh.material?.dispose();
      this.panoMesh = null;
    }
    if (this.flatMesh) {
      this.scene.remove(this.flatMesh);
      this.flatMesh.geometry?.dispose();
      this.flatMesh.material?.dispose();
      this.flatMesh = null;
    }
    this.panoTexture?.dispose();
    this.panoTexture = null;
    if (this._blob) {
      this.scene.remove(this._blob);
      this._blob.geometry?.dispose();
      this._blob.material?.dispose();
      this._blob = null;
    }
    super.dispose();
  }
}

export default WorldStage;
