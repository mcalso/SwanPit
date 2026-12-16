/**
 * SwanPit Studio High-DPI Canvas Renderers
 *  1. KlineChart: Endogenous OHLCV candlesticks with clean timeframe re-bucketing,
 *     volume histogram, continuous mark-price overlay, and Wire/Liq/Guardrail markers.
 *  2. DepthHeatmapChart: Scrolling L2 liquidity depth intensity heatmap.
 */

export class KlineChart {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.tfSec = 1;
    this.maxCandles = 120;
    this.maxRawTrades = 6000;
    this.maxRawMarks = 3000;
    this.reset();
  }

  reset() {
    this.baseTsNs = null;
    this.rawTrades = [];
    this.rawMarks = [];
    this.rawMarkers = [];
    this.candles = [];
    this.markPoints = [];
    this.markers = [];
    this.lastPrice = 10000;
    this._dirty = true;
  }

  setTimeframe(tfSec) {
    const next = Number(tfSec) || 1;
    if (next === this.tfSec) return;
    this.tfSec = next;
    this._rebuildFromRaw();
  }

  _relBucket(simTsNs) {
    if (this.baseTsNs === null) this.baseTsNs = simTsNs || 0;
    const rel = Math.max(0, (simTsNs || 0) - this.baseTsNs);
    return Math.floor(rel / (this.tfSec * 1e9));
  }

  _rebuildFromRaw() {
    this.candles = [];
    this.markPoints = [];
    this.markers = [];

    for (const t of this.rawTrades) {
      this._applyTradeToCandles(t);
    }
    for (const m of this.rawMarks) {
      this._applyMarkToPoints(m.sim_ts_ns, m.price);
    }
    for (const mk of this.rawMarkers) {
      this.markers.push({
        bucket: this._relBucket(mk.sim_ts_ns),
        kind: mk.kind,
        price: mk.price,
        label: mk.label,
      });
    }
    this._dirty = true;
  }

  _applyTradeToCandles(trade) {
    const px = Number(trade.price);
    const qty = Number(trade.qty);
    if (!Number.isFinite(px) || px <= 0) return;
    this.lastPrice = px;
    const b = this._relBucket(trade.sim_ts_ns);

    let last = this.candles[this.candles.length - 1];
    if (!last || last.bucket < b) {
      // Standard exchange OHLC continuity: open connects smoothly from prior close
      const openPx = last ? last.close : px;
      last = {
        bucket: b,
        open: openPx,
        high: Math.max(openPx, px),
        low: Math.min(openPx, px),
        close: px,
        vol: qty,
        buyVol: trade.side === "buy" ? qty : 0,
      };
      this.candles.push(last);
      if (this.candles.length > this.maxCandles) {
        this.candles.shift();
      }
    } else if (last.bucket === b) {
      if (px > last.high) last.high = px;
      if (px < last.low) last.low = px;
      last.close = px;
      last.vol += qty;
      if (trade.side === "buy") last.buyVol += qty;
    }
  }

  _applyMarkToPoints(simTsNs, markPrice) {
    if (!Number.isFinite(markPrice) || markPrice <= 0) return;
    const b = this._relBucket(simTsNs);
    if (this.candles.length === 0) {
      this.candles.push({
        bucket: b,
        open: markPrice,
        high: markPrice,
        low: markPrice,
        close: markPrice,
        vol: 0,
        buyVol: 0,
      });
    }
    const lastPt = this.markPoints[this.markPoints.length - 1];
    if (lastPt && lastPt.bucket === b) {
      lastPt.price = markPrice;
    } else if (!lastPt || lastPt.bucket < b) {
      this.markPoints.push({ bucket: b, price: markPrice });
      if (this.markPoints.length > this.maxCandles) this.markPoints.shift();
    }
  }

  onTrade(trade) {
    const px = Number(trade.price);
    if (!Number.isFinite(px) || px <= 0) return;
    if (this.baseTsNs === null && trade.sim_ts_ns) this.baseTsNs = trade.sim_ts_ns;
    const rec = {
      sim_ts_ns: trade.sim_ts_ns || 0,
      price: px,
      qty: Number(trade.qty) || 0,
      side: trade.side,
    };
    this.rawTrades.push(rec);
    if (this.rawTrades.length > this.maxRawTrades) this.rawTrades.shift();
    this._applyTradeToCandles(rec);
    this._dirty = true;
  }

  onMarkPrice(simTsNs, markPrice) {
    const px = Number(markPrice);
    if (!Number.isFinite(px) || px <= 0) return;
    if (this.baseTsNs === null && simTsNs) this.baseTsNs = simTsNs;
    const ts = simTsNs || 0;
    const prev = this.rawMarks[this.rawMarks.length - 1];
    if (!prev || ts - prev.sim_ts_ns >= 200e6 || Math.abs(px - prev.price) >= 0.05) {
      this.rawMarks.push({ sim_ts_ns: ts, price: px });
      if (this.rawMarks.length > this.maxRawMarks) this.rawMarks.shift();
    }
    this._applyMarkToPoints(ts, px);
    this._dirty = true;
  }

  addMarker(simTsNs, kind, price, label = "") {
    const ts = simTsNs || 0;
    const px = price || this.lastPrice;
    this.rawMarkers.push({ sim_ts_ns: ts, kind, price: px, label });
    if (this.rawMarkers.length > 100) this.rawMarkers.shift();
    this.markers.push({ bucket: this._relBucket(ts), kind, price: px, label });
    if (this.markers.length > 100) this.markers.shift();
    this._dirty = true;
  }

  latestCandle() {
    return this.candles.length ? this.candles[this.candles.length - 1] : null;
  }

  render(force = false) {
    if (!force && !this._dirty) return;
    const rect = this.canvas.getBoundingClientRect();
    if (rect.width < 10 || rect.height < 10) return;

    const dpr = window.devicePixelRatio || 1;
    const w = Math.round(rect.width * dpr);
    const h = Math.round(rect.height * dpr);
    if (this.canvas.width !== w || this.canvas.height !== h) {
      this.canvas.width = w;
      this.canvas.height = h;
    }

    const ctx = this.ctx;
    ctx.save();
    ctx.scale(dpr, dpr);
    const W = rect.width;
    const H = rect.height;

    ctx.fillStyle = "#060a10";
    ctx.fillRect(0, 0, W, H);

    const padR = 66;
    const padT = 12;
    const padB = 20;
    const plotW = Math.max(40, W - padR);
    const volH = Math.max(26, (H - padT - padB) * 0.2);
    const priceH = Math.max(40, H - padT - padB - volH - 6);

    const candles = this.candles;
    if (candles.length === 0) {
      ctx.fillStyle = "#475569";
      ctx.font = "11px JetBrains Mono, monospace";
      ctx.fillText("Waiting for endogenous fills from swanpit-exchange...", 16, H / 2);
      ctx.restore();
      this._dirty = false;
      return;
    }

    // Price domain with minimum sensible zoom span so tight bid-ask noise doesn't look stretched
    let minP = Infinity;
    let maxP = -Infinity;
    let maxVol = 1e-6;
    for (const c of candles) {
      if (c.low < minP) minP = c.low;
      if (c.high > maxP) maxP = c.high;
      if (c.vol > maxVol) maxVol = c.vol;
    }
    const minBucket = candles[0].bucket;
    for (const mp of this.markPoints) {
      if (mp.bucket < minBucket) continue;
      if (mp.price < minP) minP = mp.price;
      if (mp.price > maxP) maxP = mp.price;
    }
    const midDomain = (minP + maxP) * 0.5;
    const rawSpan = maxP - minP;
    const minSpan = Math.max(15.0, midDomain * 0.002); // >= $20 minimum vertical span at $10k
    if (rawSpan < minSpan) {
      minP = midDomain - minSpan * 0.5;
      maxP = midDomain + minSpan * 0.5;
    } else {
      minP -= rawSpan * 0.12;
      maxP += rawSpan * 0.12;
    }

    const yOf = (p) => padT + ((maxP - p) / (maxP - minP)) * priceH;

    // Horizontal gridlines & right price axis
    ctx.strokeStyle = "rgba(30, 42, 59, 0.55)";
    ctx.lineWidth = 1;
    ctx.font = "10px JetBrains Mono, monospace";
    ctx.fillStyle = "#7e8fa8";
    const gridSteps = 5;
    for (let i = 0; i <= gridSteps; i++) {
      const y = padT + (priceH * i) / gridSteps;
      const p = maxP - ((maxP - minP) * i) / gridSteps;
      ctx.beginPath();
      ctx.moveTo(0, Math.round(y) + 0.5);
      ctx.lineTo(plotW, Math.round(y) + 0.5);
      ctx.stroke();
      ctx.fillText(`$${p.toFixed(1)}`, plotW + 5, y + 3);
    }

    // Volume separator line
    const volTop = padT + priceH + 6;
    ctx.strokeStyle = "rgba(30, 42, 59, 0.8)";
    ctx.beginPath();
    ctx.moveTo(0, volTop);
    ctx.lineTo(W, volTop);
    ctx.stroke();

    const slotW = Math.max(5, Math.min(20, (plotW - 20) / Math.max(20, candles.length)));
    const candleW = Math.max(3, Math.floor(slotW * 0.62));
    const startX = Math.max(8, plotW - candles.length * slotW - 8);

    const bucketToX = new Map();

    // Draw candles & volume bars
    for (let i = 0; i < candles.length; i++) {
      const c = candles[i];
      const cx = startX + i * slotW + slotW * 0.5;
      bucketToX.set(c.bucket, cx);

      const isUp = c.close >= c.open;
      const color = isUp ? "#10b981" : "#f43f5e";

      // Wick
      ctx.strokeStyle = color;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(Math.round(cx) + 0.5, yOf(c.high));
      ctx.lineTo(Math.round(cx) + 0.5, yOf(c.low));
      ctx.stroke();

      // Body
      const yOpen = yOf(c.open);
      const yClose = yOf(c.close);
      const bodyTop = Math.min(yOpen, yClose);
      const bodyH = Math.max(1.5, Math.abs(yClose - yOpen));
      ctx.fillStyle = color;
      ctx.fillRect(cx - candleW * 0.5, bodyTop, candleW, bodyH);

      // Volume histogram
      if (c.vol > 0) {
        const vh = (c.vol / maxVol) * (volH - 4);
        ctx.fillStyle = isUp ? "rgba(16, 185, 129, 0.42)" : "rgba(244, 63, 94, 0.45)";
        ctx.fillRect(cx - candleW * 0.5, volTop + volH - vh, candleW, vh);
      }
    }

    // Monotonic Mark Price overlay trace (strictly sorted by bucket!)
    if (this.markPoints.length > 1) {
      ctx.strokeStyle = "#38bdf8";
      ctx.lineWidth = 1.4;
      ctx.beginPath();
      let started = false;
      for (const mp of this.markPoints) {
        const x = bucketToX.get(mp.bucket);
        if (x === undefined) continue;
        const y = yOf(mp.price);
        if (!started) {
          ctx.moveTo(x, y);
          started = true;
        } else {
          ctx.lineTo(x, y);
        }
      }
      ctx.stroke();
    }

    // Overlay Shock / Liquidation / Guardrail Markers
    for (const m of this.markers) {
      const x = bucketToX.get(m.bucket);
      if (x === undefined) continue;
      if (m.kind === "shock") {
        ctx.save();
        ctx.strokeStyle = "rgba(56, 189, 248, 0.78)";
        ctx.setLineDash([4, 3]);
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        ctx.moveTo(x, padT);
        ctx.lineTo(x, padT + priceH);
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.fillStyle = "#38bdf8";
        ctx.font = "bold 9px JetBrains Mono, monospace";
        ctx.fillText("WIRE", x + 3, padT + 10);
        ctx.restore();
      } else if (m.kind === "liquidation") {
        const y = Math.min(padT + priceH - 6, Math.max(padT + 8, yOf(m.price)));
        ctx.fillStyle = "#f43f5e";
        ctx.beginPath();
        ctx.moveTo(x, y + 6);
        ctx.lineTo(x - 5, y - 4);
        ctx.lineTo(x + 5, y - 4);
        ctx.closePath();
        ctx.fill();
      } else if (m.kind === "guardrail") {
        const y = Math.min(padT + priceH - 6, Math.max(padT + 8, yOf(m.price)));
        ctx.fillStyle = "#f59e0b";
        ctx.beginPath();
        ctx.moveTo(x, y - 5);
        ctx.lineTo(x + 4, y);
        ctx.lineTo(x, y + 5);
        ctx.lineTo(x - 4, y);
        ctx.closePath();
        ctx.fill();
      }
    }

    // Current price dashed line & pill
    const lastC = candles[candles.length - 1];
    const yNow = yOf(lastC.close);
    ctx.strokeStyle = "rgba(226, 232, 240, 0.35)";
    ctx.setLineDash([2, 3]);
    ctx.beginPath();
    ctx.moveTo(0, yNow);
    ctx.lineTo(plotW, yNow);
    ctx.stroke();
    ctx.setLineDash([]);

    ctx.fillStyle = lastC.close >= lastC.open ? "#10b981" : "#f43f5e";
    ctx.fillRect(plotW + 2, yNow - 8, padR - 4, 16);
    ctx.fillStyle = "#041014";
    ctx.font = "bold 10px JetBrains Mono, monospace";
    ctx.fillText(lastC.close.toFixed(1), plotW + 5, yNow + 3);

    // Bottom relative sim-time ticks
    ctx.fillStyle = "#64748b";
    ctx.font = "9px JetBrains Mono, monospace";
    const stepIdx = Math.max(1, Math.floor(candles.length / 6));
    for (let i = 0; i < candles.length; i += stepIdx) {
      const c = candles[i];
      const cx = startX + i * slotW;
      const secs = (c.bucket * this.tfSec).toFixed(this.tfSec < 1 ? 1 : 0);
      ctx.fillText(`${secs}s`, cx, H - 5);
    }

    ctx.restore();
    this._dirty = false;
  }
}

