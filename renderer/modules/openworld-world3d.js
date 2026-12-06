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
  terrainHeight,
  valueNoise2D,
} from "./openworld-world3d-logic.js";

const WORLD_SIZE = 180;

export class WorldStage extends RigStage {
  constructor(canvas, opts = {}) {
    super(canvas, { ...opts, bounds: Number.isFinite(opts.bounds) ? opts.bounds : 26 });
    this.worldSeed = Number.isFinite(opts.seed) ? opts.seed : 11;
    this.worldGroup = null;
    this.cloud = null;
    this.cloudInfo = null;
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
      opacity: 0.72,
      depthWrite: false,
      fog: false,
    });
    for (let i = 0; i < 9; i++) {
      const cloud = new THREE.Group();
      const a = (i / 9) * Math.PI * 2 + 0.4;
      const r = 85 + ((i * 23) % 55);
      cloud.position.set(Math.cos(a) * r, 42 + ((i * 13) % 24), Math.sin(a) * r);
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
    group.add(this._makeMeadow(seed));

    const props = scatterProps(seed, 58, { bounds: 30, minRadius: 5.5 });
    group.add(this._makeProps(props));
    this.colliders = props.map((p) => ({ x: p.x, z: p.z, r: 0.34 + p.scale * 0.36 }));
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
    const mat = new THREE.MeshStandardMaterial({ color: 0x7d93a4, roughness: 1, flatShading: true });
    for (let i = 0; i < 18; i++) {
      const a = (i / 18) * Math.PI * 2 + (seed % 7) * 0.11;
      const r = 78 + ((i * 37 + seed * 13) % 30);
      const h = 18 + ((i * 17 + seed * 5) % 15);
      const base = 15 + ((i * 11 + seed) % 11);
      const cone = new THREE.Mesh(new THREE.ConeGeometry(base, h, 5), mat);
      cone.position.set(Math.cos(a) * r, h / 2 - 2.6, Math.sin(a) * r);
      cone.rotation.y = a;
      g.add(cone);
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
    for (let i = 0; i < flowerCount; i++) {
      const ang = rand() * Math.PI * 2;
      const r = 2 + Math.sqrt(rand()) * 32;
      const x = Math.cos(ang) * r;
      const z = Math.sin(ang) * r;
      const y = terrainHeight(x, z);
      dummy.position.set(x, Math.max(y, -0.7) + 0.26, z);
      dummy.rotation.set(0, 0, 0);
      dummy.scale.setScalar(0.8 + rand() * 0.7);
      dummy.updateMatrix();
      flowers.setMatrixAt(i, dummy.matrix);
      flowers.setColorAt(i, tint.setHex(petals[(i * 7) % petals.length]));
    }
    flowers.instanceMatrix.needsUpdate = true;
    if (flowers.instanceColor) flowers.instanceColor.needsUpdate = true;
    group.add(flowers);

    return group;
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
    return terrainHeight(x, z);
  }

  reset() {
    this.player = { x: 0, z: 0, yaw: 0, facing: Math.PI };
    this.camera = { distance: 4.8, pitch: 0.28, height: 1.55 };
    this._prevPlayer = { x: 0, z: 0 };
    if (this.model) {
      this.model.position.set(0, this.groundHeightAt(0, 0), 0);
      this.model.rotation.y = Math.PI * 2;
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
    this.worldSeed = seed;
    this._buildWorld(seed);
    if (this.cloud) {
      this.cloud.position.y = this.groundHeightAt(this.cloud.position.x, this.cloud.position.z) + 0.06;
    }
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
    const geo = new THREE.BufferGeometry();
    geo.setAttribute("position", new THREE.BufferAttribute(t.positions, 3));
    geo.setAttribute("color", new THREE.BufferAttribute(cloud.colors, 3));
    geo.computeBoundingSphere();
    const mat = new THREE.PointsMaterial({
      size: 0.045,
      vertexColors: true,
      sizeAttenuation: true,
      transparent: true,
      opacity: 0.95,
      depthWrite: true,
    });
    const points = new THREE.Points(geo, mat);
    const cx = 0;
    const cz = -15;
    points.position.set(cx, this.groundHeightAt(cx, cz) + 0.06, cz);
    points.name = "ply-cloud";

    if (this.cloud) {
      this.scene.remove(this.cloud);
      this.cloud.geometry?.dispose();
      this.cloud.material?.dispose();
    }
    this.cloud = points;
    this.scene.add(points);
    this.cloudInfo = { points: t.count, size: t.span, height: t.height };
    this.render();
    return this.cloudInfo;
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
    return stats;
  }

  worldStats() {
    return {
      seed: this.worldSeed,
      trees: this.treeCount || 0,
      rocks: this.rockCount || 0,
      bounds: this.bounds,
      cloud: this.cloudInfo ? this.cloudInfo.points : 0,
    };
  }

  dispose() {
    this._disposeWorld();
    if (this.cloud) {
      this.scene.remove(this.cloud);
      this.cloud.geometry?.dispose();
      this.cloud.material?.dispose();
      this.cloud = null;
    }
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
