/**
 * Deterministic .swanreplay Timeline Scrubber & Playback Controller.
 */

export class ReplayController {
  constructor({ onReset, onEvent, onStatus }) {
    this.onReset = onReset;
    this.onEvent = onEvent;
    this.onStatus = onStatus;
    this.bundle = null;
    this.playing = false;
    this.speed = 1.0;
    this.currentTsNs = 0;
    this.cursor = 0;
    this._lastWallMs = 0;
    this._raf = null;
    this._loadSeq = 0;
    this._abortCtrl = null;
  }

  cancelPendingLoad() {
    this._loadSeq += 1;
    if (this._abortCtrl) {
      try {
        this._abortCtrl.abort();
      } catch (_) {}
      this._abortCtrl = null;
    }
  }

  async fetchReplayList() {
    const res = await fetch("/api/replays");
    if (!res.ok) return [];
    const data = await res.json();
    return data.replays || [];
  }

  async loadReplay(relId) {
    this.pause();
    this.cancelPendingLoad();
    const mySeq = this._loadSeq;
    const ctrl = new AbortController();
    this._abortCtrl = ctrl;
    const res = await fetch(`/api/replay?file=${encodeURIComponent(relId)}`, { signal: ctrl.signal });
    if (mySeq !== this._loadSeq) return null;
    if (!res.ok) {
      throw new Error(`Failed to load replay: ${relId}`);
    }
    const parsed = await res.json();
    if (mySeq !== this._loadSeq) return null;
    this.bundle = parsed;
    this.seekRatio(0);
    return this.bundle;
  }

  play() {
    if (!this.bundle) return;
    if (this.currentTsNs >= this.bundle.end_ts_ns) {
      this.seekRatio(0);
    }
    this.playing = true;
    this._lastWallMs = performance.now();
    this._tick();
    this._emitStatus();
  }

  pause() {
    this.playing = false;
    if (this._raf !== null) {
      cancelAnimationFrame(this._raf);
      this._raf = null;
    }
    this._emitStatus();
  }

  togglePlay() {
    if (this.playing) this.pause();
    else this.play();
  }

  setSpeed(speed) {
    this.speed = Math.max(0.1, Number(speed) || 1.0);
  }

  seekRatio(ratio) {
    if (!this.bundle) return;
    const clamped = Math.max(0, Math.min(1, Number(ratio) || 0));
    const base = this.bundle.base_ts_ns;
    const end = this.bundle.end_ts_ns;
    const targetTs = Math.round(base + (end - base) * clamped);

    this.onReset();
    this.cursor = 0;
    this.currentTsNs = targetTs;
    const events = this.bundle.events || [];
    while (this.cursor < events.length && events[this.cursor].sim_ts_ns <= targetTs) {
      const ev = events[this.cursor++];
      this.onEvent(ev.type, ev.data, true);
    }
    this._emitStatus();
  }

  _tick() {
    if (!this.playing || !this.bundle) return;
    const now = performance.now();
    const dtMs = Math.min(100, now - this._lastWallMs);
    this._lastWallMs = now;

    this.currentTsNs += Math.round(dtMs * 1e6 * this.speed);
    const events = this.bundle.events || [];
    while (this.cursor < events.length && events[this.cursor].sim_ts_ns <= this.currentTsNs) {
      const ev = events[this.cursor++];
      this.onEvent(ev.type, ev.data, false);
    }

    if (this.currentTsNs >= this.bundle.end_ts_ns) {
      this.currentTsNs = this.bundle.end_ts_ns;
      this.playing = false;
      this._emitStatus();
      return;
    }

    this._emitStatus();
    this._raf = requestAnimationFrame(() => this._tick());
  }

  _emitStatus() {
    if (!this.bundle) return;
    const base = this.bundle.base_ts_ns;
    const span = Math.max(1, this.bundle.end_ts_ns - base);
    const ratio = Math.max(0, Math.min(1, (this.currentTsNs - base) / span));
    this.onStatus({
      playing: this.playing,
      ratio,
      elapsedSec: (this.currentTsNs - base) / 1e9,
      durationSec: span / 1e9,
    });
  }
}
