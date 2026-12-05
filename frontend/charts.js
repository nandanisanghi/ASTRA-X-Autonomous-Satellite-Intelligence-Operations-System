// Minimal, dependency-free canvas charts for ASTRA-X mission control.

const DPR = () => window.devicePixelRatio || 1;

function niceStep(range, target = 5) {
  const raw = range / target;
  const mag = Math.pow(10, Math.floor(Math.log10(raw)));
  const n = raw / mag;
  return (n < 1.5 ? 1 : n < 3 ? 2 : n < 7 ? 5 : 10) * mag;
}

export class LineChart {
  constructor(canvas, opts = {}) {
    this.c = canvas;
    this.ctx = canvas.getContext("2d");
    this.o = Object.assign({ pad: [10, 12, 22, 44], hlines: [], legend: true, unit: "", digits: 1 }, opts);
    this.last = null;
    new ResizeObserver(() => this.last && this.draw(...this.last)).observe(canvas);
  }

  draw(series, bands = [], xr = null, vlines = []) {
    this.last = [series, bands, xr, vlines];
    const c = this.c, ctx = this.ctx, d = DPR();
    const W = c.clientWidth, H = c.clientHeight;
    if (!W || !H) return;
    if (c.width !== Math.round(W * d) || c.height !== Math.round(H * d)) {
      c.width = Math.round(W * d); c.height = Math.round(H * d);
    }
    ctx.setTransform(d, 0, 0, d, 0, 0);
    ctx.clearRect(0, 0, W, H);
    const [pt, pr, pb, pl] = this.o.pad;
    // ranges
    let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
    const eat = (x, y) => { if (y == null || !isFinite(y)) return; x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y); };
    series.forEach(s => s.data.forEach(p => eat(p[0], p[1])));
    bands.forEach(b => b.data.forEach(p => { eat(p[0], p[1]); eat(p[0], p[2]); }));
    (this.o.hlines || []).forEach(h => { if (h.include) { y0 = Math.min(y0, h.y); y1 = Math.max(y1, h.y); } });
    if (xr) { x0 = xr[0]; x1 = xr[1]; }
    if (!isFinite(y0)) { y0 = 0; y1 = 1; }
    if (this.o.yMin != null) y0 = Math.min(y0, this.o.yMin);
    if (this.o.yMax != null) y1 = Math.max(y1, this.o.yMax);
    if (this.o.yFixed) [y0, y1] = this.o.yFixed;
    if (y1 - y0 < (this.o.minSpan || 1e-6)) { const m = (y0 + y1) / 2, h = (this.o.minSpan || 1) / 2; y0 = m - h; y1 = m + h; }
    const padY = (y1 - y0) * 0.08; y0 -= padY; y1 += padY;
    if (!isFinite(x0) || x1 <= x0) { x0 = 0; x1 = 1; }
    const X = x => pl + (x - x0) / (x1 - x0) * (W - pl - pr);
    const Y = y => pt + (1 - (y - y0) / (y1 - y0)) * (H - pt - pb);

    // grid
    ctx.font = "10px ui-monospace, Consolas, monospace";
    ctx.strokeStyle = "rgba(140,160,200,0.10)"; ctx.fillStyle = "#6f7d98"; ctx.lineWidth = 1;
    const ys = niceStep(y1 - y0, 4);
    for (let v = Math.ceil(y0 / ys) * ys; v <= y1; v += ys) {
      ctx.beginPath(); ctx.moveTo(pl, Y(v)); ctx.lineTo(W - pr, Y(v)); ctx.stroke();
      ctx.textAlign = "right"; ctx.fillText(+v.toFixed(Math.max(0, -Math.floor(Math.log10(ys)))) + "", pl - 5, Y(v) + 3);
    }
    const xs = niceStep(x1 - x0, this.o.xTicks || 6);
    ctx.textAlign = "center";
    for (let v = Math.ceil(x0 / xs) * xs; v <= x1; v += xs) {
      ctx.beginPath(); ctx.moveTo(X(v), pt); ctx.lineTo(X(v), H - pb); ctx.stroke();
      ctx.fillText(this.o.xfmt ? this.o.xfmt(v) : Math.round(v) + "s", X(v), H - 7);
    }
    // shaded regions (e.g. eclipse)
    (this.o.regions ? this.o.regions() : []).forEach(r => {
      const a = Math.max(r[0], x0), b = Math.min(r[1], x1);
      if (b > a) { ctx.fillStyle = r[2] || "rgba(120,130,170,0.08)"; ctx.fillRect(X(a), pt, X(b) - X(a), H - pt - pb); }
    });
    // bands
    bands.forEach(b => {
      if (!b.data.length) return;
      ctx.beginPath();
      b.data.forEach((p, i) => i ? ctx.lineTo(X(p[0]), Y(p[2])) : ctx.moveTo(X(p[0]), Y(p[2])));
      [...b.data].reverse().forEach(p => ctx.lineTo(X(p[0]), Y(p[1])));
      ctx.closePath(); ctx.fillStyle = b.color; ctx.fill();
    });
    // limit lines
    (this.o.hlines || []).forEach(h => {
      if (h.y < y0 || h.y > y1) return;
      ctx.setLineDash([4, 4]); ctx.strokeStyle = h.color; ctx.beginPath();
      ctx.moveTo(pl, Y(h.y)); ctx.lineTo(W - pr, Y(h.y)); ctx.stroke(); ctx.setLineDash([]);
      ctx.fillStyle = h.color; ctx.textAlign = "right"; ctx.fillText(h.label || "", W - pr - 2, Y(h.y) - 3);
    });
    vlines.forEach(v => {
      if (v.x < x0 || v.x > x1) return;
      ctx.strokeStyle = v.color || "rgba(200,210,230,0.4)"; ctx.setLineDash([2, 3]);
      ctx.beginPath(); ctx.moveTo(X(v.x), pt); ctx.lineTo(X(v.x), H - pb); ctx.stroke(); ctx.setLineDash([]);
      if (v.label) { ctx.fillStyle = v.color || "#9aa"; ctx.textAlign = "left"; ctx.fillText(v.label, X(v.x) + 3, pt + 10); }
    });
    // series
    series.forEach(s => {
      ctx.strokeStyle = s.color; ctx.lineWidth = s.width || 1.6; ctx.setLineDash(s.dash || []);
      ctx.beginPath(); let started = false;
      s.data.forEach(p => {
        if (p[1] == null || !isFinite(p[1]) || p[0] < x0 - 1e-9) { started = false; return; }
        const x = X(p[0]), y = Y(p[1]);
        started ? ctx.lineTo(x, y) : ctx.moveTo(x, y); started = true;
      });
      ctx.stroke(); ctx.setLineDash([]);
    });
    // legend
    if (this.o.legend) {
      let lx = pl + 6; ctx.textAlign = "left"; ctx.font = "10.5px system-ui, Segoe UI, sans-serif";
      series.filter(s => s.name).forEach(s => {
        ctx.fillStyle = s.color; ctx.fillRect(lx, pt + 3, 10, 3);
        ctx.fillStyle = "#aab6cc"; ctx.fillText(s.name, lx + 14, pt + 8);
        lx += ctx.measureText(s.name).width + 28;
      });
    }
  }
}