export class DepthHeatmapChart {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.columns = [];
    this.maxCols = 160;
    this._dirty = true;
  }

  reset() {
    this.columns = [];
    this._dirty = true;
  }

  onBookSnapshot(snap) {
    if (!snap || !snap.mid_price) return;
    this.columns.push({
      mid: snap.mid_price,
      evap: snap.liq_evap_pct || 0,
      bids: (snap.bids || []).slice(0, 10),
      asks: (snap.asks || []).slice(0, 10),
    });
    if (this.columns.length > this.maxCols) {
      this.columns.shift();
    }
    this._dirty = true;
  }

  render(force = false) {
    if (!force && !this._dirty) return;
    const rect = this.canvas.getBoundingClientRect();
    if (rect.width < 10 || rect.height < 10) return;

    const dpr = window.devicePixelRatio || 1;
    const w = Math.round(rect.width * dpr);
    const h = Math.round(rect.height * dpr);
    if (this.canvas.width !== w || this.canvas.height !== h) {
      this.canvas.width = w;
      this.canvas.height = h;
    }

    const ctx = this.ctx;
    ctx.save();
    ctx.scale(dpr, dpr);
    const W = rect.width;
    const H = rect.height;

    ctx.fillStyle = "#060a10";
    ctx.fillRect(0, 0, W, H);

    const cols = this.columns;
    if (cols.length === 0) {
      ctx.fillStyle = "#475569";
      ctx.font = "10px JetBrains Mono, monospace";
      ctx.fillText("L2 liquidity heatmap awaits snapshots...", 14, H / 2);
      ctx.restore();
      this._dirty = false;
      return;
    }

    const padR = 66;
    const plotW = Math.max(40, W - padR);

    let minP = Infinity;
    let maxP = -Infinity;
    let maxQty = 1;
    for (const col of cols) {
      if (col.mid < minP) minP = col.mid;
      if (col.mid > maxP) maxP = col.mid;
      for (const [p, q] of col.bids) {
        if (p < minP) minP = p;
        if (q > maxQty) maxQty = q;
      }
      for (const [p, q] of col.asks) {
        if (p > maxP) maxP = p;
        if (q > maxQty) maxQty = q;
      }
    }
    const span = Math.max(maxP - minP, Math.max(20.0, minP * 0.0025));
    const center = (minP + maxP) * 0.5;
    minP = center - span * 0.56;
    maxP = center + span * 0.56;

    const yOf = (p) => 4 + ((maxP - p) / (maxP - minP)) * (H - 8);
    const colW = plotW / this.maxCols;
    const startIdx = this.maxCols - cols.length;
    const cellH = Math.max(2.0, (H - 8) / 28);

    for (let i = 0; i < cols.length; i++) {
      const col = cols[i];
      const x = (startIdx + i) * colW;
      for (const [p, q] of col.bids) {
        const intensity = Math.min(0.68, Math.sqrt(q / maxQty) * 0.65);
        ctx.fillStyle = `rgba(16, 185, 129, ${intensity.toFixed(3)})`;
        ctx.fillRect(x, yOf(p) - cellH * 0.5, colW + 0.6, cellH);
      }
      for (const [p, q] of col.asks) {
        const intensity = Math.min(0.68, Math.sqrt(q / maxQty) * 0.65);
        ctx.fillStyle = `rgba(244, 63, 94, ${intensity.toFixed(3)})`;
        ctx.fillRect(x, yOf(p) - cellH * 0.5, colW + 0.6, cellH);
      }
    }

    // Mid-price trace over heatmap
    ctx.strokeStyle = "rgba(226, 232, 240, 0.9)";
    ctx.lineWidth = 1.3;
    ctx.beginPath();
    for (let i = 0; i < cols.length; i++) {
      const x = (startIdx + i + 0.5) * colW;
      const y = yOf(cols[i].mid);
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    }
    ctx.stroke();

    // Right price labels
    ctx.fillStyle = "#7e8fa8";
    ctx.font = "9.5px JetBrains Mono, monospace";
    ctx.fillText(`$${maxP.toFixed(0)}`, plotW + 5, 12);
    ctx.fillText(`$${((maxP + minP) / 2).toFixed(0)}`, plotW + 5, H / 2 + 3);
    ctx.fillText(`$${minP.toFixed(0)}`, plotW + 5, H - 5);

    ctx.restore();
    this._dirty = false;
  }
}
