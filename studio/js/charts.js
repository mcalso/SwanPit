/**
 * SwanPit Studio High-DPI Canvas Renderers
 *  1. KlineChart: Strict uniform-time OHLCV candlesticks (exact tfSec per candle,
 *     full historical re-aggregation on timeframe switch, interactive hover crosshair).
 *  2. CumulativeDepthChart: Classic intuitive Bid (emerald) vs Ask (crimson) cumulative
 *     order-book depth mountain centered on Mid Price, with hover tooltip & evap alert.
 *  3. DepthHeatmapChart: Optional time x price L2 depth heatmap view.
 */

function fmtTimeSec(totalSec) {
  const s = Math.max(0, totalSec);
  const mins = Math.floor(s / 60);
  const rem = s - mins * 60;
  const remStr = rem % 1 === 0 ? String(Math.floor(rem)).padStart(2, "0") : rem.toFixed(1).padStart(4, "0");
  return `${String(mins).padStart(2, "0")}:${remStr}`;
}

export class KlineChart {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.tfSec = 1;
    this.maxCandles = 1200;
    this.maxRawTrades = 30000;
    this.maxRawMarks = 12000;

    // Interactive viewport state (TradingView-style zoom & pan)
    this.barSpacing = 12;      // px per candle [3.5 .. 46]
    this.autoZoom = true;      // auto-fit spacing until user zooms manually
    this.rightOffsetBars = 0;  // 0 = pinned to live latest candle; >0 = panned left into history
    this.yScaleMult = 1.0;     // 1.0 = auto-fit Y to visible bars; drag right axis to stretch/compress
    this.hoverX = null;
    this.hoverY = null;
    this._dragMode = null;     // null | 'pan' | 'yscale'
    this._dragStartX = 0;
    this._dragStartY = 0;
    this._dragStartOffset = 0;
    this._dragStartYScale = 1.0;
    this._padR = 66;
    this._onViewChange = null;

