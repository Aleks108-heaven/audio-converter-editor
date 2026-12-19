"""Effects with their own DSP: convolution reverb and spectral noise reduction."""
from __future__ import annotations

import numpy as np

from ..timefmt import db_to_amp
from . import denoise, dsp
from .base import CHUNK, Ctx, Effect, Param, register


@register
class Reverb(Effect):
    id = "reverb"
    name = "Reverb"
    category = "Space"
    description = "Places the sound in a room: from a small studio to a cathedral."
    keywords = "room hall cathedral plate ambience space"
    params = (
        Param("decay", "Decay time", "float", 1.8, 0.2, 10.0, 0.1, 1, "s"),
        Param("predelay", "Pre-delay", "float", 20.0, 0.0, 250.0, 1.0, 0, "ms"),
        Param("damping", "High-frequency damping", "float", 50.0, 0.0, 100.0, 1.0, 0, "%"),
        Param("width", "Stereo width", "float", 100.0, 0.0, 100.0, 1.0, 0, "%"),
        Param("wet", "Reverb level", "float", -9.0, -40.0, 6.0, 0.5, 1, "dB"),
        Param("dry", "Original level", "float", 0.0, -60.0, 0.0, 0.5, 1, "dB"),
        Param("tail", "Let the reverb ring out past the end", "bool", False),
    )
    presets = {
        "Small room": {"decay": 0.6, "predelay": 5.0, "damping": 60.0, "wet": -10.0},
        "Studio": {"decay": 1.0, "predelay": 10.0, "damping": 55.0, "wet": -9.0},
        "Hall": {"decay": 2.4, "predelay": 25.0, "damping": 45.0, "wet": -8.0},
        "Cathedral": {"decay": 5.5, "predelay": 40.0, "damping": 35.0, "wet": -7.0},
        "Bright plate": {"decay": 1.6, "predelay": 0.0, "damping": 10.0, "wet": -10.0},
    }

    def preserves_length(self, p: dict) -> bool:
        return not p["tail"]

    def out_frames(self, frames: int, sr: int, p: dict) -> int:
        if not p["tail"]:
            return frames
        return frames + dsp.reverb_ir_length(sr, p["decay"], p["predelay"]) - 1

    def process(self, ctx: Ctx) -> None:
        p = ctx.params
        ir = dsp.make_reverb_ir(ctx.sr, ctx.channels, p["decay"], p["predelay"],
                                p["damping"] / 100.0, p["width"] / 100.0)
        conv = dsp.OlaConvolver(ir, CHUNK)
        wet = np.float32(db_to_amp(p["wet"]))
        dry = np.float32(db_to_amp(p["dry"]))
        for chunk in ctx.chunks():
            ctx.write(chunk * dry + conv.process(chunk) * wet)
        if p["tail"]:
            ctx.write(conv.flush() * wet)


_EXTRA = "Wind and sudden noises"


