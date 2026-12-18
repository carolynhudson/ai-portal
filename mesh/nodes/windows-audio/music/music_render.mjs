// music_render.mjs -- the P2.5 pattern-music renderer (promoted from the proven spike,
// C:\forge\music\spike\spike_render.mjs; wiring laws in memory #443, bench #90).
//
// Pattern in, RAW WAV out. This renderer owns NO loudness law: it renders raw and the
// audio door (kit tools\audio_mcp.py) does the repair, the loudness landing, the
// ceiling, and the gates - the same division the whole forge runs on (a filter inside
// the graph cannot be measured; the door measures everything).
//
// Usage:
//   node music_render.mjs --spec spec.json --out out.wav --report report.json
// spec (JSON):
//   {
//     "mode": "strudel" | "manual",     // strudel = superdough worklets; manual = own graph
//     "mini": "saw*2",                  // shorthand for one track
//     "tracks": [{ "mini": "...", "fx": {room: 4}, "gain": 0.8 }],
//     "cps": 2, "seconds": 8, "sr": 48000,
//     "seed": 12345,                    // manual mode: seeded noise (deterministic render)
//     "fx": { "delay_wet": 0.35, "delay_time": 0.25, "feedback": 0.3 },  // manual bus FX
//     "instruments": { "name": "C:/path/forge_render.wav" }              // manual mode
//   }
//
// Laws baked in (all measured in the spike):
// - Offline law: CDN sample-pack names (bd, sn, ...) are REFUSED by name - they are
//   sample names whose packs live on the strudel CDN, and this lane fetches nothing.
// - mini 1.3 grammar: single-element stutter is 'x(4,1)'; 'x(4)' is a parse error.
//   Suffix values arrive as ['name', n] arrays: in manual mode n is SEMITONES on the
//   instrument (playbackRate 2^(n/12)).
// - renderPatternAudio(pattern, cps, begin, end, sampleRate, ...) POSITIONAL; its only
//   output channel is a browser download Blob -> capture via URL.createObjectURL.
// - registerSynthSounds() + resetGlobalEffects() at entry = per-render effect state
//   (kills the measured cross-context FX-bus warning).
// - OfflineAudioContext.prototype.suspend = undefined forces strudel's whole-render
//   (Firefox) path; node-web-audio-api's suspend throws InvalidStateError offline.
import { readFileSync, writeFileSync, mkdirSync } from 'node:fs';
import { dirname } from 'node:path';
import './dom_shim.mjs';

function arg(name, dflt) {
  const i = process.argv.indexOf('--' + name);
  return i > 0 && process.argv[i + 1] ? process.argv[i + 1] : dflt;
}
const SPEC = JSON.parse(readFileSync(arg('spec'), 'utf8'));
const OUT = arg('out');
const REPORT = arg('report');
const SR = +(SPEC.sr || 48000);
const SECONDS = +(SPEC.seconds || 8);
const CPS = +(SPEC.cps || 2);
const MODE = SPEC.mode || 'strudel';

const report = {
  ok: false, mode: MODE, cps: CPS, seconds: SECONDS, sr: SR,
  events: 0, sounds: [], notes: [], errors: [],
};
function finish(code) {
  report.ok = code === 0 && !!report.bytes;
  mkdirSync(dirname(REPORT), { recursive: true });
  writeFileSync(REPORT, JSON.stringify(report, null, 2));
  process.exit(code);
}

// The offline law. These are sample-pack sound names; the packs are CDN files, and
// the lane never goes online. Registered instruments (forge wavs) and registered
// synths (saw/sine/...) are the offline instruments.
const CDN_NAMES = new Set(['bd', 'sn', 'hh', 'cp', 'crash', 'casio', 'mtown', 'afu',
  'drums', 'bass', 'guitar', 'piano', 'vi', 'strings', 'metal', 'wood', 'click',
  'pop', 'flex', 'vox', 'j-glass', 'can', 'bell', 'gtr']);

await import('node-web-audio-api/polyfill.js');
const nwa = await import('node-web-audio-api');
if (nwa.OfflineAudioContext && nwa.OfflineAudioContext.prototype) {
  nwa.OfflineAudioContext.prototype.suspend = undefined; // whole-render path
}
const core = await import('@strudel/core');
const mini = await import('@strudel/mini');
const wa = await import('@strudel/webaudio');