export function drawGauge(canvas, value, color, label) {
  const d = DPR(), W = canvas.clientWidth, H = canvas.clientHeight;
  canvas.width = W * d; canvas.height = H * d;
  const ctx = canvas.getContext("2d"); ctx.setTransform(d, 0, 0, d, 0, 0);
  const cx = W / 2, cy = H * 0.62, r = Math.min(W, H * 1.4) * 0.40;
  const a0 = Math.PI * 0.8, a1 = Math.PI * 2.2;
  ctx.lineCap = "round"; ctx.lineWidth = 12;
  ctx.strokeStyle = "rgba(140,160,200,0.15)"; ctx.beginPath(); ctx.arc(cx, cy, r, a0, a1); ctx.stroke();
  ctx.strokeStyle = color; ctx.beginPath(); ctx.arc(cx, cy, r, a0, a0 + (a1 - a0) * Math.max(0, Math.min(1, value / 100))); ctx.stroke();
  ctx.fillStyle = "#e8eefb"; ctx.textAlign = "center"; ctx.font = "600 34px system-ui, Segoe UI, sans-serif";
  ctx.fillText(Math.round(value), cx, cy + 8);
  ctx.fillStyle = "#7f8ca6"; ctx.font = "11px system-ui, Segoe UI, sans-serif"; ctx.fillText(label, cx, cy + 28);
}

export function drawOrbit(canvas, phase, eclipseStart, elevation, visible) {
  const d = DPR(), W = canvas.clientWidth, H = canvas.clientHeight;
  canvas.width = W * d; canvas.height = H * d;
  const ctx = canvas.getContext("2d"); ctx.setTransform(d, 0, 0, d, 0, 0);
  const cx = W / 2, cy = H / 2, R = Math.min(W, H) * 0.38, re = R * 0.45;
  // sun direction: left. eclipse arc on the right (shadow side)
  const ang = p => -Math.PI / 2 + p * Math.PI * 2;
  ctx.lineWidth = 6;
  ctx.strokeStyle = "rgba(250,204,21,0.35)"; ctx.beginPath(); ctx.arc(cx, cy, R, ang(0), ang(eclipseStart)); ctx.stroke();
  ctx.strokeStyle = "rgba(100,116,160,0.45)"; ctx.beginPath(); ctx.arc(cx, cy, R, ang(eclipseStart), ang(1)); ctx.stroke();
  const g = ctx.createRadialGradient(cx - re * 0.3, cy - re * 0.3, re * 0.2, cx, cy, re);
  g.addColorStop(0, "#3b82f6"); g.addColorStop(1, "#0b2a5b");
  ctx.fillStyle = g; ctx.beginPath(); ctx.arc(cx, cy, re, 0, Math.PI * 2); ctx.fill();
  const a = ang(phase), sx = cx + Math.cos(a) * R, sy = cy + Math.sin(a) * R;
  if (visible) {
    ctx.strokeStyle = "rgba(56,189,248,0.7)"; ctx.lineWidth = 1.2; ctx.setLineDash([3, 3]);
    ctx.beginPath(); ctx.moveTo(sx, sy); ctx.lineTo(cx + Math.cos(a) * re, cy + Math.sin(a) * re); ctx.stroke(); ctx.setLineDash([]);
  }
  ctx.fillStyle = "#e2e8f0"; ctx.beginPath(); ctx.arc(sx, sy, 5, 0, Math.PI * 2); ctx.fill();
  ctx.fillStyle = "#7f8ca6"; ctx.font = "10px system-ui"; ctx.textAlign = "center";
  ctx.fillText("sunlit", cx, cy - R - 10 < 8 ? 10 : cy - R - 8);
}
