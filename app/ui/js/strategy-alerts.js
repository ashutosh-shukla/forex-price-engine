/* The API cursor is durable. Hydration and reconnect backlogs stay visible and silent. */
class StrategyEventFeed {
  constructor() {
    this.cursor = null;
    this.rows = [];
    this.recovering = true;
  }

  interrupted() { this.recovering = true; }

  accept(page, now) {
    const latest = this.cursor;
    const records = Array.isArray(page.events) ? page.events : [];
    const news = records.filter(event => Number.isSafeInteger(event.cursor) &&
      (latest === null || event.cursor > latest));
    const byCursor = new Map(this.rows.map(event => [event.cursor, event]));
    for (const event of news) byCursor.set(event.cursor, event);
    this.rows = [...byCursor.values()].sort((a, b) => b.cursor - a.cursor).slice(0, 120);
    if (Number.isSafeInteger(page.cursor)) this.cursor = Math.max(this.cursor || 0, page.cursor);
    const sound = !this.recovering && latest !== null && !page.has_more;
    this.recovering = Boolean(page.has_more);
    return sound ? news.filter(event => now - event.ts_ms <= 15000 && event.ts_ms <= now + 2000) : [];
  }
}

const strategyTones = {
  WATCH: [440], CONFIRMED: [500, 600], ENTRY_READY: [660, 830, 990],
  WARNING: [740, 440], PROTECT_PENDING: [520, 520], PROTECTED: [520, 780],
  EXIT: [700, 520, 340], BOX_FORMED: [390, 490], BREAKOUT: [480, 650, 770],
  HOLDING: [480, 550], FAKEOUT: [780, 500, 330], EXTENSION: [610, 800, 920],
  AGAINST_BIAS: [620, 360], EXPIRED: [365, 315], CONTINUATION_STATUS: [410, 475]
};

class StrategySounds {
  constructor() {
    this.context = null;
    this.enabled = false;
    this.release = null;
  }

  async enable() {
    const Audio = window.AudioContext || window.webkitAudioContext;
    if (!Audio) throw new Error("Audio is unavailable in this browser.");
    this.context = this.context || new Audio();
    await this.context.resume();
    if (this.context.state !== "running") throw new Error("Allow audio for this page and try again.");
    // Only one overview tab should announce the same transition.
    if (navigator.locks) {
      const granted = await new Promise((resolve, reject) => {
        navigator.locks.request("price-engine-strategy-audio", {ifAvailable: true}, lock => {
          resolve(Boolean(lock));
          if (lock) return new Promise(done => { this.release = done; });
        }).catch(reject);
      });
      if (!granted) throw new Error("Another strategy tab already has sound enabled.");
    }
    this.enabled = true;
    this.play([{kind: "WATCH"}]);
  }

  disable() {
    this.enabled = false;
    if (this.release) this.release();
    this.release = null;
    if (this.context) { this.context.close().catch(() => {}); this.context = null; }
  }

  play(events) {
    if (!this.enabled || !this.context || this.context.state !== "running") return;
    const kinds = [...new Set(events.map(event => event.kind))];
    let start = this.context.currentTime + 0.02;
    for (const kind of kinds) {
      const frequencies = strategyTones[kind];
      if (!frequencies) continue;
      for (const hz of frequencies) {
        const oscillator = this.context.createOscillator();
        const gain = this.context.createGain();
        oscillator.frequency.value = hz;
        gain.gain.setValueAtTime(0.001, start);
        gain.gain.exponentialRampToValueAtTime(0.10, start + 0.012);
        gain.gain.exponentialRampToValueAtTime(0.001, start + 0.105);
        oscillator.connect(gain);
        gain.connect(this.context.destination);
        oscillator.start(start);
        oscillator.stop(start + 0.115);
        oscillator.onended = () => { oscillator.disconnect(); gain.disconnect(); };
        start += 0.14;
      }
      start += 0.16;
    }
  }
}

if (typeof module !== "undefined") module.exports = {StrategyEventFeed, StrategySounds, strategyTones};