const tracks = (Array.isArray(SPEC.tracks) && SPEC.tracks.length)
  ? SPEC.tracks
  : (SPEC.mini ? [{ mini: SPEC.mini }] : []);
if (!tracks.length) { report.errors.push('spec needs mini or tracks'); finish(1); }

function trackPat(t) {
  let p;
  try {
    p = mini.mini(String(t.mini));
  } catch (e) {
    report.errors.push('[mini] ' + String(e.message).slice(0, 160));
    return null;
  }
  const fx = t.fx || {};
  for (const k of Object.keys(fx)) {
    if (typeof p[k] !== 'function') { report.errors.push('fx not available on pattern: ' + k); continue; }
    p = p[k](fx[k]);
  }
  if (t.gain != null && typeof p.gain === 'function') p = p.gain(+t.gain);
  return p;
}
const pats = tracks.map(trackPat);
if (report.errors.length) finish(1);

function eventsOf(pat) {
  const nameOf = (v) => {
    // Hap values wear clothes: bare string, ['name', semitones] from the :suffix,
    // and FX/gain wrappers nest them ({v: ['smith',2], gain:.7} after .gain()).
    // Deep-scan (depth 3) for the first string = the sound name; the suffix is a
    // number riding beside it (array index 1, or .note on lifted note objects).
    let sound = null, suffix = null;
    const walk = (o, d) => {
      if (sound) return;
      if (typeof o === 'string') { sound = o; return; }
      if (Array.isArray(o)) {
        for (const x of o) { walk(x, d + 1); if (sound) { if (suffix == null && typeof o[1] === 'number') suffix = o[1]; return; } }
        return;
      }
      if (o && typeof o === 'object' && d < 3) {
        for (const k of ['sound', 's', 'v']) { if (o[k] != null) { walk(o[k], d + 1); if (sound) return; } }
        for (const x of Object.values(o)) { walk(x, d + 1); if (sound) return; }
      }
    };
    walk(v, 0);
    if (v && typeof v === 'object') {
      if (Array.isArray(v) && typeof v[1] === 'number') suffix = v[1];
      else if (typeof v.note === 'number') suffix = v.note;
      else if (Array.isArray(v.v) && typeof v.v[1] === 'number') suffix = v.v[1];
    }
    return { sound: sound || '?', suffix };
  };
  const arcs = pat.queryArc(0, SECONDS);
  return arcs.map((a) => {
    const sp = a.part || a.whole || {};
    const n = nameOf(a.value);
    return { t: Number(sp.begin), sound: n.sound, suffix: Number.isFinite(n.suffix) ? n.suffix : null };
  }).filter((e) => Number.isFinite(e.t) && e.t >= 0 && e.t < SECONDS);
}
let events = [];
try {
  events = eventsOf(pats.length === 1 ? pats[0] : core.stack(...pats));
} catch (e) { report.errors.push('queryArc: ' + String(e.message).slice(0, 150)); finish(1); }
report.events = events.length;
report.sounds = [...new Set(events.map((e) => e.sound))].sort();
report.events_sample = events.slice(0, 200);

const cdn = report.sounds.filter((s) => CDN_NAMES.has(s));
if (cdn.length) {
  report.errors.push('offline law: CDN sample-pack names are not rendered offline: '
    + cdn.join(',') + ' - use registered instruments (manual mode) or registered synths (saw, sine)');
  finish(1);
}
if (!events.length) { report.errors.push('the pattern produced no events in ' + SECONDS + 's'); finish(1); }

function measureWavBytes(wav) {
  let peak = 0, sumsq = 0, count = 0;
  for (let o = 44; o + 1 < wav.length; o += 2) {
    const v = wav.readInt16LE(o) / 32768;
    if (Math.abs(v) > peak) peak = Math.abs(v);
    sumsq += v * v; count++;
  }
  return {
    bytes: wav.length, seconds: +(count / 2 / SR).toFixed(3),
    peak_dbfs: +(20 * Math.log10(Math.max(peak, 1e-9))).toFixed(2),
    rms_dbfs: +(20 * Math.log10(Math.max(Math.sqrt(sumsq / count), 1e-9))).toFixed(2),
  };
}