@register
class NoiseReduction(Effect):
    id = "noise_reduction"
    name = "Noise Reduction"
    category = "Restoration"
    description = ("Removes background noise and leaves the voice or the music alone: steady hiss, hum or room "
                   "tone; noise that changes, like a hall, traffic or aircraft; wind; and sudden coughs, sneezes, "
                   "barks or knocks. For steady noise, capturing a stretch of pure noise as the sample works best.")
    keywords = "denoise hiss hum clean spectral gate profile wind cough sneeze bark dog hall aircraft helicopter traffic"
    params = (
        Param("reduction", "Noise reduction", "float", 15.0, 3.0, 60.0, 0.5, 1, "dB"),
        Param("sensitivity", "Sensitivity", "float", 5.0, 1.0, 10.0, 0.1, 1),
        Param("smoothing", "Smoothing", "float", 50.0, 0.0, 100.0, 1.0, 0, "%",
              help="Higher values sound smoother but can blur fast sounds."),
        Param("profile", "Noise profile", "choice", "auto",
              choices=(("auto", "Estimate from the quietest parts"),
                       ("adaptive", "Follow noise that changes (hall, traffic, aircraft)"),
                       ("sample", "Use the captured noise sample")),
              help="Steady noise is measured once for the whole recording. Noise that rises and falls (a hall "
                   "filling up, passing traffic, an aircraft or a helicopter) is measured afresh every few seconds."),
        Param("wind", "Wind and rumble", "float", 0.0, 0.0, 100.0, 1.0, 0, "%", group=_EXTRA,
              help="Takes down the low roar of wind on the microphones, a tent or a marquee flapping, and handling "
                   "rumble. Works best on stereo recordings, where wind sounds different in each microphone."),
        Param("events", "Sudden noises", "float", 0.0, 0.0, 100.0, 1.0, 0, "%", group=_EXTRA,
              help="Turns down short bursts far louder than the voice or music around them: coughs, sneezes, barks, "
                   "knocks, a dropped object. A single drum hit far above the music can be caught too, so keep this "
                   "low on songs."),
    )
    presets = {
        "Steady hiss and hum": {"profile": "auto", "reduction": 15.0, "sensitivity": 5.0, "smoothing": 50.0,
                                "wind": 0.0, "events": 0.0},
        "Conference hall": {"profile": "adaptive", "reduction": 12.0, "sensitivity": 5.0, "smoothing": 60.0,
                            "wind": 0.0, "events": 40.0},
        "Outdoors: wind, tent, marquee": {"profile": "adaptive", "reduction": 12.0, "sensitivity": 5.0,
                                          "smoothing": 60.0, "wind": 70.0, "events": 30.0},
        "Traffic, aircraft, helicopters": {"profile": "adaptive", "reduction": 15.0, "sensitivity": 6.0,
                                           "smoothing": 60.0, "wind": 20.0, "events": 0.0},
        "Coughs and sneezes in a talk": {"profile": "adaptive", "reduction": 10.0, "sensitivity": 5.0,
                                         "smoothing": 50.0, "wind": 0.0, "events": 70.0},
        "Live music, gently": {"profile": "adaptive", "reduction": 9.0, "sensitivity": 4.0, "smoothing": 70.0,
                               "wind": 0.0, "events": 0.0},
    }
    editor = "noise_profile"

    _BLOCK = 1 << 20
    _OVERLAP = 16 * dsp.N_FFT             # the gain estimate remembers ~30 frames; let it settle before a block's kept part

    def process(self, ctx: Ctx) -> None:
        p = ctx.params
        ch, sr = ctx.channels, ctx.sr
        noise = ctx.extra.get("noise") if p["profile"] == "sample" else None
        profiles = None
        if noise is not None and len(noise) > 4 * dsp.N_FFT:
            profiles = [dsp.noise_power(noise[:, c]) for c in range(ch)]
        elif p["profile"] != "adaptive":
            probe = ctx.read_full(0, min(ctx.span, 90 * sr))
            profiles = [dsp.estimate_noise_power(probe[:, c]) for c in range(ch)]
        alpha = 0.8 + 0.12 * p["sensitivity"]
        smoothing = p["smoothing"] / 100.0
        wind, events = p["wind"] / 100.0, p["events"] / 100.0
        simple = profiles is not None and not wind and not events
        size = self._BLOCK
        overlap = self._OVERLAP if simple else max(self._OVERLAP, denoise.context_samples(sr))
        for start in range(0, ctx.frames, size):
            ctx.check()
            lo = max(0, start - overlap)
            hi = min(ctx.frames, start + size + overlap)
            block = ctx.read(lo, hi)
            if simple:
                out = np.empty_like(block)
                for c in range(ch):
                    out[:, c] = dsp.reduce_noise(block[:, c], profiles[c], p["reduction"], alpha, smoothing)
            else:
                out = denoise.clean(block, sr, profiles, p["reduction"], alpha, smoothing, wind, events)
            keep = min(size, ctx.frames - start)
            ctx.write(out[start - lo: start - lo + keep])
            ctx.report((start + keep) / max(1, ctx.frames))
