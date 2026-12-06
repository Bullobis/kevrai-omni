// renderer/modules/openworld-ply.js — 二进制 little-endian PLY 解析。
//
// 默认保持旧行为：把点云缩放到 2.6 米、居中，供点云查看器直接使用。
// 传 { normalize: false } 时返回原始坐标和 bbox，世界舞台会自己决定摆位。

const SIZES = {
  char: 1, uchar: 1, int8: 1, uint8: 1,
  short: 2, ushort: 2, int16: 2, uint16: 2,
  int: 4, uint: 4, int32: 4, uint32: 4, float: 4, float32: 4,
  double: 8, float64: 8,
};

export function parseBinaryPly(input, opts = {}) {
  const normalize = opts.normalize !== false;
  const bytes = input instanceof Uint8Array ? input : new Uint8Array(input || []);
  const marker = new TextEncoder().encode("end_header\n");
  let headerEnd = -1;
  for (let i = 0; i + marker.length <= bytes.length; i++) {
    let ok = true;
    for (let j = 0; j < marker.length; j++) {
      if (bytes[i + j] !== marker[j]) { ok = false; break; }
    }
    if (ok) { headerEnd = i; break; }
  }
  if (headerEnd < 0) throw new Error("PLY header not found");
  const header = new TextDecoder("ascii").decode(bytes.subarray(0, headerEnd));
  if (!/format\s+binary_little_endian/.test(header)) throw new Error("only binary little-endian PLY is supported");
  let element = "";
  let count = 0;
  let stride = 0;
  const props = [];
  for (const line of header.split(/\r?\n/)) {
    const tline = line.trim();
    if (tline.startsWith("element ")) {
      const parts = tline.split(/\s+/);
      element = parts[1] || "";
      if (element === "vertex") count = Math.max(0, parseInt(parts[2], 10) || 0);
      continue;
    }
    if (element === "vertex" && tline.startsWith("property ")) {
      const parts = tline.split(/\s+/);
      if (parts[1] === "list") throw new Error("list properties are not supported");
      const size = SIZES[parts[1]];
      if (!size) throw new Error(`unsupported PLY property type: ${parts[1]}`);
      props.push({ name: parts[2], type: parts[1], offset: stride });
      stride += size;
    }
  }
  if (!count || !stride) throw new Error("PLY has no vertex data");
  const start = headerEnd + marker.length;
  if (start + count * stride > bytes.length) throw new Error("PLY vertex data is truncated");
  const get = {
    name: (name) => props.find((p) => p.name === name),
  };
  for (const name of ["x", "y", "z"]) if (!get.name(name)) throw new Error(`PLY missing ${name}`);
  const pos = new Float32Array(count * 3);
  const col = new Float32Array(count * 3);
  const view = new DataView(bytes.buffer, bytes.byteOffset + start, count * stride);
  const read = (prop, at) => {
    if (!prop) return 0;
    if (prop.type === "uchar" || prop.type === "uint8") return view.getUint8(at);
    if (prop.type === "char" || prop.type === "int8") return view.getInt8(at);
    if (prop.type === "ushort" || prop.type === "uint16") return view.getUint16(at, true);
    if (prop.type === "short" || prop.type === "int16") return view.getInt16(at, true);
    if (prop.type === "uint" || prop.type === "uint32") return view.getUint32(at, true);
    if (prop.type === "int" || prop.type === "int32") return view.getInt32(at, true);
    if (prop.type === "double" || prop.type === "float64") return view.getFloat64(at, true);
    return view.getFloat32(at, true);
  };
  const px = get.name("x"), py = get.name("y"), pz = get.name("z");
  const pr = get.name("red"), pg = get.name("green"), pb = get.name("blue");
  const channel = (v, fallback) => (pr || pg || pb ? Math.max(0, Math.min(1, v / 255)) : fallback);
  let minX = Infinity, minY = Infinity, minZ = Infinity;
  let maxX = -Infinity, maxY = -Infinity, maxZ = -Infinity;
  for (let i = 0; i < count; i++) {
    const base = i * stride;
    const x = read(px, base + px.offset);
    const y = read(py, base + py.offset);
    const z = read(pz, base + pz.offset);
    pos[i * 3] = x; pos[i * 3 + 1] = y; pos[i * 3 + 2] = z;
    col[i * 3] = channel(read(pr, base + (pr ? pr.offset : 0)), 0.75);
    col[i * 3 + 1] = channel(read(pg, base + (pg ? pg.offset : 0)), 0.78);
    col[i * 3 + 2] = channel(read(pb, base + (pb ? pb.offset : 0)), 0.82);
    if (x < minX) minX = x; if (x > maxX) maxX = x;
    if (y < minY) minY = y; if (y > maxY) maxY = y;
    if (z < minZ) minZ = z; if (z > maxZ) maxZ = z;
  }
  const bbox = { minX, minY, minZ, maxX, maxY, maxZ };
  if (!normalize) return { positions: pos, colors: col, count, bbox };
  const cx = (minX + maxX) / 2, cy = (minY + maxY) / 2, cz = (minZ + maxZ) / 2;
  const span = Math.max(1e-6, maxX - minX, maxY - minY, maxZ - minZ);
  const scale = 2.6 / span;
  for (let i = 0; i < count; i++) {
    pos[i * 3] = (pos[i * 3] - cx) * scale;
    pos[i * 3 + 1] = (pos[i * 3 + 1] - cy) * scale;
    pos[i * 3 + 2] = (pos[i * 3 + 2] - cz) * scale;
  }
  return { positions: pos, colors: col, count, bbox };
}

export default parseBinaryPly;
