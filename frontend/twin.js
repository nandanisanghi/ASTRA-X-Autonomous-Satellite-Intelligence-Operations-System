// ASTRA-X 3D digital twin (Three.js). Colours each subsystem by AI risk,
// wobbles with attitude error, dims in eclipse and rotates the Earth below.
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";

const STATUS_COLOR = { nominal: 0x22c55e, warning: 0xf59e0b, critical: 0xef4444 };

function panelTexture() {
  const c = document.createElement("canvas"); c.width = 128; c.height = 256;
  const g = c.getContext("2d");
  g.fillStyle = "#0b1d4a"; g.fillRect(0, 0, 128, 256);
  g.strokeStyle = "#5b7bd6"; g.lineWidth = 2;
  for (let x = 0; x <= 128; x += 32) { g.beginPath(); g.moveTo(x, 0); g.lineTo(x, 256); g.stroke(); }
  for (let y = 0; y <= 256; y += 32) { g.beginPath(); g.moveTo(0, y); g.lineTo(128, y); g.stroke(); }
  const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; return t;
}

export function initTwin(container) {
  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
  renderer.setPixelRatio(window.devicePixelRatio);
  container.appendChild(renderer.domElement);
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(42, 1, 0.1, 500);
  camera.position.set(4.2, 2.4, 5.2);
  const controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true; controls.minDistance = 3; controls.maxDistance = 18;

  // stars
  const sg = new THREE.BufferGeometry(); const pts = [];
  for (let i = 0; i < 1500; i++) {
    const v = new THREE.Vector3().randomDirection().multiplyScalar(120 + Math.random() * 60); pts.push(v.x, v.y, v.z);
  }
  sg.setAttribute("position", new THREE.Float32BufferAttribute(pts, 3));
  scene.add(new THREE.Points(sg, new THREE.PointsMaterial({ color: 0x9fb4d9, size: 0.35 })));

  // earth
  const earth = new THREE.Mesh(new THREE.SphereGeometry(30, 64, 48),
    new THREE.MeshStandardMaterial({ color: 0x1d4ed8, roughness: 0.9, emissive: 0x061a3a }));
  earth.position.set(0, -38, 0); scene.add(earth);
  const atm = new THREE.Mesh(new THREE.SphereGeometry(30.6, 64, 48),
    new THREE.MeshBasicMaterial({ color: 0x60a5fa, transparent: true, opacity: 0.12 }));
  atm.position.copy(earth.position); scene.add(atm);
  const land = new THREE.Group(); earth.add(land);
  for (let i = 0; i < 40; i++) {
    const m = new THREE.Mesh(new THREE.SphereGeometry(30.05, 12, 8, Math.random() * 6, 0.25 + Math.random() * 0.5, Math.random() * 3, 0.2 + Math.random() * 0.4),
      new THREE.MeshStandardMaterial({ color: 0x166534, roughness: 1 }));
    land.add(m);
  }

  // lights
  const amb = new THREE.AmbientLight(0x8899bb, 0.35); scene.add(amb);
  const sun = new THREE.DirectionalLight(0xffffff, 2.2); sun.position.set(-8, 6, 4); scene.add(sun);

  // satellite
  const sat = new THREE.Group(); scene.add(sat);
  const mat = (c, e = 0x000000) => new THREE.MeshStandardMaterial({ color: c, metalness: 0.6, roughness: 0.35, emissive: e });
  const body = new THREE.Mesh(new THREE.BoxGeometry(0.9, 1.3, 0.9), mat(0xb8c2d6)); sat.add(body);
  const foil = new THREE.Mesh(new THREE.BoxGeometry(0.92, 0.5, 0.92), mat(0xd4a017)); foil.position.y = -0.35; sat.add(foil);
  const ptex = panelTexture();
  const panels = [];
  [-1, 1].forEach(s => {
    const arm = new THREE.Mesh(new THREE.CylinderGeometry(0.03, 0.03, 0.5), mat(0x888888));
    arm.rotation.z = Math.PI / 2; arm.position.set(s * 0.7, 0.1, 0); sat.add(arm);
    const p = new THREE.Mesh(new THREE.BoxGeometry(1.8, 0.03, 0.85),
      new THREE.MeshStandardMaterial({ map: ptex, metalness: 0.3, roughness: 0.4, emissive: 0x000000 }));
    p.position.set(s * 1.85, 0.1, 0); sat.add(p); panels.push(p);
  });
  const dish = new THREE.Mesh(new THREE.ConeGeometry(0.32, 0.22, 32, 1, true), mat(0xe5e7eb));
  dish.material.side = THREE.DoubleSide; dish.position.set(0, -0.95, 0.15); dish.rotation.x = Math.PI; sat.add(dish);
  const feed = new THREE.Mesh(new THREE.CylinderGeometry(0.02, 0.02, 0.3), mat(0x999999)); feed.position.set(0, -1.05, 0.15); sat.add(feed);
  const lens = new THREE.Mesh(new THREE.CylinderGeometry(0.2, 0.24, 0.35, 32), mat(0x1f2937)); lens.position.set(0, 0.82, 0); sat.add(lens);
  const ring = new THREE.Mesh(new THREE.TorusGeometry(1.0, 0.015, 8, 64),
    new THREE.MeshBasicMaterial({ color: 0x22c55e, transparent: true, opacity: 0.6 }));
  ring.rotation.x = Math.PI / 2; sat.add(ring);
  // downlink beam
  const beam = new THREE.Mesh(new THREE.ConeGeometry(0.9, 6, 24, 1, true),
    new THREE.MeshBasicMaterial({ color: 0x38bdf8, transparent: true, opacity: 0.08, side: THREE.DoubleSide }));
  beam.position.set(0, -4.1, 0.15); sat.add(beam);

  const parts = { thermal: body, power: panels, comms: dish, payload: lens, adcs: ring };
  const anchors = {
    thermal: new THREE.Vector3(0.5, 0.2, 0.5), power: new THREE.Vector3(2.6, 0.15, 0),
    comms: new THREE.Vector3(0, -1.1, 0.4), payload: new THREE.Vector3(0, 1.05, 0), adcs: new THREE.Vector3(-1.0, 0, 0.2),
  };
  const labels = {};
  Object.keys(anchors).forEach(k => {
    const el = document.createElement("div"); el.className = "twin-label"; container.appendChild(el); labels[k] = el;
  });

  let st = null, t0 = performance.now();
  function resize() {
    const w = container.clientWidth, h = container.clientHeight;
    renderer.setSize(w, h); camera.aspect = w / Math.max(1, h); camera.updateProjectionMatrix();
  }
  new ResizeObserver(resize).observe(container); resize();

  function animate() {
    requestAnimationFrame(animate);
    const time = (performance.now() - t0) / 1000;
    if (st) {
      const err = st.att || 0.4;
      const wob = THREE.MathUtils.degToRad(err) * 3;
      sat.rotation.set(Math.sin(time * 0.9) * wob, time * 0.05 + Math.sin(time * 0.6) * wob, Math.cos(time * 0.7) * wob);
      earth.rotation.y = (st.phase || 0) * Math.PI * 2;
      const target = st.eclipse ? 0.08 : 2.2;
      sun.intensity += (target - sun.intensity) * 0.05;
      amb.intensity = st.eclipse ? 0.18 : 0.35;
      beam.visible = !!st.link;
      beam.material.opacity = st.link ? 0.05 + 0.05 * (0.5 + 0.5 * Math.sin(time * 4)) : 0;
      const pulse = 0.5 + 0.5 * Math.sin(time * 5);
      Object.entries(parts).forEach(([k, obj]) => {
        const s = (st.subs[k] || {}).status || "nominal";
        const col = new THREE.Color(STATUS_COLOR[s]);
        const amt = s === "nominal" ? 0.0 : s === "warning" ? 0.35 : 0.35 + 0.45 * pulse;
        (Array.isArray(obj) ? obj : [obj]).forEach(o => {
          if (o.material.emissive) o.material.emissive.copy(col).multiplyScalar(amt);
          else o.material.color.copy(col);
        });
      });
      ring.material.color.set(STATUS_COLOR[(st.subs.adcs || {}).status || "nominal"]);
      const w = container.clientWidth, h = container.clientHeight;
      Object.entries(anchors).forEach(([k, a]) => {
        const p = a.clone().applyMatrix4(sat.matrixWorld).project(camera);
        const el = labels[k], sub = st.subs[k] || { label: k, risk: 0, status: "nominal" };
        el.style.left = ((p.x + 1) / 2 * w) + "px"; el.style.top = ((1 - p.y) / 2 * h) + "px";
        el.className = "twin-label " + sub.status;
        el.innerHTML = `<b>${sub.label}</b><span>risk ${Math.round(sub.risk)}</span>`;
      });
    }
    controls.update();
    renderer.render(scene, camera);
  }
  animate();
  return { update(s) { st = s; } };
}