    this.reset();
    this._bindMouse();
  }

  onViewChange(cb) {
    this._onViewChange = cb;
  }

  _notifyViewChange() {
    if (this._onViewChange) {
      this._onViewChange({
        isLiveEdge: this.rightOffsetBars < 0.5,
        isCustomZoom: !this.autoZoom || Math.abs(this.yScaleMult - 1.0) > 0.02 || this.rightOffsetBars >= 0.5,
        barSpacing: this.barSpacing,
      });
    }
  }

  zoomBy(factor, anchorRatio = 0.85) {
    const rect = this.canvas.getBoundingClientRect();
    const plotW = Math.max(40, rect.width - this._padR);
    const oldSpacing = this.barSpacing;
    // Prevent zooming out far past available history into a huge empty left void
    const fitAllSpacing = (plotW - 20) / Math.max(20, this.candles.length);
    const minSpacing = factor < 1 ? Math.min(oldSpacing, Math.max(3.5, Math.min(10, fitAllSpacing))) : 3.5;
    const nextSpacing = Math.max(minSpacing, Math.min(46, oldSpacing * factor));
    if (Math.abs(nextSpacing - oldSpacing) < 0.01) return;

    this.autoZoom = false;
    // Keep candle under anchorRatio (e.g. cursor X) anchored while zooming
    const barsFromRight = ((1 - anchorRatio) * plotW) / oldSpacing;
    const newBarsFromRight = ((1 - anchorRatio) * plotW) / nextSpacing;
    if (this.rightOffsetBars > 0 || anchorRatio < 0.92) {
      const maxOffset = Math.max(0, this.candles.length - 5);
      this.rightOffsetBars = Math.max(0, Math.min(maxOffset, this.rightOffsetBars + (barsFromRight - newBarsFromRight)));
    }
    this.barSpacing = nextSpacing;
    this._dirty = true;
    this._notifyViewChange();
  }

  resetView() {
    this.autoZoom = true;
    this.rightOffsetBars = 0;
    this.yScaleMult = 1.0;
    this._dirty = true;
    this._notifyViewChange();
  }

  jumpToLive() {
    this.rightOffsetBars = 0;
    this._dirty = true;
    this._notifyViewChange();
  }

  _bindMouse() {
    this.canvas.style.cursor = "crosshair";

    this.canvas.addEventListener(
      "wheel",
      (e) => {
        e.preventDefault();
        const r = this.canvas.getBoundingClientRect();
        const mx = e.clientX - r.left;
        const plotW = Math.max(40, r.width - this._padR);

        // Horizontal trackpad swipe pans history; vertical wheel/pinch zooms X-axis!
        if (Math.abs(e.deltaX) > Math.abs(e.deltaY) && Math.abs(e.deltaX) > 2) {
          const maxOffset = Math.max(0, this.candles.length - 5);
          this.rightOffsetBars = Math.max(
            0,
            Math.min(maxOffset, this.rightOffsetBars - e.deltaX / Math.max(4, this.barSpacing))
          );
          this._dirty = true;
          this._notifyViewChange();
          return;
        }

        const anchorRatio = Math.max(0.05, Math.min(0.98, mx / plotW));
        const factor = e.deltaY < 0 ? 1.18 : 1 / 1.18;
        this.zoomBy(factor, anchorRatio);
      },
      { passive: false }
    );

    this.canvas.addEventListener("mousedown", (e) => {
      if (e.button !== 0) return;
      const r = this.canvas.getBoundingClientRect();
      const mx = e.clientX - r.left;
      const my = e.clientY - r.top;
      this._dragStartX = mx;
      this._dragStartY = my;

      if (mx >= r.width - this._padR) {
        this._dragMode = "yscale";
        this._dragStartYScale = this.yScaleMult;
        this.canvas.style.cursor = "ns-resize";
      } else {
        this._dragMode = "pan";
        this.autoZoom = false;
        this._dragStartOffset = this.rightOffsetBars;
        this.canvas.style.cursor = "grabbing";
      }
    });

    window.addEventListener("mousemove", (e) => {
      const r = this.canvas.getBoundingClientRect();
      const mx = e.clientX - r.left;
      const my = e.clientY - r.top;

      if (this._dragMode === "pan") {
        const dx = mx - this._dragStartX;
        const maxOffset = Math.max(0, this.candles.length - 5);
        this.rightOffsetBars = Math.max(
          0,
          Math.min(maxOffset, this._dragStartOffset + dx / Math.max(3.5, this.barSpacing))
        );
        this._dirty = true;
        this._notifyViewChange();
        return;
      }

      if (this._dragMode === "yscale") {
        const dy = my - this._dragStartY;
        this.yScaleMult = Math.max(0.18, Math.min(6.0, this._dragStartYScale * Math.exp(dy * 0.008)));
        this._dirty = true;
        this._notifyViewChange();
        return;
      }

      if (mx >= 0 && mx <= r.width && my >= 0 && my <= r.height) {
        this.hoverX = mx;
        this.hoverY = my;
        this.canvas.style.cursor = mx >= r.width - this._padR ? "ns-resize" : "crosshair";
        this._dirty = true;
      }
    });

    window.addEventListener("mouseup", () => {
      if (this._dragMode !== null) {
        this._dragMode = null;
        this.canvas.style.cursor = "crosshair";
      }
    });

    this.canvas.addEventListener("mouseleave", () => {
      if (this._dragMode === null) {
        this.hoverX = null;
        this.hoverY = null;
        this._dirty = true;
      }
    });

    this.canvas.addEventListener("dblclick", () => {
      this.resetView();
    });
  }

  reset() {
    this.baseTsNs = null;
    this.latestTsNs = 0;
    this.rawTrades = [];
    this.rawMarks = [];
    this.rawMarkers = [];
    this.candles = [];
    this.markByBucket = new Map();
    this.markers = [];
    this.lastPrice = 10000;
    this.rightOffsetBars = 0;
    this.yScaleMult = 1.0;
    this.autoZoom = true;
    this._dirty = true;
    this._notifyViewChange();
  }

  setTimeframe(tfSec) {
    const next = Number(tfSec) || 1;
    if (next === this.tfSec) return;
    this.tfSec = next;
    this.autoZoom = true;
    this.rightOffsetBars = 0;
    this.yScaleMult = 1.0;
    this._rebuildFromRaw();
    this._notifyViewChange();
  }

  _relBucket(simTsNs) {
    if (this.baseTsNs === null) this.baseTsNs = simTsNs || 0;
    const rel = Math.max(0, (simTsNs || 0) - this.baseTsNs);
    return Math.floor(rel / (this.tfSec * 1e9));
  }

  _ensureUniformBucketsUpTo(targetBucket, seedPrice) {
    if (this.candles.length === 0) {
      const px = seedPrice > 0 ? seedPrice : this.lastPrice;
      this.candles.push({
        bucket: targetBucket,
        open: px,
        high: px,
        low: px,
        close: px,
        vol: 0,
        buyVol: 0,
        trades: 0,
      });
      return;
    }
    let last = this.candles[this.candles.length - 1];
    // Fill every missing time interval with a flat carry-forward bar so X-axis is 100% uniform time!
    const maxGapFill = 240;
    if (targetBucket - last.bucket > maxGapFill) {
      this.candles = [];
      this._ensureUniformBucketsUpTo(targetBucket, seedPrice);
      return;
    }
    while (last.bucket < targetBucket) {
      const nextB = last.bucket + 1;
      const carry = last.close;
      last = {
        bucket: nextB,
        open: carry,
        high: carry,
        low: carry,
        close: carry,
        vol: 0,
        buyVol: 0,
        trades: 0,
      };
      this.candles.push(last);
      if (this.rightOffsetBars > 0) {
        // Keep viewport anchored on historical candles while new live bars append on right!
        this.rightOffsetBars += 1;
      }
      if (this.candles.length > this.maxCandles) {
        this.candles.shift();
        if (this.rightOffsetBars > 0) this.rightOffsetBars = Math.max(0, this.rightOffsetBars - 1);
      }
    }
  }

  _rebuildFromRaw() {
    this.candles = [];
    this.markByBucket.clear();
    this.markers = [];

    for (const m of this.rawMarks) {
      const b = this._relBucket(m.sim_ts_ns);
      this.markByBucket.set(b, m.price);
    }

    for (const t of this.rawTrades) {
      this._applyTradeToCandles(t);
    }

    if (this.latestTsNs > 0 && this.baseTsNs !== null) {
      const latestB = this._relBucket(this.latestTsNs);
      const fallbackPx = this.rawMarks.length ? this.rawMarks[this.rawMarks.length - 1].price : this.lastPrice;
      this._ensureUniformBucketsUpTo(latestB, fallbackPx);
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

    this._ensureUniformBucketsUpTo(b, px);
    const last = this.candles[this.candles.length - 1];
    if (!last || last.bucket !== b) return;

    if (last.trades === 0) {
      // First fill inside this interval: keep open continuous from prior candle (or set if very first)
      if (this.candles.length === 1) {
        last.open = px;
        last.high = px;
        last.low = px;
      } else {
        last.high = Math.max(last.open, px);
        last.low = Math.min(last.open, px);
      }
    } else {
      if (px > last.high) last.high = px;
      if (px < last.low) last.low = px;
    }
    last.close = px;
    last.vol += qty;
    if (trade.side === "buy") last.buyVol += qty;
    last.trades += 1;
  }

  onTrade(trade) {
    const px = Number(trade.price);
    if (!Number.isFinite(px) || px <= 0) return;
    const ts = trade.sim_ts_ns || 0;
    if (this.baseTsNs === null && ts > 0) this.baseTsNs = ts;
    if (ts > this.latestTsNs) this.latestTsNs = ts;

    const rec = {
      sim_ts_ns: ts,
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
    const ts = simTsNs || 0;
    if (this.baseTsNs === null && ts > 0) this.baseTsNs = ts;
    if (ts > this.latestTsNs) this.latestTsNs = ts;

    const prev = this.rawMarks[this.rawMarks.length - 1];
    if (!prev || ts - prev.sim_ts_ns >= 180e6 || Math.abs(px - prev.price) >= 0.05) {
      this.rawMarks.push({ sim_ts_ns: ts, price: px });
      if (this.rawMarks.length > this.maxRawMarks) this.rawMarks.shift();
    }
    const b = this._relBucket(ts);
    this.markByBucket.set(b, px);
    this._ensureUniformBucketsUpTo(b, px);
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
    const padT = 14;
    const padB = 22;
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

    // Compute visible slice using interactive barSpacing & rightOffsetBars!
    if (this.autoZoom) {
      const targetBars = Math.max(20, Math.min(110, candles.length));
      const ideal = (plotW - 22) / targetBars;
      this.barSpacing = Math.max(4.5, Math.min(22, ideal));
    }
    const slotW = this.barSpacing;
    const candleW = Math.max(2, Math.floor(slotW * 0.64));
    const maxVisible = Math.max(4, Math.floor((plotW - 14) / slotW));

    const maxOffset = Math.max(0, candles.length - 5);
    const offsetInt = Math.min(maxOffset, Math.max(0, Math.round(this.rightOffsetBars)));
    const endIdx = Math.max(1, candles.length - offsetInt);
    const startIdx = Math.max(0, endIdx - maxVisible);
    const visible = candles.slice(startIdx, endIdx);

    // Dynamic Y-axis auto-fit STRICTLY to currently visible bars (multiplied by optional manual yScaleMult)
    let minP = Infinity;
    let maxP = -Infinity;
    let maxVol = 1e-6;
    for (const c of visible) {
      if (c.low < minP) minP = c.low;
      if (c.high > maxP) maxP = c.high;
      if (c.vol > maxVol) maxVol = c.vol;
      const mp = this.markByBucket.get(c.bucket);
      if (mp !== undefined) {
        if (mp < minP) minP = mp;
        if (mp > maxP) maxP = mp;
      }
    }
    const midDomain = (minP + maxP) * 0.5;
    const rawSpan = maxP - minP;
    // Allow microscopic zoom down to $6 vertical span when zoomed into quiet bars!
    const minSpan = Math.max(6.0, midDomain * 0.0006);
    const baseSpan = rawSpan < minSpan ? minSpan : rawSpan * 1.24;
    const effSpan = baseSpan * this.yScaleMult;
    minP = midDomain - effSpan * 0.5;
    maxP = midDomain + effSpan * 0.5;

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

    // Volume separator
    const volTop = padT + priceH + 6;
    ctx.strokeStyle = "rgba(30, 42, 59, 0.85)";
    ctx.beginPath();
    ctx.moveTo(0, volTop);
    ctx.lineTo(W, volTop);
    ctx.stroke();

    // Right-aligned live stream (standard exchange chart layout)
    const startX = Math.max(8, plotW - visible.length * slotW - 10);
    const bucketToX = new Map();

    // Candles & Volume
    for (let i = 0; i < visible.length; i++) {
      const c = visible[i];
      const cx = startX + i * slotW + slotW * 0.5;
      bucketToX.set(c.bucket, cx);

      const isUp = c.close >= c.open;
      const isFlat = c.trades === 0;
      const color = isFlat ? "#475569" : isUp ? "#10b981" : "#f43f5e";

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

      // Volume bar
      if (c.vol > 0) {
        const vh = Math.max(2, (c.vol / maxVol) * (volH - 4));
        ctx.fillStyle = isUp ? "rgba(16, 185, 129, 0.44)" : "rgba(244, 63, 94, 0.46)";
        ctx.fillRect(cx - candleW * 0.5, volTop + volH - vh, candleW, vh);
      }
    }

    // Smooth monotonic Mark Price curve
    ctx.strokeStyle = "#38bdf8";
    ctx.lineWidth = 1.4;
    ctx.beginPath();
    let markStarted = false;
    for (let i = 0; i < visible.length; i++) {
      const c = visible[i];
      const mp = this.markByBucket.get(c.bucket);
      if (mp === undefined) continue;
      const x = startX + i * slotW + slotW * 0.5;
      const y = yOf(mp);
      if (!markStarted) {
        ctx.moveTo(x, y);
        markStarted = true;
      } else {
        ctx.lineTo(x, y);
      }
    }
    if (markStarted) ctx.stroke();

    // Event markers (WIRE / LIQ / GUARD) with label collision guard & cluster deduplication
    let lastWireLabelX = -1e9;
    const drawnShockBuckets = new Set();
    const pointClusters = new Map();

    for (const m of this.markers) {
      const x = bucketToX.get(m.bucket);
      if (x === undefined) continue;
      if (m.kind === "shock") {
        if (drawnShockBuckets.has(m.bucket)) continue;
        drawnShockBuckets.add(m.bucket);
        ctx.save();
        ctx.strokeStyle = "rgba(56, 189, 248, 0.78)";
        ctx.setLineDash([4, 3]);
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        ctx.moveTo(x, padT);
        ctx.lineTo(x, padT + priceH);
        ctx.stroke();
        ctx.setLineDash([]);
        if (x - lastWireLabelX >= 40) {
          ctx.fillStyle = "#38bdf8";
          ctx.font = "bold 9px JetBrains Mono, monospace";
          ctx.fillText("WIRE", x + 3, padT + 10);
          lastWireLabelX = x;
        }
        ctx.restore();
      } else if (m.kind === "liquidation" || m.kind === "guardrail") {
        const y = Math.min(padT + priceH - 6, Math.max(padT + 8, yOf(m.price)));
        const yBin = Math.round(y / 11);
        const key = `${m.kind}:${m.bucket}:${yBin}`;
        const prev = pointClusters.get(key);
        if (prev) {
          prev.count += 1;
        } else {
          pointClusters.set(key, { kind: m.kind, x, y, count: 1 });
        }
      }
    }

    for (const cl of pointClusters.values()) {
      if (cl.kind === "liquidation") {
        ctx.fillStyle = "#f43f5e";
        ctx.beginPath();
        ctx.moveTo(cl.x, cl.y + 6);
        ctx.lineTo(cl.x - 5, cl.y - 4);
        ctx.lineTo(cl.x + 5, cl.y - 4);
        ctx.closePath();
        ctx.fill();
      } else {
        ctx.fillStyle = "#f59e0b";
        ctx.beginPath();
        ctx.moveTo(cl.x, cl.y - 5);
        ctx.lineTo(cl.x + 4, cl.y);
        ctx.lineTo(cl.x, cl.y + 5);
        ctx.lineTo(cl.x - 4, cl.y);
        ctx.closePath();
        ctx.fill();
      }
      if (cl.count > 1) {
        ctx.fillStyle = cl.kind === "liquidation" ? "#fecdd3" : "#fde68a";
        ctx.font = "bold 8px JetBrains Mono, monospace";
        ctx.fillText(`×${cl.count}`, cl.x + 5, cl.y + 3);
      }
    }

    // Current price dashed line & pill (always shows latest live close if inside visible Y range)
    const liveC = candles[candles.length - 1];
    const yNow = Math.max(padT + 8, Math.min(padT + priceH - 8, yOf(liveC.close)));
    ctx.strokeStyle = "rgba(226, 232, 240, 0.35)";
    ctx.setLineDash([2, 3]);
    ctx.beginPath();
    ctx.moveTo(0, yNow);
    ctx.lineTo(plotW, yNow);
    ctx.stroke();
    ctx.setLineDash([]);

    ctx.fillStyle = liveC.close >= liveC.open ? "#10b981" : "#f43f5e";
    ctx.fillRect(plotW + 2, yNow - 8, padR - 4, 16);
    ctx.fillStyle = "#041014";
    ctx.font = "bold 10px JetBrains Mono, monospace";
    ctx.fillText(liveC.close.toFixed(1), plotW + 5, yNow + 3);

    // Uniform X-axis time ticks (exact tfSec per bar)
    ctx.fillStyle = "#64748b";
    ctx.font = "9px JetBrains Mono, monospace";
    const stepIdx = Math.max(1, Math.ceil(visible.length / 7));
    for (let i = 0; i < visible.length; i += stepIdx) {
      const c = visible[i];
      const cx = startX + i * slotW;
      ctx.fillText(fmtTimeSec(c.bucket * this.tfSec), cx, H - 5);
    }

    // Interactive Hover Crosshair + Candle Interval Tooltip
    if (this.hoverX !== null && this.hoverX >= startX && this.hoverX <= plotW) {
      const idx = Math.floor((this.hoverX - startX) / slotW);
      if (idx >= 0 && idx < visible.length) {
        const hc = visible[idx];
        const hx = startX + idx * slotW + slotW * 0.5;

        ctx.save();
        ctx.strokeStyle = "rgba(148, 163, 184, 0.35)";
        ctx.setLineDash([3, 3]);
        ctx.beginPath();
        ctx.moveTo(hx, padT);
        ctx.lineTo(hx, volTop + volH);
        ctx.stroke();
        if (this.hoverY >= padT && this.hoverY <= padT + priceH) {
          ctx.beginPath();
          ctx.moveTo(0, this.hoverY);
          ctx.lineTo(plotW, this.hoverY);
          ctx.stroke();
        }
        ctx.restore();

        const t0 = fmtTimeSec(hc.bucket * this.tfSec);
        const t1 = fmtTimeSec((hc.bucket + 1) * this.tfSec);
        const tip = `[${t0}–${t1}]  O:${hc.open.toFixed(1)}  H:${hc.high.toFixed(1)}  L:${hc.low.toFixed(1)}  C:${hc.close.toFixed(1)}  V:${hc.vol.toFixed(1)}`;
        ctx.font = "10px JetBrains Mono, monospace";
        const tw = ctx.measureText(tip).width + 14;
        const bx = Math.min(plotW - tw - 6, Math.max(8, hx - tw / 2));
        ctx.fillStyle = "rgba(11, 16, 24, 0.94)";
        ctx.strokeStyle = "#2d3e57";
        ctx.fillRect(bx, padT + 2, tw, 18);
        ctx.strokeRect(bx, padT + 2, tw, 18);
        ctx.fillStyle = "#e2e8f0";
        ctx.fillText(tip, bx + 7, padT + 14);
      }
    }

    ctx.restore();
    this._dirty = false;
  }
}

export class CumulativeDepthChart {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.snap = null;
    this.hoverX = null;
    this._dirty = true;
    this._bindMouse();
  }

  _bindMouse() {
    this.canvas.addEventListener("mousemove", (e) => {
      const r = this.canvas.getBoundingClientRect();
      this.hoverX = e.clientX - r.left;
      this._dirty = true;
    });
    this.canvas.addEventListener("mouseleave", () => {
      this.hoverX = null;
      this._dirty = true;
    });
  }

  reset() {
    this.snap = null;
    this._dirty = true;
  }

  onBookSnapshot(snap) {
    this.snap = snap;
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

    const snap = this.snap;
    if (!snap || (!snap.mid_price && !snap.mark_price)) {
      ctx.fillStyle = "#475569";
      ctx.font = "10.5px JetBrains Mono, monospace";
      ctx.fillText("Waiting for L2 order book depth...", 14, H / 2);
      ctx.restore();
      this._dirty = false;
      return;
    }

    const mid = snap.mid_price || snap.mark_price;
    const rawBids = (snap.bids || []).slice(0, 12); // descending price
    const rawAsks = (snap.asks || []).slice(0, 12); // ascending price

    // Build cumulative step arrays
    const bidPts = [];
    let cumB = 0;
    for (const [p, q] of rawBids) {
      cumB += q;
      bidPts.push({ price: p, cum: cumB, qty: q });
    }
    const askPts = [];
    let cumA = 0;
    for (const [p, q] of rawAsks) {
      cumA += q;
      askPts.push({ price: p, cum: cumA, qty: q });
    }

    const padL = 44;
    const padR = 14;
    const padT = 16;
    const padB = 20;
    const plotW = Math.max(60, W - padL - padR);
    const plotH = Math.max(30, H - padT - padB);

    // Symmetric price span centered on Mid so bid/ask collapse is immediately obvious
    let maxDist = Math.max(12.0, mid * 0.0022);
    if (bidPts.length) maxDist = Math.max(maxDist, Math.abs(mid - bidPts[bidPts.length - 1].price) * 1.08);
    if (askPts.length) maxDist = Math.max(maxDist, Math.abs(askPts[askPts.length - 1].price - mid) * 1.08);
    const minP = mid - maxDist;
    const maxP = mid + maxDist;
    const maxCum = Math.max(20, cumB, cumA) * 1.15;

    const xOf = (p) => padL + ((p - minP) / (maxP - minP)) * plotW;
    const yOf = (q) => padT + plotH - (q / maxCum) * plotH;
    const baseY = padT + plotH;

    // Subtle horizontal depth gridlines + Y-axis labels
    ctx.strokeStyle = "rgba(30, 42, 59, 0.5)";
    ctx.lineWidth = 1;
    ctx.font = "9.5px JetBrains Mono, monospace";
    ctx.fillStyle = "#64748b";
    for (let i = 0; i <= 3; i++) {
      const y = padT + (plotH * i) / 3;
      const val = maxCum * (1 - i / 3);
      ctx.beginPath();
      ctx.moveTo(padL, Math.round(y) + 0.5);
      ctx.lineTo(W - padR, Math.round(y) + 0.5);
      ctx.stroke();
      ctx.fillText(`${val.toFixed(0)}`, 6, y + 3);
    }

    // Center Mid-Price dashed axis
    const midX = xOf(mid);
    ctx.save();
    ctx.strokeStyle = "rgba(148, 163, 184, 0.35)";
    ctx.setLineDash([3, 3]);
    ctx.beginPath();
    ctx.moveTo(midX, padT);
    ctx.lineTo(midX, baseY);
    ctx.stroke();
    ctx.restore();

    // Draw Left Emerald Bid Mountain (step area)
    if (bidPts.length > 0) {
      const gradB = ctx.createLinearGradient(0, padT, 0, baseY);
      gradB.addColorStop(0, "rgba(16, 185, 129, 0.42)");
      gradB.addColorStop(1, "rgba(16, 185, 129, 0.04)");

      ctx.beginPath();
      ctx.moveTo(xOf(bidPts[0].price), baseY);
      for (let i = 0; i < bidPts.length; i++) {
        const x = Math.max(padL, xOf(bidPts[i].price));
        const y = yOf(bidPts[i].cum);
        if (i === 0) {
          ctx.lineTo(x, y);
        } else {
          ctx.lineTo(x, yOf(bidPts[i - 1].cum));
          ctx.lineTo(x, y);
        }
      }
      ctx.lineTo(padL, yOf(bidPts[bidPts.length - 1].cum));
      ctx.lineTo(padL, baseY);
      ctx.closePath();
      ctx.fillStyle = gradB;
      ctx.fill();

      // Stroke top edge
      ctx.beginPath();
      for (let i = 0; i < bidPts.length; i++) {
        const x = Math.max(padL, xOf(bidPts[i].price));
        const y = yOf(bidPts[i].cum);
        if (i === 0) ctx.moveTo(x, y);
        else {
          ctx.lineTo(x, yOf(bidPts[i - 1].cum));
          ctx.lineTo(x, y);
        }
      }
      ctx.lineTo(padL, yOf(bidPts[bidPts.length - 1].cum));
      ctx.strokeStyle = "#10b981";
      ctx.lineWidth = 1.6;
      ctx.stroke();
    } else {
      // Visual vacuum callout on left when bids completely evaporated!
      ctx.fillStyle = "rgba(244, 63, 94, 0.12)";
      ctx.fillRect(padL, padT, midX - padL, plotH);
      ctx.fillStyle = "#fb7185";
      ctx.font = "bold 10.5px JetBrains Mono, monospace";
      ctx.fillText("⚠ BID VACUUM (0 DEPTH)", padL + 16, padT + plotH * 0.54);
    }

    // Draw Right Crimson Ask Mountain (step area)
    if (askPts.length > 0) {
      const gradA = ctx.createLinearGradient(0, padT, 0, baseY);
      gradA.addColorStop(0, "rgba(244, 63, 94, 0.42)");
      gradA.addColorStop(1, "rgba(244, 63, 94, 0.04)");

      ctx.beginPath();
      ctx.moveTo(xOf(askPts[0].price), baseY);
      for (let i = 0; i < askPts.length; i++) {
        const x = Math.min(W - padR, xOf(askPts[i].price));
        const y = yOf(askPts[i].cum);
        if (i === 0) {
          ctx.lineTo(x, y);
        } else {
          ctx.lineTo(x, yOf(askPts[i - 1].cum));
          ctx.lineTo(x, y);
        }
      }
      ctx.lineTo(W - padR, yOf(askPts[askPts.length - 1].cum));
      ctx.lineTo(W - padR, baseY);
      ctx.closePath();
      ctx.fillStyle = gradA;
      ctx.fill();

      ctx.beginPath();
      for (let i = 0; i < askPts.length; i++) {
        const x = Math.min(W - padR, xOf(askPts[i].price));
        const y = yOf(askPts[i].cum);
        if (i === 0) ctx.moveTo(x, y);
        else {
          ctx.lineTo(x, yOf(askPts[i - 1].cum));
          ctx.lineTo(x, y);
        }
      }
      ctx.lineTo(W - padR, yOf(askPts[askPts.length - 1].cum));
      ctx.strokeStyle = "#f43f5e";
      ctx.lineWidth = 1.6;
      ctx.stroke();
    } else {
      ctx.fillStyle = "rgba(244, 63, 94, 0.12)";
      ctx.fillRect(midX, padT, W - padR - midX, plotH);
      ctx.fillStyle = "#fb7185";
      ctx.font = "bold 10.5px JetBrains Mono, monospace";
      ctx.fillText("⚠ ASK VACUUM (0 DEPTH)", midX + 16, padT + plotH * 0.54);
    }

    // Bottom X-axis price ticks (5 symmetric labels centered on MID)
    ctx.fillStyle = "#7e8fa8";
    ctx.font = "9.5px JetBrains Mono, monospace";
    const ticks = [
      { p: minP + maxDist * 0.1, lbl: `$${(minP + maxDist * 0.1).toFixed(0)}` },
      { p: minP + maxDist * 0.55, lbl: `$${(minP + maxDist * 0.55).toFixed(0)}` },
      { p: mid, lbl: `MID $${mid.toFixed(1)}`, hi: true },
      { p: maxP - maxDist * 0.55, lbl: `$${(maxP - maxDist * 0.55).toFixed(0)}` },
      { p: maxP - maxDist * 0.1, lbl: `$${(maxP - maxDist * 0.1).toFixed(0)}` },
    ];
    for (const t of ticks) {
      const tx = xOf(t.p);
      ctx.fillStyle = t.hi ? "#e2e8f0" : "#64748b";
      const tw = ctx.measureText(t.lbl).width;
      ctx.fillText(t.lbl, Math.max(padL, Math.min(W - padR - tw, tx - tw / 2)), H - 5);
    }

    // Legend & Live Evacuation Warning Banner
    ctx.font = "9.5px JetBrains Mono, monospace";
    ctx.fillStyle = "#10b981";
    ctx.fillText(`BIDS ${cumB.toFixed(1)} lots ($${((cumB * mid) / 1000).toFixed(0)}k)`, padL + 6, 12);
    const askTxt = `ASKS ${cumA.toFixed(1)} lots ($${((cumA * mid) / 1000).toFixed(0)}k)`;
    ctx.fillStyle = "#f43f5e";
    ctx.fillText(askTxt, W - padR - ctx.measureText(askTxt).width - 4, 12);

    const evap = snap.liq_evap_pct || 0;
    if (evap >= 25) {
      const warnTxt = `⚡ LIQUIDITY EVAPORATED ${evap.toFixed(0)}%`;
      const wt = ctx.measureText(warnTxt).width + 12;
      const wx = midX - wt / 2;
      ctx.fillStyle = evap >= 60 ? "rgba(244, 63, 94, 0.25)" : "rgba(245, 158, 11, 0.22)";
      ctx.fillRect(wx, 1, wt, 14);
      ctx.fillStyle = evap >= 60 ? "#fda4af" : "#fcd34d";
      ctx.fillText(warnTxt, wx + 6, 11);
    }

    // Hover Tooltip inspecting exact cumulative support/resistance at cursor price
    if (this.hoverX !== null && this.hoverX >= padL && this.hoverX <= W - padR) {
      const hp = minP + ((this.hoverX - padL) / plotW) * (maxP - minP);
      const isBidSide = hp <= mid;
      let matchCum = 0;
      if (isBidSide) {
        for (const pt of bidPts) {
          if (pt.price >= hp) matchCum = pt.cum;
        }
      } else {
        for (const pt of askPts) {
          if (pt.price <= hp) matchCum = pt.cum;
        }
      }

      ctx.save();
      ctx.strokeStyle = "rgba(226, 232, 240, 0.4)";
      ctx.setLineDash([2, 2]);
      ctx.beginPath();
      ctx.moveTo(this.hoverX, padT);
      ctx.lineTo(this.hoverX, baseY);
      ctx.stroke();
      ctx.restore();

      const tip = `${isBidSide ? "BID" : "ASK"} @ $${hp.toFixed(1)} · Cum ${matchCum.toFixed(1)} lots ($${((matchCum * hp) / 1000).toFixed(0)}k)`;
      const tw = ctx.measureText(tip).width + 12;
      const tx = Math.min(W - padR - tw - 4, Math.max(padL + 4, this.hoverX - tw / 2));
      ctx.fillStyle = "rgba(11, 16, 24, 0.94)";
      ctx.strokeStyle = isBidSide ? "#10b981" : "#f43f5e";
      ctx.fillRect(tx, padT + 4, tw, 17);
      ctx.strokeRect(tx, padT + 4, tw, 17);
      ctx.fillStyle = "#e2e8f0";
      ctx.fillText(tip, tx + 6, padT + 16);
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

    ctx.fillStyle = "#7e8fa8";
    ctx.font = "9.5px JetBrains Mono, monospace";
    ctx.fillText(`$${maxP.toFixed(0)}`, plotW + 5, 12);
    ctx.fillText(`$${((maxP + minP) / 2).toFixed(0)}`, plotW + 5, H / 2 + 3);
    ctx.fillText(`$${minP.toFixed(0)}`, plotW + 5, H - 5);

    ctx.restore();
    this._dirty = false;
  }
}
