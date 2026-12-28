// WebAudio 音效（从 legacy 沿用）——纯前端合成，无外部资源，CSP 干净。
export const SFX: any = {
  ctx: null as any,
  muted: false,
  init() {
    try {
      if (!this.ctx) this.ctx = new ((window as any).AudioContext || (window as any).webkitAudioContext)();
      if (this.ctx.state === "suspended") this.ctx.resume();
    } catch {}
  },
  v(freq: number, dur: number, vol: number, type?: string, cut?: number, delay?: number) {
    if (this.muted || !this.ctx) return;
    const ctx = this.ctx, t0 = ctx.currentTime + (delay || 0);
    const o = ctx.createOscillator(), g = ctx.createGain(), f = ctx.createBiquadFilter();
    o.type = type || "sine"; o.frequency.value = freq;
    f.type = "lowpass"; f.frequency.value = cut || 1800; f.Q.value = 0.6;
    g.gain.setValueAtTime(0.0001, t0);
    g.gain.linearRampToValueAtTime(vol, t0 + 0.022);
    g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
    o.connect(f); f.connect(g); g.connect(ctx.destination);
    o.start(t0); o.stop(t0 + dur + 0.06);
  },
  hover() { this.v(440, 0.05, 0.011, "sine", 1300); },
  open() { this.v(587, 0.16, 0.038, "triangle", 1700); this.v(293, 0.2, 0.022, "sine", 1100); },
  close() { this.v(392, 0.16, 0.03, "sine", 1300); this.v(196, 0.2, 0.018, "sine", 900); },
  enter() { this.v(330, 0.42, 0.04, "triangle", 1500); this.v(440, 0.5, 0.028, "sine", 1700, 0.1); this.v(165, 0.6, 0.024, "sine", 700); },
  ping() { this.v(784, 0.09, 0.009, "sine", 2200); },
  wake(i: number) { const s = [330, 392, 494, 587, 660]; const f = s[i] || 440; this.v(f, 0.5, 0.032, "triangle", 1400); this.v(f * 1.006, 0.5, 0.022, "sine", 1400); this.v(f / 2, 0.62, 0.018, "sine", 600); },
  chime() { [262, 330, 392].forEach((f, k) => { this.v(f, 1.5, 0.028, "sine", 1300, k * 0.05); this.v(f * 2, 1.2, 0.01, "sine", 1900, k * 0.05); }); },
  toggle() { this.v(this.muted ? 392 : 523, 0.12, 0.028, "sine", 1500); },
};