// IEEE float WAV: no int16 clamp loss on a hot raw render (the door's repair sees
// the real peaks; the strudel path's own encoder is int16, its raws are tame).
function writeFloatWav(buf, path) {
  const nch = Math.min(2, buf.numberOfChannels);
  const n = buf.length;
  const chans = [];
  for (let c = 0; c < nch; c++) { const ch = new Float32Array(n); buf.copyFromChannel(ch, c); chans.push(ch); }
  const pcm = Buffer.alloc(n * nch * 4);
  let peak = 0, sumsq = 0, count = 0, off = 0;
  for (let i = 0; i < n; i++) {
    for (let c = 0; c < nch; c++) {
      const v = chans[c][i];
      if (Math.abs(v) > peak) peak = Math.abs(v);
      sumsq += v * v; count++;
      pcm.writeFloatLE(v, off); off += 4;
    }
  }
  const hdr = Buffer.alloc(44);
  hdr.write('RIFF', 0); hdr.writeUInt32LE(36 + pcm.length, 4); hdr.write('WAVE', 8);
  hdr.write('fmt ', 12); hdr.writeUInt32LE(16, 16); hdr.writeUInt16LE(3, 20);
  hdr.writeUInt16LE(nch, 22); hdr.writeUInt32LE(SR, 24); hdr.writeUInt32LE(SR * nch * 4, 28);
  hdr.writeUInt16LE(nch * 4, 32); hdr.writeUInt16LE(32, 34);
  hdr.write('data', 36); hdr.writeUInt32LE(pcm.length, 40);
  writeFileSync(path, Buffer.concat([hdr, pcm]));
  return {
    bytes: 44 + pcm.length, seconds: +(n / SR).toFixed(3),
    peak_dbfs: +(20 * Math.log10(Math.max(peak, 1e-9))).toFixed(2),
    rms_dbfs: +(20 * Math.log10(Math.max(Math.sqrt(sumsq / count), 1e-9))).toFixed(2),
  };
}

if (MODE === 'strudel') {
  const withS = (p) => (typeof p.s === 'function' ? p.s() : p);
  const pat = pats.length === 1 ? withS(pats[0]) : core.stack(...pats.map(withS));
  try { if (typeof wa.registerSynthSounds === 'function') { wa.registerSynthSounds(); report.notes.push('registerSynthSounds ok'); } } catch (e) { report.errors.push('registerSynthSounds: ' + String(e.message).slice(0, 120)); }
  try { if (typeof wa.resetGlobalEffects === 'function') { wa.resetGlobalEffects(); report.notes.push('resetGlobalEffects ok'); } } catch (e) { report.errors.push('resetGlobalEffects: ' + String(e.message).slice(0, 120)); }
  if (report.errors.length) finish(1);
  let captured = null;
  globalThis.URL.createObjectURL = (blob) => { captured = blob; return 'blob:music-capture'; };
  globalThis.URL.revokeObjectURL = () => {};
  try {
    await wa.renderPatternAudio(pat, CPS, 0, SECONDS, SR);
  } catch (e) { report.errors.push('renderPatternAudio: ' + String(e.message).slice(0, 200)); finish(1); }
  if (!captured) { report.errors.push('render produced no WAV blob (createObjectURL capture empty)'); finish(1); }
  const wav = Buffer.from(await captured.arrayBuffer());
  mkdirSync(dirname(OUT), { recursive: true });
  writeFileSync(OUT, wav);
  Object.assign(report, measureWavBytes(wav), { encoded: 'int16(strudel)' });
  finish(0);
}

