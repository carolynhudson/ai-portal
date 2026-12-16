# Guild Master SFX - the audio forge consumer pack

The Guild Master game concept consumes the audio forge through the mesh.
This pack is the recipe card: what to ask the door for, how to read its
answer, and how to report an issue so the forge can fix it, not guess.
Canonical copy: `C:\forge\kit\audio\GUILD_MASTER.md` (kit source; the
Workroom bench `audio-forge` posts mirror it).

## The door (one door, one token)

    mesh_call door=rainbowblock/audio-mcp tool=audio_generate args={...}

Omit `args` and the door returns its inputSchema. The row lives in
`mesh_services node=rainbowblock` (state: running). The door: 15 tools.

| tool | what it is |
|---|---|
| audio_generate | render: `prompt, kind, seconds, loop, room, distance_m, lufs, seed, arm, layers[], events[]` |
| audio_edit | deterministic DSP chain on a file (declick, declip, drc, mix_level, extend_tail, inpaint, true_peak_limit; 51 measured ops, each ships its own `op_reports` line) |
| audio_analyze / audio_compare | measure one file / the before-after pair |
| audio_loop | close a loop with the seam law |
| audio_caps | THE NUMBERS: ladder, contract, ceiling, rooms, prompt law - read first, the door owns every loudness number, consumers own none |
| audio_laws / audio_ops / audio_validate_spec | the published laws, the measured op table, spec self-check |
| audio_replay | 0-GPU replay of a door render (the forge's reproduction lane) |
| audio_getfile | fetch the bytes of a rendered file |
| audio_free / audio_health | engine state, VRAM, lease |

## Contract and ladders (from audio_caps - verify there, numbers move)

48 kHz PCM_16; one-shots mono, loops stereo. Ceiling **-0.9 dBFS true
peak** (the door enforces `true_peak_limit`; the shipped set runs 0 HARD).
Per-kind loudness ladder: combat -15, shout -15, spell -16, die -16,
loot -18, step -17, stairs -19, rustle -21, ambient -22 LUFS (spread 1 dB).
Rooms: cave, forest, hallway, lab, room_large, room_small, tavern.

## One-shot recipes (measured prompts - these render PASS on the shipped arm)

Ask free-form: `audio_generate prompt="<the line>" kind=<kind> seconds=<s> seed=<n>`.
Name the SOURCES, not the register (the prompt law). The shipped prompts
below are the measured ones; reuse them verbatim first, vary them second.

| id | kind | s | the measured prompt |
|---|---|---|---|
| sword_block | combat | 0.7 | two steel sword blades clashing in a block, a bright metallic ping with a short sharp ring and a quick slap, the ring damped fast, single block, close |
| sword_miss_whoosh | combat | 0.5 | a sword swinging through the air and missing, a fast clean whoosh with a light whistling tail, single swing, close |
| missile_cast | spell | 0.9 | a magic missile being cast, an electric crackle burst with a sharp wooden knock, sparks flying, a crisp whip crack, loud and forward, short, close, fantasy |
| missile_impact | spell | 0.5 | a magic missile hitting its target, a crisp snare-like snap crack, a short woody knock, a tight burst of sizzling sparks with a brief settling tail, a small pop of air, loud and forward, single impact, close, fantasy |
| goblin_attack | shout | 0.8 | a goblin screeching in attack, aggressive high guttural cry, short, piercing |
| goblin_hurt | shout | 0.7 | a goblin yelping in pain after taking a hit, a short high guttural cry cut short with a body thud under it, single, close |
| troll_die | die | 2.6 | a large troll dying, a deep guttural groan falling in pitch with heavy body rumbles, long, close |
| stairs_stone | stairs | 2.6 | deep grinding rumble of huge stone stairs shifting underground, rock on rock, slow |

Accepted vocabulary (35 rows, the P0.3b listening set, all PASS): step_walk
step_run step_sneak step_walk_pair; sword_hit_monster sword_miss_whoosh
sword_clash_shield sword_block mon_small_hit_weapon mon_large_hit_weapon;
missile_cast missile_impact heal_cast fireball_cast fireball_impact
mon_small_hit_spell mon_large_hit_spell; adv_hurt_light adv_hurt_heavy
goblin_attack goblin_hurt troll_idle troll_attack troll_hurt; goblin_die
troll_die die_armor; loot_chest; goblin_idle rustle_rats; stairs_stone;
amb_dungeon amb_cave amb_tavern amb_forest. Ask a row by name and the door
measures it against the same laws.

## Layered recipes (the recipes the owner's ears asked for)

`audio_generate layers=[...]` - each layer: `{name, prompt, offset_s,
gain_db, distance_m, seconds, ops[]}`. These are the tuned designs;
**they are arm-A designs** - arm B/C lands the hearth-style takes over
full scale and the door REFUSES those renders honestly (that is the
render-loudness law, not a bug: the answer is a louder generation).

- **adv_hurt_heavy** (shout, 1.2 s): layer `crunch` (a heavy sickening
  crunch of a body being struck hard, meat and leather and ribs, dense low
  mid impact, single blow, close, dry, no voice, no metal, no sword) at
  0.0 s, gain 0, shelf_high fc 3500 +6; layer `grunt` (one man's sharp
  pained grunt, an errgh exhale of pain, a single short voiced effort, mid
  voice, close, dry, non verbal) at 0.5 s, gain +2.
- **adv_hurt_light** (shout, 0.6 s): `thwack` (a soft dull thwack of a
  padded glove hitting leather armour, muffled light impact, single hit,
  close, dry, no metal) 0.0 s +1.5; `mmph` (one person's suppressed grunt,
  a closed-mouth mmpf of mild pain, short soft voiced exhale) 0.28 s 0.
- **sword_hit_monster** (combat, 0.6 s): `clang` (a short dampened steel
  clang, a sword blade's flat striking a target, brief metallic bite with
  no long ring) 0.0 s +3, shelf_high fc 4000 +9; `thwack` (a dull dense
  thwack of a blade landing on hide and flesh, mid impact with no wet
  splatter) 0.03 s 0, eq_peak fc 320 +2.5 q 0.6.
- **sword_clash_shield** (combat, 0.7 s): `clang` (a sharp short dampened
  clang of steel hitting an iron shield boss, brief metallic bite, no long
  ring) 0.0 s +2.5 + shelf_high fc 2000 +12; `thunk` (a short wooden thunk
  of a wooden shield absorbing a blow, dense wood impact, low mid knock)
  0.03 s 0 + shelf_high fc 2000 +12.
- **step_walk** (step, 0.5 s): `body` (one firm boot step on a stone floor,
  the low body of the sole landing, dry, close, no gravel) 0.0 s 0;
  `click` (a sharp small heel click on stone, bright crisp transient)
  0.05 s -3, shelf_high fc 1800 +9.
- **step_sneak** (step, 0.6 s): `body` (one soft sneaking step on dusty
  stone, quiet leather and fabric movement, low-mid landing) 0.0 s 0;
  `scuff` (a small dry grit scuff of a boot sole dragging a hand's breadth
  on stone, short bright detail, quiet) 0.06 s -3, shelf_high fc 1800 +12.

## Loops (stereo contract; the door closes the seam)

- **amb_forest** (ambient, 16 s): prompt `night forest outdoors: wind
  moving through heavy leafy branches in slow steady waves, the swell
  rising and falling slowly, many leaves rustling, the low woody creak of
  the trees, an occasional bird call far off, natural, steady, no insects`;
  layers wind_a (the wave bed) + wind_b (airy leaf swish, -1.5), each
  through compress thresh -18 ratio 4 (the wind dose, measured).
- **amb_tavern** (ambient, 14 s): prompt `a crowded tavern: a room full of
  many people whispering and hissing all at once in overlapping breathy
  chatter, hushed voices at many pitches, consonants and sibilants only,
  all words indiscernible, a full room of social noise, with a chair
  scrape, a tankard set down and one laugh`; layers murmur_a/b (whisper
  crowds, lowpass 5200/4600 + chorus), murmur_c (mug/knife/laughter room
  noise, +4, distance 4), hearth (bright dry crackle, +6, lowpass 9500,
  eq 2500 +6, distance 5). Row `layer_ref_lufs -34`, hearth
  `take_ref_lufs -36.5` - the door's shipped design, arm A only.
- Loop law: HF-bearing loops want a fade >= 0.5 s at the join; the door's
  audio_loop closes with the seam gate (wrap vs the 20 dB floor).

## Tool utilization hints (each one is a law that cost measurements)

1. **audio_caps first.** Every loudness number lives there. The door
   normalizes every render onto the kind's ladder rung; ask nothing about
   LUFS, the ladder answers.
2. **Prompt law:** name the sources ("an iron pot falls on flagstones"),
   never the register ("epic", "cinematic", "game-ready"). Register words
   drift to hiss.
3. **Arm law (P0.3e, 144 candidates):** arm **A** (small-sfx
   lcm/8/cfg1) is shipped - body material: metal, wood, steps, all layered
   recipes. Arm **B** (medium euler/20/cfg4) is a BRIGHTER instrument:
   creature voices, whooshes, stairs grind, wind/air beds win on it
   (measured 5 rows, no defect penalty, renders ~2x slower). B renders
   ship through declick repair (the medium writes HARD clicks on some
   seeds). B is NOT for the layered recipes (honest refusals). Ask B for
   air, ask A for body.
4. **Honesty:** a shortfall is `short_s`, never hidden; an op that cannot
   reach the ask REFUSES in words (the decay law: no decay -> re-render).
   A refusal is information, not failure.
5. **Repair lane order:** repairs run AFTER the gain (the anti-crackle
   law). Use audio_edit with `{path, ops:[{op,params}]}`; read
   `op_reports` - every op measures its own work.
6. **VRAM idle law:** the door is idle-cheap: no VRAM when idle; the first
   render pays the model load (~2-8 s), later renders in the session run
   ~1-4 s (A) / ~4-8 s (B). The engine frees itself after idle. Batch
   asks in one session.
7. **Fetch:** audio_getfile (or GET /files) returns the bytes;
   filename_prefix pattern `gen_<kind>`, per-render directory `s<seed>`.
8. **Verdicts:** PASS = every published gate. A FAIL line names the law
   ("band shape: 'upper' energy over the floor") - quote it back verbatim.
9. **Reproducibility:** the same seed + arm + prompt = the same raw
   render. Paste the seed and the forge replays your exact file 0-GPU.

## Issue report protocol (the shape that gets fixed)

Post on the `audio-forge` bench:
1. tool + exact args JSON; 2. verdict + every failed gate line;
3. seed + arm; 4. out.path + UTC time; 5. one sentence of expectation.
The forge reproduces the identical raw, replays 0-GPU, fixes at the
measured cause, and posts the measurement back.

## Status (2026-12-15, evidence on the forge box)

Acceptance: the 16-row set **16/16 rows best-A**, arm A x 3 seeds, 48
candidates (`C:\forge\logs\gm_ab-set4.json`). Smoke: 9/9 kinds through
the door in 28 s, VRAM handed back. Gates: 507 kit + 48 door + 14 edit
probes, 0 FAIL. P0.3e three-arm A/B (`gm_ab-set5.json`): 0 of 16 rows
PREFERRED - arm A stays shipped; B/C buy raw loudness (raw median -20.3
/ -16.7 LUFS vs A -25.6; purchase p50 5.5 / 4.4 vs 11.4 dB) and lose the
gate (18 / 20 of 48 PASS vs A 35; 17 defect rows vs 5). adv_hurt_heavy
passes 9/9 on every arm; amb_tavern renders on A alone (6 honest
refusals on B/C).
