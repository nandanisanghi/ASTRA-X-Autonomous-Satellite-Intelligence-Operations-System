// Offline digital-twin renderer (Canvas 2D, no dependencies).
// Used automatically when Three.js cannot be loaded (no internet). Same API as twin.js.
const COL = { nominal: "#22c55e", warning: "#f59e0b", critical: "#ef4444" };

export function initTwin(container) {
  const cv = document.createElement("canvas");
  cv.style.width = "100%"; cv.style.height = "100%"; cv.style.display = "block";
  container.appendChild(cv);
  const ctx = cv.getContext("2d");
  const stars = Array.from({ length: 220 }, () => [Math.random(), Math.random(), Math.random() * 1.2 + 0.2]);
  let st = null;
  const t0 = performance.now();

  // isometric projection of a 3D point (x right, y up, z towards viewer) rotated by (rx, ry)
  function proj(p, rot, cx, cy, k) {
    let [x, y, z] = p;
    const cyw = Math.cos(rot.y), syw = Math.sin(rot.y);
    [x, z] = [x * cyw + z * syw, -x * syw + z * cyw];
    const cr = Math.cos(rot.x), sr = Math.sin(rot.x);
    [y, z] = [y * cr - z * sr, y * sr + z * cr];
    const cz = Math.cos(rot.z), sz = Math.sin(rot.z);
    [x, y] = [x * cz - y * sz, x * sz + y * cz];
    const persp = 1 / (1 + z * 0.06);
    return [cx + x * k * persp, cy - y * k * persp, z];
  }
  function box(c, rot, cx, cy, k, size, pos, fill, glow, light) {
    const [w, h, d] = size.map(v => v / 2), [px, py, pz] = pos;
    const v = [[-w, -h, -d], [w, -h, -d], [w, h, -d], [-w, h, -d], [-w, -h, d], [w, -h, d], [w, h, d], [-w, h, d]]
      .map(q => proj([q[0] + px, q[1] + py, q[2] + pz], rot, cx, cy, k));
    const faces = [[0, 1, 2, 3, 0.55], [4, 5, 6, 7, 1.0], [0, 1, 5, 4, 0.45], [3, 2, 6, 7, 0.9], [1, 2, 6, 5, 0.75], [0, 3, 7, 4, 0.65]];
    faces.map(f => ({ f, z: (v[f[0]][2] + v[f[1]][2] + v[f[2]][2] + v[f[3]][2]) / 4 }))
      .sort((a, b) => b.z - a.z)
      .forEach(({ f }) => {
        c.beginPath(); f.slice(0, 4).forEach((i, j) => j ? c.lineTo(v[i][0], v[i][1]) : c.moveTo(v[i][0], v[i][1])); c.closePath();
        c.fillStyle = shade(fill, f[4] * light); c.fill();
        c.strokeStyle = glow || "rgba(0,0,0,0.35)"; c.lineWidth = glow ? 2 : 1; c.stroke();
      });
    return proj(pos, rot, cx, cy, k);
  }
  function shade(hex, m) {
    const n = parseInt(hex.slice(1), 16);
    const r = Math.min(255, ((n >> 16) & 255) * m), g = Math.min(255, ((n >> 8) & 255) * m), b = Math.min(255, (n & 255) * m);
    return `rgb(${r | 0},${g | 0},${b | 0})`;
  }

  const labels = {};
  ["thermal", "power", "comms", "payload", "adcs"].forEach(k => {
    const el = document.createElement("div"); el.className = "twin-label"; container.appendChild(el); labels[k] = el;
  });

  function frame() {
    requestAnimationFrame(frame);
    const d = window.devicePixelRatio || 1, W = container.clientWidth, H = container.clientHeight;
    if (cv.width !== W * d || cv.height !== H * d) { cv.width = W * d; cv.height = H * d; }
    ctx.setTransform(d, 0, 0, d, 0, 0);
    ctx.fillStyle = "#02050c"; ctx.fillRect(0, 0, W, H);
    stars.forEach(([x, y, r]) => { ctx.fillStyle = "rgba(170,190,230,0.7)"; ctx.fillRect(x * W, y * H, r, r); });
    if (!st) return;
    const time = (performance.now() - t0) / 1000;
    const light = st.eclipse ? 0.35 : 1.0;
    // earth limb
    const g = ctx.createRadialGradient(W / 2, H * 2.1, H * 0.2, W / 2, H * 2.1, H * 1.5);
    g.addColorStop(0, "#1d4ed8"); g.addColorStop(0.97, "#0b2a5b"); g.addColorStop(1, "rgba(96,165,250,0.35)");
    ctx.fillStyle = g; ctx.beginPath(); ctx.arc(W / 2, H * 2.1, H * 1.5, 0, Math.PI * 2); ctx.fill();
    // attitude wobble from measured pointing error
    const wob = (st.att || 0.4) * Math.PI / 180 * 3;
    const rot = { x: -0.35 + Math.sin(time * 0.9) * wob, y: 0.6 + time * 0.05 + Math.sin(time * 0.6) * wob, z: Math.cos(time * 0.7) * wob };
    const cx = W / 2, cy = H * 0.45, k = Math.min(W, H) * 0.16;
    const sub = key => (st.subs[key] || { status: "nominal", risk: 0, label: key });
    const glow = key => { const s = sub(key).status; if (s === "nominal") return null;
      const a = s === "critical" ? 0.55 + 0.45 * Math.sin(time * 5) : 0.8; return hexA(COL[s], a); };
    function hexA(hex, a) { const n = parseInt(hex.slice(1), 16); return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a})`; }
    // downlink beam
    if (st.link) {
      const p = proj([0, -1.0, 0], rot, cx, cy, k);
      ctx.fillStyle = `rgba(56,189,248,${0.06 + 0.04 * Math.sin(time * 4)})`;
      ctx.beginPath(); ctx.moveTo(p[0], p[1]); ctx.lineTo(p[0] - k * 0.9, H); ctx.lineTo(p[0] + k * 0.9, H); ctx.closePath(); ctx.fill();
    }
    // draw back-to-front: panels, body, lens, dish
    const parts = [
      ["power", () => { box(ctx, rot, cx, cy, k, [1.8, 0.04, 0.85], [-1.85, 0.1, 0], "#1e3a8a", glow("power"), light);
                        return box(ctx, rot, cx, cy, k, [1.8, 0.04, 0.85], [1.85, 0.1, 0], "#1e3a8a", glow("power"), light); }, [2.6, 0.15, 0]],
      ["thermal", () => box(ctx, rot, cx, cy, k, [0.9, 1.3, 0.9], [0, 0, 0], "#b8c2d6", glow("thermal"), light), [0.5, 0.2, 0.5]],
      ["payload", () => box(ctx, rot, cx, cy, k, [0.4, 0.35, 0.4], [0, 0.82, 0], "#374151", glow("payload"), light), [0, 1.05, 0]],
      ["comms", () => box(ctx, rot, cx, cy, k, [0.55, 0.12, 0.55], [0, -0.75, 0.15], "#e5e7eb", glow("comms"), light), [0, -1.1, 0.4]],
    ];
    parts.map(p => ({ p, z: proj(p[2], rot, cx, cy, k)[2] })).sort((a, b) => b.z - a.z).forEach(({ p }) => p[1]());
    // ADCS ring
    ctx.strokeStyle = hexA(COL[sub("adcs").status], 0.7); ctx.lineWidth = 1.5; ctx.beginPath();
    for (let i = 0; i <= 64; i++) { const a = i / 64 * Math.PI * 2; const q = proj([Math.cos(a), 0, Math.sin(a)], rot, cx, cy, k);
      i ? ctx.lineTo(q[0], q[1]) : ctx.moveTo(q[0], q[1]); }
    ctx.stroke();
    const anc = { thermal: [0.5, 0.2, 0.5], power: [2.6, 0.15, 0], comms: [0, -1.1, 0.4], payload: [0, 1.05, 0], adcs: [-1.0, 0, 0.2] };
    Object.entries(anc).forEach(([key, a]) => {
      const q = proj(a, rot, cx, cy, k), el = labels[key], s = sub(key);
      el.style.left = q[0] + "px"; el.style.top = q[1] + "px";
      el.className = "twin-label " + s.status;
      el.innerHTML = `<b>${s.label}</b><span>risk ${Math.round(s.risk)}</span>`;
    });
    ctx.fillStyle = "#7d8aa5"; ctx.font = "11px system-ui"; ctx.fillText("offline renderer · " + (st.eclipse ? "eclipse" : "sunlit"), 10, H - 10);
  }
  frame();
  return { update(s) { st = s; } };
}