// ---- manual mode: own OfflineAudioContext graph; registered forge samples as
// instruments; seeded noise (the render is reproducible from (spec, seed)). ----
function lcg(seed) {
  let s = (seed >>> 0) || 1;
  return () => { s = (Math.imul(s, 1664525) + 1013904223) >>> 0; return s / 4294967296; };
}
try {
  const ctx = new nwa.OfflineAudioContext(2, Math.ceil(SR * SECONDS), SR);
  const fxSpec = SPEC.fx || {};
  const wetAmt = fxSpec.delay_wet == null ? 0 : +fxSpec.delay_wet;
  const dry = new nwa.GainNode(ctx, { gain: 1.0 });
  dry.connect(ctx.destination);
  let sendBus = null;
  if (wetAmt > 0) {
    const delay = new nwa.DelayNode(ctx, { delayTime: +(fxSpec.delay_time || 0.25) });
    const fb = new nwa.GainNode(ctx, { gain: +(fxSpec.feedback == null ? 0.3 : fxSpec.feedback) });
    const wet = new nwa.GainNode(ctx, { gain: wetAmt });
    delay.connect(fb); fb.connect(delay); delay.connect(wet); wet.connect(ctx.destination);
    sendBus = new nwa.GainNode(ctx, { gain: 1.0 });
    sendBus.connect(delay);
  }
  const rnd = lcg(+(SPEC.seed || 0) || 1);
  let noiseBuf = null;
  const noise = (durS) => {
    if (noiseBuf && noiseBuf.duration >= durS) return noiseBuf;
    noiseBuf = new nwa.AudioBuffer({ numberOfChannels: 1, length: Math.floor(SR * Math.max(durS, 0.5)), sampleRate: SR });
    const d = noiseBuf.getChannelData(0);
    for (let i = 0; i < d.length; i++) d[i] = rnd() * 2 - 1;
    return noiseBuf;
  };
  const inst = SPEC.instruments || {};
  const bufCache = {};
  for (const path of Object.values(inst)) {
    try {
      const raw = readFileSync(path);
      bufCache[path] = await ctx.decodeAudioData(raw.buffer.slice(raw.byteOffset, raw.byteOffset + raw.byteLength));
      report.notes.push('decoded ' + path.split(/[\\/]/).pop() + ' ' + bufCache[path].duration.toFixed(3) + 's');
    } catch (e) { report.errors.push('decode failed ' + path + ': ' + String(e.message).slice(0, 120)); }
  }
  if (report.errors.length) finish(1);
  let scheduled = 0;
  for (const ev of events) {
    const t = ev.t;
    const rate = Math.pow(2, (ev.suffix || 0) / 12);
    const g = new nwa.GainNode(ctx, { gain: 1.0 });
    g.connect(dry);
    if (sendBus) g.connect(sendBus);
    if (ev.sound === 'kick') {
      const osc = new nwa.OscillatorNode(ctx, { type: 'sine' });
      osc.connect(g);
      osc.frequency.setValueAtTime(150, t);
      osc.frequency.exponentialRampToValueAtTime(Math.max(20, 45 / rate), t + 0.08);
      g.gain.setValueAtTime(0.9, t);
      g.gain.exponentialRampToValueAtTime(0.001, t + 0.22);
      osc.start(t); osc.stop(t + 0.25); scheduled++;
    } else if (ev.sound === 'snare') {
      const src = new nwa.AudioBufferSourceNode(ctx, { buffer: noise(0.5), playbackRate: rate });
      src.connect(g);
      g.gain.setValueAtTime(0.5, t);
      g.gain.exponentialRampToValueAtTime(0.001, t + 0.15);
      src.start(t); src.stop(t + 0.2); scheduled++;
    } else if (ev.sound === 'hat') {
      const src = new nwa.AudioBufferSourceNode(ctx, { buffer: noise(0.5), playbackRate: Math.min(4, rate * 2) });
      src.connect(g);
      g.gain.setValueAtTime(0.22, t);
      g.gain.exponentialRampToValueAtTime(0.001, t + 0.05);
      src.start(t); src.stop(t + 0.06); scheduled++;
    } else if (inst[ev.sound] && bufCache[inst[ev.sound]]) {
      const src = new nwa.AudioBufferSourceNode(ctx, { buffer: bufCache[inst[ev.sound]], playbackRate: rate });
      src.connect(g);
      src.start(t); scheduled++;
    } else {
      report.errors.push('instrument not registered: ' + ev.sound
        + ' (registered: ' + (Object.keys(inst).join(',') || 'none') + '; built-ins: kick, snare, hat)');
      continue;
    }
  }
  report.scheduled = scheduled;
  if (report.errors.length) { report.errors = [...new Set(report.errors)]; finish(1); }
  const buf = await ctx.startRendering();
  mkdirSync(dirname(OUT), { recursive: true });
  Object.assign(report, writeFloatWav(buf, OUT), { encoded: 'float32(own-graph)' });
  finish(0);
} catch (e) {
  report.errors.push('manual graph: ' + String(e.message).slice(0, 200));
  finish(1);
}
