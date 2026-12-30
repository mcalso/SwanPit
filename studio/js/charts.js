/**
 * SwanPit Studio High-DPI Canvas Renderers
 *  1. KlineChart: Strict uniform-time OHLCV candlesticks (exact tfSec per candle,
 *     full historical re-aggregation on timeframe switch, interactive hover crosshair).
 *  2. CumulativeDepthChart: Classic intuitive Bid (emerald) vs Ask (crimson) cumulative
 *     order-book depth mountain centered on Mid Price, with hover tooltip & evap alert.
 *  3. DepthHeatmapChart: Optional time x price L2 depth heatmap view.
 */

import { t } from "./i18n.js";

function fmtTimeSec(totalSec) {
  const s = Math.max(0, totalSec);
  const mins = Math.floor(s / 60);
  const rem = s - mins * 60;
  const remStr = rem % 1 === 0 ? String(Math.floor(rem)).padStart(2, "0") : rem.toFixed(1).padStart(4, "0");
  return `${String(mins).padStart(2, "0")}:${remStr}`;
}

export function fmtAdaptivePrice(price, span = null, compact = false) {
  const p = Number(price);
  if (!Number.isFinite(p)) return "0.00";
  const a = Math.abs(p);
  const sp = span !== null && Number.isFinite(span) ? Math.abs(span) : null;
  if (a >= 1000) {
    if (compact && (sp === null || sp >= 20)) return p.toFixed(0);
    return p.toFixed(1);
  }
  if (a >= 100) return p.toFixed(sp !== null && sp < 2 ? 2 : 1);
  if (a >= 10) return p.toFixed(2);
  if (a >= 1) return p.toFixed(3);
  return p.toFixed(4);
}

export function fmtNotionalUsd(usd) {
  const v = Math.max(0, Number(usd) || 0);
  if (v >= 1_000_000) return `$${(v / 1_000_000).toFixed(2)}M`;
  if (v >= 1_000) return `$${(v / 1_000).toFixed(v >= 10_000 ? 0 : 1)}k`;
  return `$${v.toFixed(0)}`;
}

export class KlineChart {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.tfSec = 1;
    this.maxCandles = 7200;     // 2h on 1S, 1h on 0.5S, 10h on 5S, 30h on 15S!
    this.maxBaseBars = 28800;   // 4h of 0.5s base OHLCV bars (O(time), immune to 100k+ fill rates!)
    this.maxRawMarks = 30000;

    // Interactive viewport state (exact continuous TradingView-style zoom & pan)
    this.barSpacing = 12;      // px per candle [3.0 .. 64]
    this.autoZoom = true;      // auto-fit spacing until user zooms/pans manually
    this.rightOffsetBars = 0;  // float: 0 = pinned to live latest bar; >0 = panned left; <0 = right whitespace
    this.yScaleMult = 1.0;     // 1.0 = auto-fit Y strictly to visible bars; drag right axis to stretch
    this.overlays = {
      mark: false,             // Off by default so OHLC candlesticks stay razor-sharp; toggle in legend
      wire: true,              // Real Black Swan shocks only (drawn subtly behind candles)
      liq: true,
      guard: true,
    };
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

  setOverlay(name, enabled) {
    if (name in this.overlays) {
      this.overlays[name] = Boolean(enabled);
      this._dirty = true;
    }
  }

  toggleOverlay(name) {
    if (name in this.overlays) {
      this.overlays[name] = !this.overlays[name];
      this._dirty = true;
      return this.overlays[name];
    }
    return false;
  }

  onViewChange(cb) {
    this._onViewChange = cb;
  }

  _rightEdgeX(plotW) {
    return plotW - 14;
  }

  _indexToX(idx, plotW) {
    const rightIdx = this.candles.length - 1 - this.rightOffsetBars;
    return this._rightEdgeX(plotW) - (rightIdx - idx) * this.barSpacing - this.barSpacing * 0.5;
  }

  _xToIndex(mx, plotW) {
    const rightIdx = this.candles.length - 1 - this.rightOffsetBars;
    return rightIdx - (this._rightEdgeX(plotW) - mx) / this.barSpacing + 0.5;
  }

  _clampOffset(offset, plotW, spacing) {
    const visibleCapacity = plotW / Math.max(3, spacing);
    const minOffset = -Math.max(4, visibleCapacity * 0.55);
    const maxOffset = Math.max(0, this.candles.length - 2);
    return Math.max(minOffset, Math.min(maxOffset, offset));
  }

  _notifyViewChange() {
    if (this._onViewChange) {
      this._onViewChange({
        isLiveEdge: Math.abs(this.rightOffsetBars) < 0.5,
        isCustomZoom: !this.autoZoom || Math.abs(this.yScaleMult - 1.0) > 0.02 || Math.abs(this.rightOffsetBars) >= 0.5,
        barSpacing: this.barSpacing,
      });
    }
  }

  zoomAtPixel(factor, anchorPx = null) {
    if (this.candles.length === 0) return;
    const rect = this.canvas.getBoundingClientRect();
    const plotW = Math.max(40, rect.width - this._padR);
    const oldSpacing = this.barSpacing;
    const nextSpacing = Math.max(3.0, Math.min(64.0, oldSpacing * factor));
    if (Math.abs(nextSpacing - oldSpacing) < 0.005) return;

    // Default anchor to dead center of the plot (for +/- buttons); cursor X for wheel/pinch!
    const mx = anchorPx === null ? plotW * 0.5 : Math.max(4, Math.min(plotW - 4, anchorPx));
    // Exact fractional bar index currently under pixel mx (0.00px drift!)
    const anchorIdx = this._xToIndex(mx, plotW);

    this.autoZoom = false;
    this.barSpacing = nextSpacing;
    const newRightIdx = anchorIdx + (this._rightEdgeX(plotW) - mx) / nextSpacing - 0.5;
    const targetOffset = this.candles.length - 1 - newRightIdx;
    this.rightOffsetBars = this._clampOffset(targetOffset, plotW, nextSpacing);

    this._dirty = true;
    this._notifyViewChange();
  }

