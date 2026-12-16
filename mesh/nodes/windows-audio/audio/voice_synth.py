"""voice_synth.py - P1 voice lane synthesis driver (runs in an ENGINE venv).

One engine per venv (the VRAM/isolation law in AUDIO_FORGE.md): this file is
launched by C:\\forge\\venv_voice\\<engine>\\Scripts\\python.exe, synthesizes,
writes 24-bit PCM wav, and exits. Engines are started per job and stop after -
never resident. The audition gate is a SEPARATE process (voice_audition.py in
the gates venv): the engine venv must not import the kit (scipy/torch drift),
and the judge must not share a process with the renderer (the same law that
keeps the door's gates out of ComfyUI).

Usage (kokoro):
  C:\\forge\\venv_voice\\kokoro\\Scripts\\python.exe voice_synth.py \\
      --engine kokoro --text "one line" --voice af_heart --out C:\\forge\\voice\\out\\line.wav
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

MODELS = Path(r"C:\forge\voice\models")
OPS = 0  # voice_synth is a thin per-engine driver; the ops live in kit.py


def synth_kokoro(args) -> tuple:
    """Kokoro-82M (onnxruntime CPU). onnx-community per-voice .bin files are raw
    float32 style vectors; kokoro-onnx's create() accepts the ARRAY as `voice`,
    so the per-voice lane ships without the 27 MB all-voices pickle. The
    voices_path kwarg only has to EXIST (config.validate); a stub .npy is legal
    because array-voices never touch self.voices."""
    import numpy as np
    import soundfile as sf
    from kokoro_onnx import Kokoro

    vdir = MODELS / "kokoro"
    # per-voice bin = 130560 float32: 510 style rows of 256, one row per
    # phoneme count (_style_for picks row n-1). The model input is rank 2
    # (batch, 256), and the kokoro-onnx voices pickle stores (510, 1, 256),
    # so the row _style_for returns must carry the batch axis: reshape here.
    style = np.fromfile(vdir / "voices" / ("%s.bin" % args.voice),
                        dtype=np.float32).reshape(-1, 1, 256)
    stub = vdir / "voices_stub.npy"
    if not stub.exists():
        np.save(stub, np.zeros(0, dtype=np.float32))
    kokoro = Kokoro(str(vdir / "onnx" / "model.onnx"), str(stub))
    t0 = time.time()
    audio, sr = kokoro.create(args.text, voice=style, speed=args.speed,
                              lang=args.lang, trim=True)
    wall = time.time() - t0
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    sf.write(args.out, audio, sr, subtype="PCM_24")
    return sr, wall


def synth_chatterbox(args):
    """Chatterbox Multilingual V3 (Resemble AI, MIT): clone from a ~5 s
    reference clip, prosody/emotion via inline tags ([whisper], [laugh]) and
    exaggeration/cfg knobs. Weights resolve from the HF hub cache - the lane
    sets HF_HOME under C:\\forge\\voice\\models so the bytes stay on the
    manifest shelf, and a warm cache means no network at synth time (the
    manifest law: the bytes are the inventory). Output is (1, n) at 24 kHz.
    CUDA first: 2-3.5 GB lands well inside the 2080 Ti contract; the engine
    is per-job, never resident, and the forge is idle at voice time."""
    import os
    os.environ.setdefault("HF_HOME", r"C:\forge\voice\models\hf-cache")
    import soundfile as sf
    from chatterbox.tts import ChatterboxTTS

    model = ChatterboxTTS.from_pretrained(device=args.device)
    t0 = time.time()
    wav = model.generate(args.text, audio_prompt_path=args.ref,
                         exaggeration=args.exaggeration,
                         cfg_weight=args.cfg_weight)
    wall = time.time() - t0
    x = wav.squeeze(0).float().cpu().numpy()
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    sf.write(args.out, x, 24000, subtype="PCM_24")
    return 24000, wall


def synth_moss(args):
    """MOSS-VoiceGenerator (1.7B MossTTSDelay): voice DESIGN - timbre, age,
    emotion, accent from a free-form INSTRUCTION, no reference clip (this is
    the lane the trio picked for DESIGNING voices the clone lane can then
    reuse). Weights come from the manifest shelf (local dir, no hub), CUDA
    bf16, SDPA attention (flash-attn wants sm_80+; the 2080 Ti takes the
    card's SDPA fallback). The card warns this model is SENSITIVE to
    decoding, so its recommended numbers (audio_temperature 1.5, top_p 0.6,
    top_k 50, repetition_penalty 1.1) are the lane defaults."""
    import soundfile as sf
    import torch
    from transformers import AutoModel, AutoProcessor

    model_dir = str(MODELS / "moss-voicegenerator")
    torch.backends.cuda.enable_cudnn_sdp(False)
    torch.backends.cuda.enable_flash_sdp(True)
    torch.backends.cuda.enable_mem_efficient_sdp(True)
    torch.backends.cuda.enable_math_sdp(True)
    device = "cuda:0" if torch.cuda.is_available() else "cpu"
    dtype = torch.bfloat16 if device == "cuda:0" else torch.float32
    proc = AutoProcessor.from_pretrained(model_dir, trust_remote_code=True,
                                         normalize_inputs=True)
    proc.audio_tokenizer = proc.audio_tokenizer.to(device)
    model = AutoModel.from_pretrained(model_dir, trust_remote_code=True,
                                      attn_implementation="sdpa"
                                      if device == "cuda:0" else "eager",
                                      torch_dtype=dtype).to(device)
    model.eval()
    msgs = [[proc.build_user_message(text=args.text,
                                     instruction=args.instruction)]]
    t0 = time.time()
    with torch.no_grad():
        batch = proc(msgs, mode="generation")
        outputs = model.generate(
            input_ids=batch["input_ids"].to(device),
            attention_mask=batch["attention_mask"].to(device),
            audio_temperature=args.temperature, audio_top_p=0.6,
            audio_top_k=50, audio_repetition_penalty=1.1)
        decoded = list(proc.decode(outputs))
    wall = time.time() - t0
    audio = decoded[0].audio_codes_list[0]
    x = audio.float().cpu().numpy()
    if x.ndim > 1:                     # torchaudio (ch, n) -> soundfile (n, ch)
        x = x.T
    sr_model = int(proc.model_config.sampling_rate)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    sf.write(args.out, x, sr_model, subtype="PCM_24")
    return sr_model, wall


SYNTH = {"kokoro": synth_kokoro, "chatterbox": synth_chatterbox,
         "moss-voicegenerator": synth_moss}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--engine", required=True, choices=sorted(SYNTH))
    ap.add_argument("--text", required=True)
    ap.add_argument("--voice", default="af_heart")
    ap.add_argument("--speed", type=float, default=1.0)
    ap.add_argument("--lang", default="en-us")
    ap.add_argument("--out", required=True)
    ap.add_argument("--ref", default="", help="chatterbox clone reference wav")
    ap.add_argument("--device", default="cuda", help="chatterbox: cuda|cpu")
    ap.add_argument("--exaggeration", type=float, default=0.5,
                    help="chatterbox prosody scale (0.5 default, 0.35 calmer)")
    ap.add_argument("--cfg-weight", type=float, default=0.5,
                    help="chatterbox CFG weight (lower = more varied)")
    ap.add_argument("--instruction", default="",
                    help="moss-voicegenerator voice DESIGN text (timbre, "
                         "age, emotion, accent - no reference clip needed)")
    ap.add_argument("--temperature", type=float, default=1.5,
                    help="moss-voicegenerator audio_temperature (card default)")
    args = ap.parse_args()
    if args.engine not in SYNTH:
        raise SystemExit("engine %r has no synth lane in this file" % args.engine)
    sr, wall = SYNTH[args.engine](args)
    who = (args.voice if args.engine == "kokoro"
           else (args.ref or (args.instruction[:24] if args.instruction
                              else "default")))
    print("engine=%s voice=%s sr=%d wall=%.2fs out=%s"
          % (args.engine, who, sr, wall, args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