  zoomBy(factor, anchorRatio = 0.5) {
    const rect = this.canvas.getBoundingClientRect();
    const plotW = Math.max(40, rect.width - this._padR);
    this.zoomAtPixel(factor, plotW * anchorRatio);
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

        // Horizontal trackpad swipe pans history smoothly
        if (!e.ctrlKey && Math.abs(e.deltaX) > Math.abs(e.deltaY) && Math.abs(e.deltaX) > 1.5) {
          this.autoZoom = false;
          const nextOff = this.rightOffsetBars - e.deltaX / Math.max(3, this.barSpacing);
          this.rightOffsetBars = this._clampOffset(nextOff, plotW, this.barSpacing);
          this._dirty = true;
          this._notifyViewChange();
          return;
        }

        // Smooth proportional exponential zoom for BOTH mouse wheel notches AND MacBook trackpad/pinch!
        const clampedDy = Math.max(-120, Math.min(120, e.deltaY));
        const sensitivity = e.ctrlKey ? 0.0085 : 0.0028;
        const factor = Math.exp(-clampedDy * sensitivity);
        this.zoomAtPixel(factor, mx);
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

    this.canvas.addEventListener("mousemove", (e) => {
      if (this._dragMode !== null) return;
      const r = this.canvas.getBoundingClientRect();
      const mx = e.clientX - r.left;
      const my = e.clientY - r.top;
      this.hoverX = mx;
      this.hoverY = my;
      this.canvas.style.cursor = mx >= r.width - this._padR ? "ns-resize" : "crosshair";
      this._dirty = true;
    });

    window.addEventListener("mousemove", (e) => {
      if (this._dragMode === null) return;
      const r = this.canvas.getBoundingClientRect();
      const mx = e.clientX - r.left;
      const my = e.clientY - r.top;
      const plotW = Math.max(40, r.width - this._padR);

      if (this._dragMode === "pan") {
        const dx = mx - this._dragStartX;
        const nextOff = this._dragStartOffset + dx / Math.max(3.0, this.barSpacing);
        this.rightOffsetBars = this._clampOffset(nextOff, plotW, this.barSpacing);
        this._dirty = true;
        this._notifyViewChange();
        return;
      }

      if (this._dragMode === "yscale") {
        const dy = my - this._dragStartY;
        this.yScaleMult = Math.max(0.18, Math.min(6.0, this._dragStartYScale * Math.exp(dy * 0.008)));
        this._dirty = true;
        this._notifyViewChange();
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
    this.baseBars = [];
    this.rawMarks = [];
    this.rawMarkers = [];
    this.candles = [];
    this.markByBucket = new Map();
    this.markers = [];
    this.lastPrice = 0;
    this.rightOffsetBars = 0;
    this.yScaleMult = 1.0;
    this.autoZoom = true;
    this._dirty = true;
    this._notifyViewChange();
  }

  _relBucket05(simTsNs) {
    const ts = Number(simTsNs) || 0;
    if (this.baseTsNs === null) {
      if (ts > 0) this.baseTsNs = ts;
      else return 0;
    }
    const rel = Math.max(0, ts - this.baseTsNs);
    return Math.floor(rel / 500_000_000);
  }

  _compactBaseBarsIfNeeded() {
    if (this.baseBars.length <= this.maxBaseBars + 600) return;
    // Compact oldest 1,200 x 0.5s bars (~10m) into 5s buckets in place so 00:00 curve NEVER disappears!
    const compactCount = 1200;
    const oldSlice = this.baseBars.slice(0, compactCount);
    const compacted = [];
    for (const bar of oldSlice) {
      const b5 = Math.floor(bar.b05 / 10) * 10;
      const last = compacted[compacted.length - 1];
      if (last && last.b05 === b5) {
        if (bar.high > last.high) last.high = bar.high;
        if (bar.low < last.low) last.low = bar.low;
        last.close = bar.close;
        last.vol += bar.vol;
        last.buyVol += bar.buyVol;
        last.trades += bar.trades;
      } else {
        compacted.push({
          b05: b5,
          sim_ts_ns: this.baseTsNs !== null ? this.baseTsNs + b5 * 500_000_000 : bar.sim_ts_ns,
          open: bar.open,
          high: bar.high,
          low: bar.low,
          close: bar.close,
          vol: bar.vol,
          buyVol: bar.buyVol,
          trades: bar.trades,
        });
      }
    }
    this.baseBars = compacted.concat(this.baseBars.slice(compactCount));
  }

  _upsertTradeToBaseBars(rec) {
    const px = Number(rec.price);
    const qty = Number(rec.qty) || 0;
    if (!Number.isFinite(px) || px <= 0) return;
    const b05 = this._relBucket05(rec.sim_ts_ns);
    const buyQty = rec.side === "buy" ? qty : 0;
    const last = this.baseBars[this.baseBars.length - 1];

    if (last && last.b05 === b05) {
      if (px > last.high) last.high = px;
      if (px < last.low) last.low = px;
      last.close = px;
      last.vol += qty;
      last.buyVol += buyQty;
      last.trades += 1;
      return;
    }

    if (!last || b05 > last.b05) {
      const openPx = last ? last.close : px;
      this.baseBars.push({
        b05,
        sim_ts_ns: this.baseTsNs !== null ? this.baseTsNs + b05 * 500_000_000 : rec.sim_ts_ns,
        open: openPx,
        high: Math.max(openPx, px),
        low: Math.min(openPx, px),
        close: px,
        vol: qty,
        buyVol: buyQty,
        trades: 1,
      });
      this._compactBaseBarsIfNeeded();
      return;
    }

    // Handle out-of-order fill cleanly in sorted baseBars
    for (let i = this.baseBars.length - 1; i >= 0; i--) {
      const cur = this.baseBars[i];
      if (cur.b05 === b05) {
        if (px > cur.high) cur.high = px;
        if (px < cur.low) cur.low = px;
        cur.close = px;
        cur.vol += qty;
        cur.buyVol += buyQty;
        cur.trades += 1;
        return;
      }
      if (cur.b05 < b05) {
        this.baseBars.splice(i + 1, 0, {
          b05,
          sim_ts_ns: this.baseTsNs !== null ? this.baseTsNs + b05 * 500_000_000 : rec.sim_ts_ns,
          open: px,
          high: px,
          low: px,
          close: px,
          vol: qty,
          buyVol: buyQty,
          trades: 1,
        });
        return;
      }
    }
    this.baseBars.unshift({
      b05,
      sim_ts_ns: this.baseTsNs !== null ? this.baseTsNs + b05 * 500_000_000 : rec.sim_ts_ns,
      open: px,
      high: px,
      low: px,
      close: px,
      vol: qty,
      buyVol: buyQty,
      trades: 1,
    });
  }

  hydrateFromBars(baseTsNs, latestTsNs, bars, markers) {
    this.reset();
    if (baseTsNs > 0) this.baseTsNs = baseTsNs;
    if (latestTsNs > 0) this.latestTsNs = latestTsNs;
    let lastBarClose = 0;
    for (const bar of bars || []) {
      if (!Array.isArray(bar) || bar.length < 7) continue;
      const [ts, o, h, l, c, vol, buyVol, mark] = bar;
      const oN = Number(o), hN = Number(h), lN = Number(l), cN = Number(c);
      if (!Number.isFinite(cN) || cN <= 0) continue;
      if (ts > this.latestTsNs) this.latestTsNs = ts;
      if (this.baseTsNs === null && ts > 0) this.baseTsNs = ts;
      lastBarClose = cN;
      if (mark > 0) this.rawMarks.push({ sim_ts_ns: ts, price: Number(mark) });
      const totalV = Math.max(0, Number(vol) || 0);
      const buyV = Math.max(0, Math.min(totalV, Number(buyVol) || 0));
      const b05 = this._relBucket05(ts);
      const prev = this.baseBars[this.baseBars.length - 1];
      if (prev && prev.b05 === b05) {
        if (hN > prev.high) prev.high = hN;
        if (lN < prev.low) prev.low = lN;
        prev.close = cN;
        prev.vol += totalV;
        prev.buyVol += buyV;
        prev.trades += 1;
      } else {
        this.baseBars.push({
          b05,
          sim_ts_ns: ts,
          open: oN > 0 ? oN : cN,
          high: Math.max(oN > 0 ? oN : cN, hN > 0 ? hN : cN, cN),
          low: Math.min(oN > 0 ? oN : cN, lN > 0 ? lN : cN, cN),
          close: cN,
          vol: totalV,
          buyVol: buyV,
          trades: 1,
        });
      }
    }
    if (lastBarClose > 0) this.lastPrice = lastBarClose;
    if (this.rawMarks.length > this.maxRawMarks) {
      this.rawMarks = this.rawMarks.slice(-this.maxRawMarks);
    }
    for (const mk of markers || []) {
      if (!mk || !mk.kind) continue;
      this.rawMarkers.push({
        sim_ts_ns: mk.sim_ts_ns || 0,
        kind: mk.kind,
        price: mk.price > 0 ? mk.price : lastBarClose || this.lastPrice,
        label: mk.label || "",
      });
    }
    this._rebuildFromRaw();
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
    const ts = Number(simTsNs) || 0;
    // Never lock baseTsNs = 0 when a pre-clock event arrives with sim_ts_ns === 0
    if (this.baseTsNs === null) {
      if (ts > 0) this.baseTsNs = ts;
      else return 0;
    }
    const rel = Math.max(0, ts - this.baseTsNs);
    return Math.floor(rel / (this.tfSec * 1e9));
  }

  _trimCandlesAndMarks(freezeView) {
    if (this.candles.length > this.maxCandles + 64) {
      const drop = this.candles.length - this.maxCandles;
      this.candles = this.candles.slice(drop);
      if (freezeView) this.rightOffsetBars = Math.max(0, this.rightOffsetBars - drop);
      const oldestB = this.candles[0]?.bucket ?? 0;
      if (this.markByBucket.size > this.maxCandles) {
        for (const k of this.markByBucket.keys()) {
          if (k < oldestB) this.markByBucket.delete(k);
        }
      }
    }
  }

  _ensureUniformBucketsUpTo(targetBucket, seedPrice) {
    const fallbackPx = seedPrice > 0 ? seedPrice : this.lastPrice;
    if (this.candles.length === 0) {
      if (fallbackPx <= 0) return;
      this.candles.push({
        bucket: targetBucket,
        open: fallbackPx,
        high: fallbackPx,
        low: fallbackPx,
        close: fallbackPx,
        vol: 0,
        buyVol: 0,
        trades: 0,
      });
      return;
    }
    let last = this.candles[this.candles.length - 1];
    if (targetBucket <= last.bucket) return;

    const freezeView = Math.abs(this.rightOffsetBars) >= 0.5;
    const maxGapFill = 240;
    if (targetBucket - last.bucket > maxGapFill) {
      // Preserve ALL prior historical candles across long pauses/idle gaps instead of wiping!
      const px = fallbackPx > 0 ? fallbackPx : last.close;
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
      if (freezeView) this.rightOffsetBars += 1;
      this._trimCandlesAndMarks(freezeView);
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
      if (freezeView) {
        // Keep candles frozen in place while live bars grow into right whitespace or off-screen!
        this.rightOffsetBars += 1;
      }
    }
    this._trimCandlesAndMarks(freezeView);
  }

  _applyBaseBarToCandles(bar) {
    if (!bar || bar.close <= 0) return;
    this.lastPrice = bar.close;
    const b = this._relBucket(bar.sim_ts_ns);
    this._ensureUniformBucketsUpTo(b, bar.open);
    let target = this.candles[this.candles.length - 1];
    if (!target) return;
    if (target.bucket !== b) {
      target = null;
      for (let i = this.candles.length - 1; i >= 0; i--) {
        if (this.candles[i].bucket === b) {
          target = this.candles[i];
          break;
        }
        if (this.candles[i].bucket < b) break;
      }
      if (!target) return;
    }
    if (target.trades === 0) {
      if (this.candles.length === 1) {
        target.open = bar.open;
        target.high = bar.high;
        target.low = bar.low;
      } else {
        target.high = Math.max(target.open, bar.high);
        target.low = Math.min(target.open, bar.low);
      }
    } else {
      if (bar.high > target.high) target.high = bar.high;
      if (bar.low < target.low) target.low = bar.low;
    }
    target.close = bar.close;
    target.vol += bar.vol;
    target.buyVol += bar.buyVol;
    target.trades += Math.max(1, bar.trades || 1);
  }

  _rebuildFromRaw() {
    this.candles = [];
    this.markByBucket.clear();
    this.markers = [];

    for (const m of this.rawMarks) {
      const b = this._relBucket(m.sim_ts_ns);
      this.markByBucket.set(b, m.price);
    }

    for (const bar of this.baseBars) {
      this._applyBaseBarToCandles(bar);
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
    const qty = Number(trade.qty) || 0;
    if (!Number.isFinite(px) || px <= 0) return;
    this.lastPrice = px;
    const b = this._relBucket(trade.sim_ts_ns);

    this._ensureUniformBucketsUpTo(b, px);
    let target = this.candles[this.candles.length - 1];
    if (!target) return;
    if (target.bucket !== b) {
      // Handle slightly out-of-order fills cleanly instead of dropping them
      target = null;
      for (let i = this.candles.length - 1; i >= 0; i--) {
        if (this.candles[i].bucket === b) {
          target = this.candles[i];
          break;
        }
        if (this.candles[i].bucket < b) break;
      }
      if (!target) return;
    }

    if (target.trades === 0) {
      // First fill inside this interval: keep open continuous from prior candle (or set if very first)
      if (this.candles.length === 1) {
        target.open = px;
        target.high = px;
        target.low = px;
      } else {
        target.high = Math.max(target.open, px);
        target.low = Math.min(target.open, px);
      }
    } else {
      if (px > target.high) target.high = px;
      if (px < target.low) target.low = px;
    }
    target.close = px;
    target.vol += qty;
    if (trade.side === "buy") target.buyVol += qty;
    target.trades += 1;
  }

  onTrade(trade) {
    const px = Number(trade.price);
    if (!Number.isFinite(px) || px <= 0) return;
    const ts = trade.sim_ts_ns || 0;
    // Detect exchange restart (sim_ts_ns jumped backwards) so chart never freezes on stale session
    if (ts > 0 && this.latestTsNs > 0 && ts + 5e9 < this.latestTsNs) {
      this.reset();
    }
    if (this.baseTsNs === null && ts > 0) this.baseTsNs = ts;
    if (ts > this.latestTsNs) this.latestTsNs = ts;

    const rec = {
      sim_ts_ns: ts,
      price: px,
      qty: Number(trade.qty) || 0,
      side: trade.side,
    };
    this._upsertTradeToBaseBars(rec);
    this._applyTradeToCandles(rec);
    this._dirty = true;
  }

  onMarkPrice(simTsNs, markPrice) {
    const px = Number(markPrice);
    if (!Number.isFinite(px) || px <= 0) return;
    const ts = simTsNs || 0;
    if (ts > 0 && this.latestTsNs > 0 && ts + 5e9 < this.latestTsNs) {
      this.reset();
    }
    if (this.baseTsNs === null && ts > 0) this.baseTsNs = ts;
    if (ts > this.latestTsNs) this.latestTsNs = ts;
    if (this.lastPrice <= 0) this.lastPrice = px;

    const prev = this.rawMarks[this.rawMarks.length - 1];
    const minDelta = Math.max(0.001, px * 0.00001);
    if (!prev || ts - prev.sim_ts_ns >= 180e6 || Math.abs(px - prev.price) >= minDelta) {
      this.rawMarks.push({ sim_ts_ns: ts, price: px });
      if (this.rawMarks.length > this.maxRawMarks + 500) {
        this.rawMarks = this.rawMarks.slice(-this.maxRawMarks);
      }
    }
    const b = this._relBucket(ts);
    this.markByBucket.set(b, px);
    this._ensureUniformBucketsUpTo(b, px);
    if (this.markByBucket.size > this.maxCandles * 2 && this.candles.length > 0) {
      const oldestB = this.candles[0].bucket;
      for (const k of this.markByBucket.keys()) {
        if (k < oldestB) this.markByBucket.delete(k);
      }
    }
    this._dirty = true;
  }

  addMarker(simTsNs, kind, price, label = "") {
    const ts = simTsNs || 0;
    const px = price > 0 ? price : this.lastPrice;
    this.rawMarkers.push({ sim_ts_ns: ts, kind, price: px, label });
    if (this.rawMarkers.length > 650) this.rawMarkers = this.rawMarkers.slice(-600);
    this.markers.push({ bucket: this._relBucket(ts), kind, price: px, label });
    if (this.markers.length > 650) this.markers = this.markers.slice(-600);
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
      ctx.fillText(t("canvasWaitFills"), 16, H / 2);
      ctx.restore();
      this._dirty = false;
      return;
    }

    // Exact continuous viewport math (zero integer snapping or slice-edge teleporting!)
    if (this.autoZoom) {
      const targetBars = Math.max(20, Math.min(110, candles.length));
      const ideal = (plotW - 24) / targetBars;
      this.barSpacing = Math.max(4.5, Math.min(22, ideal));
    }
    const slotW = this.barSpacing;
    const candleW = Math.max(2, Math.floor(slotW * 0.66));

    // Determine exact visible bar index span [startIdx .. endIdx] from continuous coordinate map
    const rawStart = Math.floor(this._xToIndex(0, plotW)) - 1;
    const rawEnd = Math.ceil(this._xToIndex(plotW, plotW)) + 1;
    const startIdx = Math.max(0, Math.min(candles.length - 1, rawStart));
    const endIdx = Math.max(startIdx, Math.min(candles.length - 1, rawEnd));

    // Dynamic Y-axis auto-fit STRICTLY to currently visible bars (multiplied by optional manual yScaleMult)
    let minP = Infinity;
    let maxP = -Infinity;
    let maxVol = 1e-6;
    for (let i = startIdx; i <= endIdx; i++) {
      const c = candles[i];
      const cx = this._indexToX(i, plotW);
      if (cx + slotW < 0 || cx - slotW > plotW) continue;
      if (c.low < minP) minP = c.low;
      if (c.high > maxP) maxP = c.high;
      if (c.vol > maxVol) maxVol = c.vol;
      if (this.overlays.mark) {
        const mp = this.markByBucket.get(c.bucket);
        if (mp !== undefined) {
          if (mp < minP) minP = mp;
          if (mp > maxP) maxP = mp;
        }
      }
    }
    if (!Number.isFinite(minP) || !Number.isFinite(maxP)) {
      const fb = candles[candles.length - 1];
      minP = fb.low;
      maxP = fb.high;
    }
    const midDomain = (minP + maxP) * 0.5;
    const rawSpan = maxP - minP;
    // Proportional minimum span works seamlessly from $10,000 BTC down to $0.01 LUNA (never negative!)
    const minSpan = Math.max(0.02, midDomain * 0.0025);
    const baseSpan = rawSpan < minSpan ? minSpan : rawSpan * 1.24;
    const effSpan = baseSpan * this.yScaleMult;
    minP = Math.max(0, midDomain - effSpan * 0.5);
    maxP = Math.max(minP + minSpan * 0.5, midDomain + effSpan * 0.5);
    const axisSpan = maxP - minP;

    const yOf = (p) => padT + ((maxP - p) / axisSpan) * priceH;

    // Horizontal gridlines & right price axis
    ctx.strokeStyle = "rgba(30, 42, 59, 0.45)";
    ctx.lineWidth = 1;
    ctx.font = "10px JetBrains Mono, monospace";
    ctx.fillStyle = "#7e8fa8";
    const gridSteps = 5;
    for (let i = 0; i <= gridSteps; i++) {
      const y = padT + (priceH * i) / gridSteps;
      const p = Math.max(0, maxP - (axisSpan * i) / gridSteps);
      ctx.beginPath();
      ctx.moveTo(0, Math.round(y) + 0.5);
      ctx.lineTo(plotW, Math.round(y) + 0.5);
      ctx.stroke();
      ctx.fillText(`$${fmtAdaptivePrice(p, axisSpan)}`, plotW + 5, y + 3);
    }

    // Volume separator
    const volTop = padT + priceH + 6;
    ctx.strokeStyle = "rgba(30, 42, 59, 0.85)";
    ctx.beginPath();
    ctx.moveTo(0, volTop);
    ctx.lineTo(W, volTop);
    ctx.stroke();

    // Clip plot area so partially panned edge candles never bleed into the right price axis
    ctx.save();
    ctx.beginPath();
    ctx.rect(0, 0, plotW, volTop + volH);
    ctx.clip();

    const bucketToX = new Map();
    const bucketToCandle = new Map();
    for (let i = startIdx; i <= endIdx; i++) {
      bucketToX.set(candles[i].bucket, this._indexToX(i, plotW));
      bucketToCandle.set(candles[i].bucket, candles[i]);
    }

    // 1. Subtle WIRE shock/resolution hairlines BEHIND candles (color-coded: crisis / audit / resumed!)
    if (this.overlays.wire) {
      let lastWireLabelX = -1e9;
      const drawnShockBuckets = new Set();
      for (const m of this.markers) {
        if (m.kind !== "shock" && m.kind !== "bull_wire" && m.kind !== "audit_wire") continue;
        const x = bucketToX.get(m.bucket);
        const dedupKey = `${m.kind}:${m.bucket}`;
        if (x === undefined || drawnShockBuckets.has(dedupKey)) continue;
        drawnShockBuckets.add(dedupKey);
        const isBull = m.kind === "bull_wire";
        const isAudit = m.kind === "audit_wire";
        const strokeCol = isBull
          ? "rgba(16, 185, 129, 0.30)"
          : isAudit
            ? "rgba(245, 158, 11, 0.26)"
            : "rgba(56, 189, 248, 0.24)";
        const fillBg = isBull
          ? "rgba(16, 185, 129, 0.16)"
          : isAudit
            ? "rgba(245, 158, 11, 0.16)"
            : "rgba(56, 189, 248, 0.14)";
        const textCol = isBull ? "#10b981" : isAudit ? "#f59e0b" : "#38bdf8";
        const tag = isBull ? t("wireResumeTag") : isAudit ? t("wireAuditTag") : t("wireShockTag");

        ctx.save();
        ctx.strokeStyle = strokeCol;
        ctx.setLineDash([2, 5]);
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(Math.round(x) + 0.5, padT + 14);
        ctx.lineTo(Math.round(x) + 0.5, padT + priceH);
        ctx.stroke();
        ctx.setLineDash([]);
        if (x - lastWireLabelX >= 46) {
          ctx.font = "bold 8px JetBrains Mono, monospace";
          const tw = ctx.measureText(tag).width + 8;
          ctx.fillStyle = fillBg;
          ctx.fillRect(x - tw / 2, padT, tw, 12);
          ctx.fillStyle = textCol;
          ctx.fillText(tag, x - tw / 2 + 4, padT + 9);
          lastWireLabelX = x;
        }
        ctx.restore();
      }
    }

    // 2. Optional Mark Price curve BEHIND candles (toggleable via header legend)
    if (this.overlays.mark) {
      ctx.strokeStyle = "rgba(56, 189, 248, 0.55)";
      ctx.lineWidth = 1.1;
      ctx.beginPath();
      let markStarted = false;
      for (let i = startIdx; i <= endIdx; i++) {
        const c = candles[i];
        const mp = this.markByBucket.get(c.bucket);
        if (mp === undefined) continue;
        const x = this._indexToX(i, plotW);
        const y = yOf(mp);
        if (!markStarted) {
          ctx.moveTo(x, y);
          markStarted = true;
        } else {
          ctx.lineTo(x, y);
        }
      }
      if (markStarted) ctx.stroke();
    }

    // 3. Crisp OHLC Candlesticks & Volume (always the clean visual hero!)
    for (let i = startIdx; i <= endIdx; i++) {
      const c = candles[i];
      const cx = this._indexToX(i, plotW);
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

    // 4. Clustered LIQ / GUARD markers (clean deduplication, guardrails pinned outside wicks)
    const pointClusters = new Map();
    for (const m of this.markers) {
      if (m.kind === "liquidation" && !this.overlays.liq) continue;
      if (m.kind === "guardrail" && !this.overlays.guard) continue;
      if (m.kind !== "liquidation" && m.kind !== "guardrail") continue;
      const x = bucketToX.get(m.bucket);
      if (x === undefined) continue;
      let y = Math.min(padT + priceH - 6, Math.max(padT + 8, yOf(m.price)));
      let key;
      if (m.kind === "guardrail") {
        // Place compact stop-loss pin cleanly OUTSIDE the candle wick so it never covers OHLC bodies
        const c = bucketToCandle.get(m.bucket);
        if (c) {
          const midHL = (c.high + c.low) * 0.5;
          const above = m.price >= midHL;
          y = above ? yOf(c.high) - 6 : yOf(c.low) + 6;
          y = Math.min(padT + priceH - 5, Math.max(padT + 6, y));
        }
        key = `guardrail:${m.bucket}`;
      } else {
        const yBin = Math.round(y / 11);
        key = `${m.kind}:${m.bucket}:${yBin}`;
      }
      const prev = pointClusters.get(key);
      if (prev) prev.count += 1;
      else pointClusters.set(key, { kind: m.kind, x, y, count: 1 });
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
        ctx.fillStyle = "rgba(245, 158, 11, 0.82)";
        ctx.beginPath();
        ctx.moveTo(cl.x, cl.y - 3);
        ctx.lineTo(cl.x + 2.8, cl.y);
        ctx.lineTo(cl.x, cl.y + 3);
        ctx.lineTo(cl.x - 2.8, cl.y);
        ctx.closePath();
        ctx.fill();
      }
      if (cl.count > 1) {
        ctx.fillStyle = cl.kind === "liquidation" ? "#fecdd3" : "rgba(253, 230, 138, 0.88)";
        ctx.font = "bold 8px JetBrains Mono, monospace";
        ctx.fillText(`×${cl.count}`, cl.x + 4, cl.y + 3);
      }
    }

    ctx.restore(); // end plot clip

    // Current price subtle dashed line & right-axis pill
    const liveC = candles[candles.length - 1];
    const yNow = Math.max(padT + 8, Math.min(padT + priceH - 8, yOf(liveC.close)));
    ctx.strokeStyle = "rgba(148, 163, 184, 0.28)";
    ctx.setLineDash([2, 4]);
    ctx.beginPath();
    ctx.moveTo(0, yNow);
    ctx.lineTo(plotW, yNow);
    ctx.stroke();
    ctx.setLineDash([]);

    ctx.fillStyle = liveC.close >= liveC.open ? "#10b981" : "#f43f5e";
    ctx.fillRect(plotW + 2, yNow - 8, padR - 4, 16);
    ctx.fillStyle = "#041014";
    ctx.font = "bold 10px JetBrains Mono, monospace";
    ctx.fillText(fmtAdaptivePrice(liveC.close, axisSpan), plotW + 5, yNow + 3);

    // Uniform X-axis time ticks spaced cleanly (>= 64px apart)
    ctx.fillStyle = "#64748b";
    ctx.font = "9px JetBrains Mono, monospace";
    const stepBars = Math.max(1, Math.ceil(68 / Math.max(3, slotW)));
    const firstTickIdx = Math.ceil(startIdx / stepBars) * stepBars;
    for (let i = firstTickIdx; i <= endIdx; i += stepBars) {
      const cx = this._indexToX(i, plotW);
      if (cx < 6 || cx > plotW - 32) continue;
      ctx.fillText(fmtTimeSec(candles[i].bucket * this.tfSec), cx - 14, H - 5);
    }

    // Interactive Hover Crosshair + Candle Interval Tooltip (exact _xToIndex mapping!)
    if (this.hoverX !== null && this.hoverX >= 0 && this.hoverX <= plotW) {
      const idx = Math.round(this._xToIndex(this.hoverX, plotW));
      if (idx >= 0 && idx < candles.length) {
        const hc = candles[idx];
        const hx = this._indexToX(idx, plotW);
        if (hx >= 0 && hx <= plotW) {
          ctx.save();
          ctx.strokeStyle = "rgba(148, 163, 184, 0.32)";
          ctx.setLineDash([3, 3]);
          ctx.beginPath();
          ctx.moveTo(Math.round(hx) + 0.5, padT);
          ctx.lineTo(Math.round(hx) + 0.5, volTop + volH);
          ctx.stroke();
          if (this.hoverY >= padT && this.hoverY <= padT + priceH) {
            ctx.beginPath();
            ctx.moveTo(0, Math.round(this.hoverY) + 0.5);
            ctx.lineTo(plotW, Math.round(this.hoverY) + 0.5);
            ctx.stroke();
            // Hover price pill on right axis
            const hp = Math.max(0, maxP - ((this.hoverY - padT) / priceH) * axisSpan);
            ctx.setLineDash([]);
            ctx.fillStyle = "#1e293b";
            ctx.fillRect(plotW + 2, this.hoverY - 7, padR - 4, 14);
            ctx.fillStyle = "#e2e8f0";
            ctx.font = "9px JetBrains Mono, monospace";
            ctx.fillText(fmtAdaptivePrice(hp, axisSpan), plotW + 5, this.hoverY + 3);
          }
          ctx.restore();

          const t0 = fmtTimeSec(hc.bucket * this.tfSec);
          const t1 = fmtTimeSec((hc.bucket + 1) * this.tfSec);
          const tip = `[${t0}–${t1}]  O:${fmtAdaptivePrice(hc.open, axisSpan)}  H:${fmtAdaptivePrice(hc.high, axisSpan)}  L:${fmtAdaptivePrice(hc.low, axisSpan)}  C:${fmtAdaptivePrice(hc.close, axisSpan)}  V:${hc.vol.toFixed(1)}`;
          ctx.font = "10px JetBrains Mono, monospace";
          const tw = ctx.measureText(tip).width + 14;
          const bx = Math.max(4, Math.min(Math.max(4, plotW - tw - 6), hx - tw / 2));
          ctx.fillStyle = "rgba(11, 16, 24, 0.94)";
          ctx.strokeStyle = "#2d3e57";
          ctx.fillRect(bx, padT + 2, tw, 18);
          ctx.strokeRect(bx, padT + 2, tw, 18);
          ctx.fillStyle = "#e2e8f0";
          ctx.fillText(tip, bx + 7, padT + 14);
        }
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
      ctx.fillText(t("canvasWaitDepth"), 14, H / 2);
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

    // Proportional symmetric price span centered on Mid; strictly clamped so minP >= 0 (LUNA $1.00 safe!)
    let maxDist = Math.max(0.02, mid * 0.004);
    if (bidPts.length) maxDist = Math.max(maxDist, Math.abs(mid - bidPts[bidPts.length - 1].price) * 1.08);
    if (askPts.length) maxDist = Math.max(maxDist, Math.abs(askPts[askPts.length - 1].price - mid) * 1.08);
    maxDist = Math.min(maxDist, Math.max(0.02, mid * 0.98));
    const minP = Math.max(0, mid - maxDist);
    const maxP = mid + maxDist;
    const depthSpan = Math.max(0.02, maxP - minP);
    const maxCum = Math.max(20, cumB, cumA) * 1.15;

    const xOf = (p) => padL + ((p - minP) / depthSpan) * plotW;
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
      ctx.fillText(t("canvasBidVacuum"), padL + 16, padT + plotH * 0.54);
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
      ctx.fillText(t("canvasAskVacuum"), midX + 16, padT + plotH * 0.54);
    }

    // Bottom X-axis price ticks (5 symmetric labels centered on MID, adaptive decimals)
    ctx.fillStyle = "#7e8fa8";
    ctx.font = "9.5px JetBrains Mono, monospace";
    const p1 = Math.max(0, minP + maxDist * 0.1);
    const p2 = Math.max(0, minP + maxDist * 0.55);
    const p4 = Math.max(0, maxP - maxDist * 0.55);
    const p5 = Math.max(0, maxP - maxDist * 0.1);
    const ticks = [
      { p: p1, lbl: `$${fmtAdaptivePrice(p1, depthSpan, true)}` },
      { p: p2, lbl: `$${fmtAdaptivePrice(p2, depthSpan, true)}` },
      { p: mid, lbl: `${t("canvasMid")} $${fmtAdaptivePrice(mid, depthSpan)}`, hi: true },
      { p: p4, lbl: `$${fmtAdaptivePrice(p4, depthSpan, true)}` },
      { p: p5, lbl: `$${fmtAdaptivePrice(p5, depthSpan, true)}` },
    ];
    for (const tk of ticks) {
      const tx = xOf(tk.p);
      ctx.fillStyle = tk.hi ? "#e2e8f0" : "#64748b";
      const tw = ctx.measureText(tk.lbl).width;
      ctx.fillText(tk.lbl, Math.max(padL, Math.min(W - padR - tw, tx - tw / 2)), H - 5);
    }

    // Legend & Live Evacuation Warning Banner
    ctx.font = "9.5px JetBrains Mono, monospace";
    ctx.fillStyle = "#10b981";
    ctx.fillText(`${t("canvasBids")} ${cumB.toFixed(1)} ${t("canvasLots")} (${fmtNotionalUsd(cumB * mid)})`, padL + 6, 12);
    const askTxt = `${t("canvasAsks")} ${cumA.toFixed(1)} ${t("canvasLots")} (${fmtNotionalUsd(cumA * mid)})`;
    ctx.fillStyle = "#f43f5e";
    ctx.fillText(askTxt, W - padR - ctx.measureText(askTxt).width - 4, 12);

    const evap = snap.liq_evap_pct || 0;
    if (evap >= 25) {
      const warnTxt = `${t("canvasLiqEvap")} ${evap.toFixed(0)}%`;
      const wt = ctx.measureText(warnTxt).width + 12;
      const wx = midX - wt / 2;
      ctx.fillStyle = evap >= 60 ? "rgba(244, 63, 94, 0.25)" : "rgba(245, 158, 11, 0.22)";
      ctx.fillRect(wx, 1, wt, 14);
      ctx.fillStyle = evap >= 60 ? "#fda4af" : "#fcd34d";
      ctx.fillText(warnTxt, wx + 6, 11);
    }

    // Hover Tooltip inspecting exact cumulative support/resistance at cursor price
    if (this.hoverX !== null && this.hoverX >= padL && this.hoverX <= W - padR) {
      const hp = Math.max(0, minP + ((this.hoverX - padL) / plotW) * depthSpan);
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

      const tip = `${isBidSide ? t("canvasBid") : t("canvasAsk")} @ $${fmtAdaptivePrice(hp, depthSpan)} · ${t("canvasCum")} ${matchCum.toFixed(1)} ${t("canvasLots")} (${fmtNotionalUsd(matchCum * hp)})`;
      const tw = ctx.measureText(tip).width + 12;
      const tx = Math.max(padL + 4, Math.min(Math.max(padL + 4, W - padR - tw - 4), this.hoverX - tw / 2));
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
    this.lastMid = 0;
    this._dirty = true;
  }

  reset() {
    this.columns = [];
    this.lastMid = 0;
    this._dirty = true;
  }

  onBookSnapshot(snap) {
    if (!snap) return;
    // Keep rendering vacuum blackout columns using mark_price or last valid mid when mid_price === 0!
    const mid = Number(snap.mid_price || snap.mark_price || this.lastMid || 0);
    if (!Number.isFinite(mid) || mid <= 0) return;
    this.lastMid = mid;
    this.columns.push({
      mid,
      evap: snap.liq_evap_pct || 0,
      bids: (snap.bids || []).slice(0, 10),
      asks: (snap.asks || []).slice(0, 10),
    });
    if (this.columns.length > this.maxCols + 32) {
      this.columns = this.columns.slice(-this.maxCols);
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
    const center = (minP + maxP) * 0.5;
    const minSpan = Math.max(0.02, center * 0.004);
    const span = Math.max(maxP - minP, minSpan);
    minP = Math.max(0, center - span * 0.56);
    maxP = Math.max(minP + minSpan * 0.5, center + span * 0.56);
    const hmSpan = maxP - minP;

    const yOf = (p) => 4 + ((maxP - p) / hmSpan) * (H - 8);
    const colW = plotW / this.maxCols;
    const startIdx = this.maxCols - cols.length;
    const cellH = Math.max(2.0, (H - 8) / 28);

    for (let i = 0; i < cols.length; i++) {
      const col = cols[i];
      const x = (startIdx + i) * colW;
      if (col.bids.length === 0 && col.asks.length === 0) {
        // Subtle crimson band highlighting full liquidity vacuum column
        ctx.fillStyle = "rgba(244, 63, 94, 0.09)";
        ctx.fillRect(x, 0, colW + 0.6, H);
        continue;
      }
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
    ctx.fillText(`$${fmtAdaptivePrice(maxP, hmSpan, true)}`, plotW + 5, 12);
    ctx.fillText(`$${fmtAdaptivePrice((maxP + minP) / 2, hmSpan, true)}`, plotW + 5, H / 2 + 3);
    ctx.fillText(`$${fmtAdaptivePrice(minP, hmSpan, true)}`, plotW + 5, H - 5);

    ctx.restore();
    this._dirty = false;
  }
}

// ============================================================================
// 4. Desk Equity Curve Chart (Interactive Area Chart w/ Initial Baseline & Hover)
// ============================================================================
export class EquityCurveChart {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.points = []; // Array of [sim_ts_ns, equity_usd, pos_qty]
    this.initialCapital = 1_000_000;
    this.simBaseNs = 0;
    this.hoverIdx = -1;
    this._dirty = true;
    this._bindInteractions();
  }

  _bindInteractions() {
    this.canvas.addEventListener("mousemove", (e) => {
      if (!this.points.length) return;
      const rect = this.canvas.getBoundingClientRect();
      const x = e.clientX - rect.left;
      const plotW = Math.max(20, rect.width - 72);
      const frac = Math.max(0, Math.min(1, (x - 8) / plotW));
      const idx = Math.round(frac * (this.points.length - 1));
      if (idx !== this.hoverIdx) {
        this.hoverIdx = idx;
        this._dirty = true;
        this.render(true);
      }
    });
    this.canvas.addEventListener("mouseleave", () => {
      if (this.hoverIdx !== -1) {
        this.hoverIdx = -1;
        this._dirty = true;
        this.render(true);
      }
    });
  }

  setData(points, initialCapital, simBaseNs = 0) {
    this.points = Array.isArray(points)
      ? points.filter((p) => Array.isArray(p) && p.length >= 2 && Number.isFinite(Number(p[1])))
      : [];
    this.initialCapital = Math.max(1, Number(initialCapital) || 1_000_000);
    this.simBaseNs = Number(simBaseNs) || (this.points.length ? Number(this.points[0][0] || 0) : 0);
    this._dirty = true;
    this.render(true);
  }

  _fmtUsdCompact(v) {
    const abs = Math.abs(v);
    const sign = v < 0 ? "-" : "";
    if (abs >= 1_000_000) return `${sign}$${(abs / 1_000_000).toFixed(2)}M`;
    if (abs >= 1_000) return `${sign}$${(abs / 1_000).toFixed(1)}k`;
    return `${sign}$${abs.toFixed(0)}`;
  }

  _fmtRelTime(tsNs) {
    const rel = Math.max(0, (Number(tsNs || 0) - this.simBaseNs) / 1e9);
    const m = Math.floor(rel / 60);
    const s = Math.floor(rel % 60);
    return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  }

  render(force = false) {
    if (!force && !this._dirty) return;
    const rect = this.canvas.getBoundingClientRect();
    if (rect.width < 40 || rect.height < 30) return;

    const dpr = window.devicePixelRatio || 1;
    const cw = Math.round(rect.width * dpr);
    const ch = Math.round(rect.height * dpr);
    if (this.canvas.width !== cw || this.canvas.height !== ch) {
      this.canvas.width = cw;
      this.canvas.height = ch;
    }

    const ctx = this.ctx;
    ctx.save();
    ctx.scale(dpr, dpr);
    const W = rect.width;
    const H = rect.height;
    ctx.clearRect(0, 0, W, H);
    ctx.fillStyle = "#060a11";
    ctx.fillRect(0, 0, W, H);

    const padL = 8;
    const padR = 64;
    const padT = 14;
    const padB = 20;
    const plotW = Math.max(20, W - padL - padR);
    const plotH = Math.max(20, H - padT - padB);

    if (!this.points.length) {
      ctx.fillStyle = "#64748b";
      ctx.font = "11px JetBrains Mono, monospace";
      ctx.fillText(t("deskEquityEmpty"), 16, H / 2);
      ctx.restore();
      this._dirty = false;
      return;
    }

    const pts = this.points.length === 1
      ? [this.points[0], [Number(this.points[0][0]) + 1_000_000_000, this.points[0][1], this.points[0][2] || 0]]
      : this.points;

    let minEq = this.initialCapital;
    let maxEq = this.initialCapital;
    for (const p of pts) {
      const eq = Number(p[1]);
      if (eq < minEq) minEq = eq;
      if (eq > maxEq) maxEq = eq;
    }
    const rawSpan = Math.max(maxEq - minEq, this.initialCapital * 0.01, 100);
    const yMin = Math.max(0, minEq - rawSpan * 0.14);
    const yMax = maxEq + rawSpan * 0.14;
    const ySpan = Math.max(1, yMax - yMin);

    const xOf = (i) => padL + (i / Math.max(1, pts.length - 1)) * plotW;
    const yOf = (eq) => padT + ((yMax - eq) / ySpan) * plotH;

    // Horizontal gridlines & right Y-axis labels
    ctx.strokeStyle = "rgba(30, 42, 59, 0.55)";
    ctx.lineWidth = 1;
    ctx.font = "9.5px JetBrains Mono, monospace";
    for (let g = 0; g <= 3; g++) {
      const val = yMin + (ySpan * g) / 3;
      const y = Math.round(yOf(val)) + 0.5;
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(padL + plotW, y);
      ctx.stroke();
      ctx.fillStyle = "#7e8fa8";
      ctx.fillText(this._fmtUsdCompact(val), padL + plotW + 5, y + 3);
    }

    // Initial capital reference dashed baseline
    const baseY = Math.round(yOf(this.initialCapital)) + 0.5;
    if (baseY >= padT && baseY <= padT + plotH) {
      ctx.save();
      ctx.strokeStyle = "rgba(148, 163, 184, 0.45)";
      ctx.setLineDash([4, 4]);
      ctx.beginPath();
      ctx.moveTo(padL, baseY);
      ctx.lineTo(padL + plotW, baseY);
      ctx.stroke();
      ctx.restore();
    }

    const lastEq = Number(pts[pts.length - 1][1]);
    const isProfit = lastEq >= this.initialCapital;
    const lineCol = isProfit ? "#10b981" : "#f43f5e";

    // Area gradient under curve
    const grad = ctx.createLinearGradient(0, padT, 0, padT + plotH);
    grad.addColorStop(0, isProfit ? "rgba(16, 185, 129, 0.28)" : "rgba(244, 63, 94, 0.28)");
    grad.addColorStop(1, "rgba(6, 10, 17, 0.02)");

    ctx.beginPath();
    ctx.moveTo(xOf(0), padT + plotH);
    for (let i = 0; i < pts.length; i++) {
      ctx.lineTo(xOf(i), yOf(Number(pts[i][1])));
    }
    ctx.lineTo(xOf(pts.length - 1), padT + plotH);
    ctx.closePath();
    ctx.fillStyle = grad;
    ctx.fill();

    // Main equity polyline
    ctx.strokeStyle = lineCol;
    ctx.lineWidth = 1.8;
    ctx.beginPath();
    for (let i = 0; i < pts.length; i++) {
      const x = xOf(i);
      const y = yOf(Number(pts[i][1]));
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    }
    ctx.stroke();

    // Bottom time labels
    ctx.fillStyle = "#64748b";
    ctx.font = "9px JetBrains Mono, monospace";
    const tSlots = 4;
    for (let k = 0; k <= tSlots; k++) {
      const idx = Math.min(pts.length - 1, Math.round((pts.length - 1) * (k / tSlots)));
      const tx = xOf(idx);
      const lbl = this._fmtRelTime(pts[idx][0]);
      const tw = ctx.measureText(lbl).width;
      const drawX = Math.max(padL, Math.min(padL + plotW - tw, tx - tw / 2));
      ctx.fillText(lbl, drawX, H - 5);
    }

    // Hover crosshair + callout box
    if (this.hoverIdx >= 0 && this.hoverIdx < pts.length) {
      const hp = pts[this.hoverIdx];
      const hx = xOf(this.hoverIdx);
      const hy = yOf(Number(hp[1]));
      const hEq = Number(hp[1]);
      const hPnlPct = ((hEq - this.initialCapital) / this.initialCapital) * 100;
      const hPos = Number(hp[2] || 0);

      ctx.save();
      ctx.strokeStyle = "rgba(56, 189, 248, 0.55)";
      ctx.setLineDash([2, 3]);
      ctx.beginPath();
      ctx.moveTo(hx, padT);
      ctx.lineTo(hx, padT + plotH);
      ctx.stroke();
      ctx.setLineDash([]);

      ctx.fillStyle = lineCol;
      ctx.beginPath();
      ctx.arc(hx, hy, 3.5, 0, Math.PI * 2);
      ctx.fill();

      const txt = `${this._fmtRelTime(hp[0])} · ${this._fmtUsdCompact(hEq)} (${hPnlPct >= 0 ? "+" : ""}${hPnlPct.toFixed(2)}%) · POS ${hPos >= 0 ? "+" : ""}${hPos.toFixed(1)}`;
      ctx.font = "bold 9.5px JetBrains Mono, monospace";
      const tw = ctx.measureText(txt).width + 12;
      const bx = Math.max(padL + 2, Math.min(padL + plotW - tw - 2, hx - tw / 2));
      const by = 2;
      ctx.fillStyle = "rgba(11, 16, 24, 0.94)";
      ctx.strokeStyle = "rgba(56, 189, 248, 0.65)";
      ctx.fillRect(bx, by, tw, 17);
      ctx.strokeRect(bx, by, tw, 17);
      ctx.fillStyle = "#e2e8f0";
      ctx.fillText(txt, bx + 6, by + 12);
      ctx.restore();
    }

    ctx.restore();
    this._dirty = false;
  }
}

// =========================================================================
// 5. MULTI-BOT EQUITY RACE CHART (Alpha Arena Style Normalized PnL% Race)
// =========================================================================

const BUILTIN_RACE_COLORS = {
  10: "#38bdf8", // MM-Chief (cyan)
  30: "#f59e0b", // Whale-Predator (amber)
  31: "#a78bfa", // News-Arb (violet)
  32: "#10b981", // Contrarian-Fund (emerald)
  33: "#fb7185", // Panic-KOL (rose)
  34: "#f97316", // Degen-15x (orange)
  99: "#fde047", // Human-Whale (gold)
};

const CUSTOM_RACE_PALETTE = [
  "#22d3ee", // electric cyan
  "#34d399", // mint emerald
  "#f472b6", // neon pink
  "#c084fc", // lavender
  "#facc15", // bright gold
  "#60a5fa", // sky blue
  "#fb923c", // tangerine
  "#a3e635", // lime
];

export function getRaceColor(accountId, isCustom = false) {
  const id = Number(accountId) || 0;
  if (BUILTIN_RACE_COLORS[id]) return BUILTIN_RACE_COLORS[id];
  const idx = Math.abs(id) % CUSTOM_RACE_PALETTE.length;
  return isCustom ? CUSTOM_RACE_PALETTE[idx] : CUSTOM_RACE_PALETTE[(idx + 3) % CUSTOM_RACE_PALETTE.length];
}

export class EquityRaceChart {
  constructor(canvas, { compact = true, hiddenAccounts = null, onSelectAccount = null } = {}) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.compact = Boolean(compact);
    this.onSelectAccount = onSelectAccount;
    this.series = [];
    this.hiddenAccounts = hiddenAccounts instanceof Set ? hiddenAccounts : new Set();
    this.simBaseNs = 0;
    this.nowTsNs = 0;
    this.hoverX = null;
    this.hoverY = null;
    this.hoverAccountId = null;
    this._labelHitboxes = [];
    this._dirty = true;

    this.canvas.addEventListener?.("mousemove", (e) => {
      const rect = this.canvas.getBoundingClientRect();
      this.hoverX = e.clientX - rect.left;
      this.hoverY = e.clientY - rect.top;
      this._refreshHoverHitbox();
      this._dirty = true;
    });

    this.canvas.addEventListener?.("mouseleave", () => {
      this.hoverX = null;
      this.hoverY = null;
      this.hoverAccountId = null;
      if (this.canvas.style) this.canvas.style.cursor = "default";
      this._dirty = true;
    });

    this.canvas.addEventListener?.("click", (e) => {
      if (!this.onSelectAccount) return;
      const rect = this.canvas.getBoundingClientRect();
      const cx = e.clientX - rect.left;
      const cy = e.clientY - rect.top;
      for (const hb of this._labelHitboxes) {
        if (cx >= hb.x && cx <= hb.x + hb.w && cy >= hb.y && cy <= hb.y + hb.h) {
          this.onSelectAccount(hb.accountId);
          return;
        }
      }
    });
  }

  _refreshHoverHitbox() {
    if (this.hoverX === null || this.hoverY === null) {
      this.hoverAccountId = null;
      return;
    }
    let hitAcct = null;
    for (const hb of this._labelHitboxes) {
      if (this.hoverX >= hb.x && this.hoverX <= hb.x + hb.w && this.hoverY >= hb.y && this.hoverY <= hb.y + hb.h) {
        hitAcct = hb.accountId;
        break;
      }
    }
    this.hoverAccountId = hitAcct;
    if (this.canvas.style) {
      this.canvas.style.cursor = hitAcct !== null ? "pointer" : "crosshair";
    }
  }

  reset(clearHidden = false) {
    this.series = [];
    this.simBaseNs = 0;
    this.nowTsNs = 0;
    this.hoverX = null;
    this.hoverY = null;
    this.hoverAccountId = null;
    this._labelHitboxes = [];
    if (clearHidden) this.hiddenAccounts.clear();
    this._dirty = true;
  }

  toggleAccount(accountId) {
    const id = Number(accountId);
    if (this.hiddenAccounts.has(id)) this.hiddenAccounts.delete(id);
    else this.hiddenAccounts.add(id);
    this._dirty = true;
  }

  setSeries(seriesList, simBaseNs = 0, nowTsNs = 0) {
    this.series = Array.isArray(seriesList) ? seriesList : [];
    this.simBaseNs = Number(simBaseNs) || 0;
    this.nowTsNs = Number(nowTsNs) || 0;
    this._dirty = true;
  }

  _fmtRelTime(tsNs) {
    const rel = Math.max(0, (Number(tsNs || 0) - this.simBaseNs) / 1e9);
    const m = Math.floor(rel / 60);
    const s = Math.floor(rel % 60);
    return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  }

  _interpReturnPct(normPts, tsNs) {
    if (!normPts.length) return 0;
    if (tsNs <= normPts[0][0]) return normPts[0][1];
    const last = normPts[normPts.length - 1];
    if (tsNs >= last[0]) return last[1];
    let lo = 0;
    let hi = normPts.length - 1;
    while (lo + 1 < hi) {
      const mid = (lo + hi) >> 1;
      if (normPts[mid][0] <= tsNs) lo = mid;
      else hi = mid;
    }
    const [t0, y0] = normPts[lo];
    const [t1, y1] = normPts[hi];
    const dt = Math.max(1, t1 - t0);
    return y0 + ((y1 - y0) * (tsNs - t0)) / dt;
  }

  render(force = false) {
    if (!force && !this._dirty) return;
    const rect = this.canvas.getBoundingClientRect();
    if (rect.width < 60 || rect.height < 40) return;

    const dpr = (typeof window !== "undefined" ? window.devicePixelRatio : 1) || 1;
    const cw = Math.round(rect.width * dpr);
    const ch = Math.round(rect.height * dpr);
    if (this.canvas.width !== cw || this.canvas.height !== ch) {
      this.canvas.width = cw;
      this.canvas.height = ch;
    }

    const ctx = this.ctx;
    ctx.save();
    ctx.scale(dpr, dpr);
    const W = rect.width;
    const H = rect.height;
    ctx.clearRect(0, 0, W, H);
    ctx.fillStyle = "#060a11";
    ctx.fillRect(0, 0, W, H);
    this._labelHitboxes = [];

    const visible = this.series.filter((s) => !this.hiddenAccounts.has(Number(s.accountId)));
    if (!visible.length) {
      ctx.fillStyle = "#64748b";
      ctx.font = "11px JetBrains Mono, monospace";
      ctx.fillText(t("raceEmpty"), 16, H / 2);
      ctx.restore();
      this._dirty = false;
      return;
    }

    const padL = 48;
    const padR = this.compact ? Math.min(144, Math.max(108, W * 0.24)) : Math.min(176, Math.max(134, W * 0.22));
    const padT = this.compact ? 12 : 16;
    const padB = 20;
    const plotW = Math.max(40, W - padL - padR);
    const plotH = Math.max(30, H - padT - padB);

    // Build normalized [tsNs, pnlPct] points for every visible series
    let tMin = Infinity;
    let tMax = -Infinity;
    const prepared = [];
    for (const s of visible) {
      const rawInit = Number(s.initial);
      const init = Number.isFinite(rawInit) && rawInit > 0 ? rawInit : 500_000;
      const raw = Array.isArray(s.points) ? s.points : [];
      const norm = [];
      for (const pt of raw) {
        const rawTs = Number(pt[0]);
        const eq = Number(pt[1]);
        if (!Number.isFinite(rawTs) || !Number.isFinite(eq)) continue;
        // Prevent initial sim_ts_ns=0 registration snapshots from collapsing the X-axis when simBaseNs > 0
        const ts = rawTs <= 0 && this.simBaseNs > 0 ? this.simBaseNs : rawTs;
        const pct = ((eq - init) / init) * 100;
        if (!Number.isFinite(pct)) continue;
        if (norm.length && ts <= norm[norm.length - 1][0]) {
          norm[norm.length - 1][1] = pct;
        } else {
          norm.push([ts, pct]);
        }
        if (ts < tMin) tMin = ts;
        if (ts > tMax) tMax = ts;
      }
      const hasExplicitPct =
        s.latestPnlPct !== null &&
        s.latestPnlPct !== undefined &&
        s.latestPnlPct !== "" &&
        Number.isFinite(Number(s.latestPnlPct));
      const curPct = hasExplicitPct
        ? Number(s.latestPnlPct)
        : norm.length
          ? norm[norm.length - 1][1]
          : 0;
      const tailTs = Math.max(this.nowTsNs || 0, norm.length ? norm[norm.length - 1][0] : this.simBaseNs || 0);
      if (!norm.length) {
        const baseT = this.simBaseNs || tailTs;
        norm.push([baseT, 0]);
        norm.push([Math.max(baseT + 1_000_000_000, tailTs), curPct]);
      } else if (tailTs > norm[norm.length - 1][0]) {
        norm.push([tailTs, curPct]);
      }
      if (norm[0][0] < tMin) tMin = norm[0][0];
      if (norm[norm.length - 1][0] > tMax) tMax = norm[norm.length - 1][0];
      prepared.push({ ...s, norm, curPct });
    }

    if (!Number.isFinite(tMin) || !Number.isFinite(tMax)) {
      tMin = this.simBaseNs || 0;
      tMax = tMin + 10_000_000_000;
    }
    if (this.simBaseNs > 0 && this.simBaseNs < tMin) tMin = this.simBaseNs;
    if (tMax - tMin < 5_000_000_000) tMax = tMin + 5_000_000_000;
    const tSpan = Math.max(1, tMax - tMin);

    let minPct = 0;
    let maxPct = 0;
    for (const s of prepared) {
      for (const [, p] of s.norm) {
        if (p < minPct) minPct = p;
        if (p > maxPct) maxPct = p;
      }
    }
    const rawSpan = Math.max(maxPct - minPct, 1.0);
    const yMin = Math.min(-0.35, minPct - rawSpan * 0.14);
    const yMax = Math.max(0.35, maxPct + rawSpan * 0.14);
    const ySpan = Math.max(0.5, yMax - yMin);

    const xOf = (ts) => padL + ((ts - tMin) / tSpan) * plotW;
    const yOf = (pct) => padT + ((yMax - pct) / ySpan) * plotH;

    // Horizontal % gridlines & left Y-axis labels
    const gridSteps = this.compact ? 4 : 5;
    ctx.strokeStyle = "rgba(30, 42, 59, 0.55)";
    ctx.lineWidth = 1;
    ctx.font = "9px JetBrains Mono, monospace";
    for (let g = 0; g <= gridSteps; g++) {
      const val = yMin + (ySpan * g) / gridSteps;
      const y = Math.round(yOf(val)) + 0.5;
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(padL + plotW, y);
      ctx.stroke();
      ctx.fillStyle = val > 0.05 ? "#6ee7b7" : val < -0.05 ? "#fda4af" : "#7e8fa8";
      const lbl = `${val >= 0 ? "+" : ""}${Math.abs(val) >= 10 ? val.toFixed(0) : val.toFixed(1)}%`;
      ctx.fillText(lbl, 4, y + 3);
    }

    // Emphasized 0.0% starting baseline
    const zeroY = Math.round(yOf(0)) + 0.5;
    if (zeroY >= padT && zeroY <= padT + plotH) {
      ctx.save();
      ctx.strokeStyle = "rgba(148, 163, 184, 0.55)";
      ctx.setLineDash([4, 4]);
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(padL, zeroY);
      ctx.lineTo(padL + plotW, zeroY);
      ctx.stroke();
      ctx.restore();
    }

    // Draw curves (draw non-focused first, hovered/focused last on top!)
    const focusAcct = this.hoverAccountId;
    const drawOrder = [...prepared].sort((a, b) => {
      const aF = Number(a.accountId) === focusAcct ? 1 : 0;
      const bF = Number(b.accountId) === focusAcct ? 1 : 0;
      return aF - bF;
    });

    for (const s of drawOrder) {
      const isFocused = focusAcct !== null && Number(s.accountId) === focusAcct;
      const dimmed = focusAcct !== null && !isFocused;
      ctx.save();
      ctx.globalAlpha = dimmed ? 0.22 : s.eliminated ? 0.72 : 1.0;
      ctx.strokeStyle = s.color;
      ctx.lineWidth = isFocused ? 2.6 : s.isCustom || s.isHuman ? 2.1 : 1.6;
      if (s.isHuman) ctx.setLineDash([6, 3]);
      else if (s.eliminated) ctx.setLineDash([3, 3]);
      ctx.beginPath();
      for (let i = 0; i < s.norm.length; i++) {
        const px = xOf(s.norm[i][0]);
        const py = yOf(s.norm[i][1]);
        if (i === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      }
      ctx.stroke();
      ctx.setLineDash([]);

      // Terminal live dot OR crimson liquidation ✕ marker
      const lastPt = s.norm[s.norm.length - 1];
      const lx = xOf(lastPt[0]);
      const ly = yOf(lastPt[1]);
      if (s.eliminated) {
        const liqTs = s.eliminatedTsNs > 0 ? Math.max(tMin, Math.min(tMax, s.eliminatedTsNs)) : lastPt[0];
        const liqX = xOf(liqTs);
        const liqY = yOf(this._interpReturnPct(s.norm, liqTs));
        ctx.fillStyle = "rgba(244, 63, 94, 0.25)";
        ctx.beginPath();
        ctx.arc(liqX, liqY, 6.5, 0, Math.PI * 2);
        ctx.fill();
        ctx.strokeStyle = "#f43f5e";
        ctx.lineWidth = 1.8;
        ctx.beginPath();
        ctx.moveTo(liqX - 3.2, liqY - 3.2);
        ctx.lineTo(liqX + 3.2, liqY + 3.2);
        ctx.moveTo(liqX + 3.2, liqY - 3.2);
        ctx.lineTo(liqX - 3.2, liqY + 3.2);
        ctx.stroke();
      } else {
        ctx.fillStyle = s.color;
        ctx.beginPath();
        ctx.arc(lx, ly, isFocused ? 4 : 2.8, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.restore();
    }

    // Right-edge anti-collision callout pills (sorted highest PnL% -> lowest!)
    const sortedTags = [...prepared]
      .map((s) => ({
        s,
        rawY: yOf(s.norm[s.norm.length - 1][1]),
      }))
      .sort((a, b) => a.rawY - b.rawY);

    const tagH = this.compact ? 13 : 15;
    const minGap = tagH + 2;
    const maxTags = Math.max(1, Math.min(sortedTags.length, Math.floor(plotH / minGap)));
    const shownTags = sortedTags.slice(0, maxTags);
    const minCenterY = padT + tagH / 2;
    const maxY = Math.max(minCenterY, padT + plotH - tagH / 2);
    const placedY = shownTags.map((item) => Math.max(minCenterY, Math.min(maxY, item.rawY)));
    for (let i = 1; i < placedY.length; i++) {
      if (placedY[i] - placedY[i - 1] < minGap) placedY[i] = placedY[i - 1] + minGap;
    }
    if (placedY.length && placedY[placedY.length - 1] > maxY) {
      placedY[placedY.length - 1] = maxY;
      for (let i = placedY.length - 2; i >= 0; i--) {
        if (placedY[i + 1] - placedY[i] < minGap) placedY[i] = placedY[i + 1] - minGap;
      }
      if (placedY[0] < minCenterY) placedY[0] = minCenterY;
    }

    ctx.font = this.compact ? "bold 8.8px JetBrains Mono, monospace" : "bold 9.5px JetBrains Mono, monospace";
    const tagX = padL + plotW + 6;
    const tagW = Math.max(60, W - tagX - 4);
    for (let i = 0; i < shownTags.length; i++) {
      const { s, rawY } = shownTags[i];
      const cy = placedY[i];
      const isFocused = focusAcct !== null && Number(s.accountId) === focusAcct;
      const dimmed = focusAcct !== null && !isFocused;

      ctx.save();
      ctx.globalAlpha = dimmed ? 0.32 : 1.0;
      if (Math.abs(cy - rawY) > 1.5) {
        ctx.strokeStyle = s.color;
        ctx.globalAlpha = dimmed ? 0.15 : 0.45;
        ctx.lineWidth = 0.8;
        ctx.beginPath();
        ctx.moveTo(padL + plotW, rawY);
        ctx.lineTo(tagX, cy);
        ctx.stroke();
        ctx.globalAlpha = dimmed ? 0.32 : 1.0;
      }

      const boxY = cy - tagH / 2;
      ctx.fillStyle = isFocused ? "rgba(30, 41, 59, 0.96)" : s.eliminated ? "rgba(244, 63, 94, 0.16)" : "rgba(15, 23, 42, 0.9)";
      ctx.strokeStyle = isFocused ? "#e2e8f0" : s.eliminated ? "rgba(244, 63, 94, 0.65)" : s.color;
      ctx.lineWidth = isFocused ? 1.2 : 0.8;
      ctx.fillRect(tagX, boxY, tagW, tagH);
      ctx.strokeRect(tagX, boxY, tagW, tagH);

      ctx.fillStyle = s.eliminated ? "#f43f5e" : s.color;
      ctx.fillRect(tagX, boxY, 3, tagH);

      const dispPct = Math.abs(s.curPct) < 0.05 ? 0 : s.curPct;
      const pctStr = s.eliminated ? "LIQ" : `${dispPct >= 0 ? "+" : ""}${dispPct.toFixed(1)}%`;
      const pctW = ctx.measureText(pctStr).width;
      const nameMaxW = Math.max(24, tagW - pctW - 12);
      let nameTxt = s.shortTag ? `${s.label}·${s.shortTag}` : s.label;
      while (nameTxt.length > 3 && ctx.measureText(nameTxt).width > nameMaxW) {
        nameTxt = `${nameTxt.slice(0, -2)}…`;
      }

      ctx.fillStyle = s.eliminated ? "#fda4af" : "#e2e8f0";
      ctx.fillText(nameTxt, tagX + 6, cy + 3);
      ctx.fillStyle = s.eliminated ? "#fb7185" : s.curPct >= 0 ? "#34d399" : "#fb7185";
      ctx.fillText(pctStr, tagX + tagW - pctW - 4, cy + 3);
      ctx.restore();

      this._labelHitboxes.push({ x: tagX, y: boxY, w: tagW, h: tagH, accountId: Number(s.accountId) });
    }

    // Bottom X-axis time ticks
    ctx.fillStyle = "#64748b";
    ctx.font = "9px JetBrains Mono, monospace";
    const tSlots = this.compact ? 4 : 6;
    for (let k = 0; k <= tSlots; k++) {
      const ts = tMin + (tSpan * k) / tSlots;
      const tx = xOf(ts);
      const lbl = this._fmtRelTime(ts);
      const tw = ctx.measureText(lbl).width;
      ctx.fillText(lbl, Math.max(padL, Math.min(padL + plotW - tw, tx - tw / 2)), H - 5);
    }

    // Interactive Hover Crosshair + Ranked Snapshot HUD inside plot area
    if (
      this.hoverX !== null &&
      this.hoverX >= padL &&
      this.hoverX <= padL + plotW &&
      this.hoverAccountId === null
    ) {
      const hoverTs = tMin + ((this.hoverX - padL) / plotW) * tSpan;
      ctx.save();
      ctx.strokeStyle = "rgba(56, 189, 248, 0.5)";
      ctx.setLineDash([2, 3]);
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(this.hoverX, padT);
      ctx.lineTo(this.hoverX, padT + plotH);
      ctx.stroke();
      ctx.setLineDash([]);

      const snapshot = prepared
        .map((s) => ({
          s,
          pct: this._interpReturnPct(s.norm, hoverTs),
        }))
        .sort((a, b) => b.pct - a.pct);

      for (const item of snapshot) {
        ctx.fillStyle = item.s.color;
        ctx.beginPath();
        ctx.arc(this.hoverX, yOf(item.pct), 3, 0, Math.PI * 2);
        ctx.fill();
      }

      const maxRows = this.compact ? Math.min(6, snapshot.length) : Math.min(10, snapshot.length);
      const rowH = 13;
      const boxW = 166;
      const boxH = 17 + maxRows * rowH + 4;
      const placeLeft = this.hoverX + 12 + boxW > padL + plotW;
      const bx = placeLeft ? Math.max(padL + 4, this.hoverX - boxW - 10) : this.hoverX + 10;
      const by = padT + 4;

      ctx.fillStyle = "rgba(10, 15, 24, 0.94)";
      ctx.strokeStyle = "rgba(56, 189, 248, 0.55)";
      ctx.lineWidth = 1;
      ctx.fillRect(bx, by, boxW, boxH);
      ctx.strokeRect(bx, by, boxW, boxH);

      ctx.font = "bold 9px JetBrains Mono, monospace";
      ctx.fillStyle = "#7dd3fc";
      ctx.fillText(`🏁 ${this._fmtRelTime(hoverTs)}`, bx + 6, by + 12);

      ctx.font = "9px JetBrains Mono, monospace";
      for (let i = 0; i < maxRows; i++) {
        const { s, pct } = snapshot[i];
        const ry = by + 24 + i * rowH;
        ctx.fillStyle = s.color;
        ctx.fillRect(bx + 6, ry - 6, 5, 5);
        ctx.fillStyle = "#e2e8f0";
        const nm = s.label.length > 13 ? `${s.label.slice(0, 12)}…` : s.label;
        ctx.fillText(nm, bx + 14, ry);
        const pStr = `${pct >= 0 ? "+" : ""}${pct.toFixed(2)}%`;
        const pw = ctx.measureText(pStr).width;
        ctx.fillStyle = pct >= 0 ? "#34d399" : "#fb7185";
        ctx.fillText(pStr, bx + boxW - pw - 6, ry);
      }
      ctx.restore();
    }

    ctx.restore();
    if (this.hoverX !== null && this.hoverY !== null) {
      this._refreshHoverHitbox();
    }
    this._dirty = false;
  }
}
