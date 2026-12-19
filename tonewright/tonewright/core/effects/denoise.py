"""Noise that is not a steady hiss: noise that changes (a hall, traffic, aircraft), wind, and sudden noises.

Everything here works on the short-time spectrum dsp.stft makes, for all channels of a block at once, and only
ever turns parts of it down. A sound that stands well above the noise around it is left exactly as it is (see
dsp.wiener_gain), so the voice or the music that a recording is about keeps its sound.

What plain signal processing cannot do, and so is not attempted: pick one voice out of others singing or talking
at the same level (a crowd singing along, a conversation next to the speaker), or tell a dog's bark or a child's
cry from a note of the same loudness. Those need a trained separation model.
"""
from __future__ import annotations

from typing import Optional, Sequence

import numpy as np

from . import dsp

# ---- noise that changes: a noise floor measured afresh every few seconds
TRACK_WINDOW_S = 6.0         # each estimate looks at this much...
TRACK_STEP_S = 1.5           # ...and a new one is made this often, then they are blended frame by frame

# ---- wind
WIND_FULL_HZ = 300.0         # wind roars below this...
WIND_FREE_HZ = 800.0         # ...and is left alone above this
WIND_MAX_DB = 24.0           # how far a fully windy bin goes down at 100 %
COHERENT_FROM = 0.25         # below this the two microphones hear unrelated sound (wind) in a bin...
COHERENT_TO = 0.55           # ...and above this the same sound, left alone
GUST_FROM_DB = 15.0          # a frame is a gust when its low band is this much louder than the voice band...
GUST_TO_DB = 27.0            # ...and surely one at this much
GUST_MIN_S = 0.15            # shorter than this it is a kick drum or a knock, not a gust

# ---- sudden noises
EVENT_WINDOW_S = 6.0         # a sudden noise is judged against the loud end of the 3 s either side
EVENT_PERCENTILE = 90.0
EVENT_MARGIN_DB = 6.0        # how far above that it must stand
EVENT_MAX_DB = 30.0          # how far it can be turned down at 100 %
EVENT_BAND_EDGES = (0.0, 150.0, 400.0, 1000.0, 2500.0, 6000.0)
EVENT_MIN_BANDS = 3          # a cough or a bark is loud across most of the spectrum at once; a note rarely is

CONTEXT_S = 5.0              # what a block needs to see on each side for all of the above


def frames_for(seconds: float, sr: int) -> int:
    """How many STFT frames (of dsp.HOP samples) make `seconds`."""
    return max(1, int(round(seconds * sr / dsp.HOP)))


def context_samples(sr: int) -> int:
    return int(CONTEXT_S * sr)


def sliding_min(a: np.ndarray, w: int) -> np.ndarray:
    """Minimum over a centred window of `w` rows for every row of `a` (rows past the ends do not count)."""
    n = a.shape[0]
    w = int(w) | 1
    if w <= 1 or n == 0:
        return a.copy()
    h = w // 2
    rest = a.shape[1:]
    x = np.concatenate([np.full((h,) + rest, np.inf, a.dtype), a, np.full((h,) + rest, np.inf, a.dtype)])
    m = len(x)
    blocks = -(-m // w)
    if blocks * w > m:
        x = np.concatenate([x, np.full((blocks * w - m,) + rest, np.inf, a.dtype)])
    shaped = x.reshape((blocks, w) + rest)
    prefix = np.minimum.accumulate(shaped, axis=1).reshape(x.shape)
    suffix = np.minimum.accumulate(shaped[:, ::-1], axis=1)[:, ::-1].reshape(x.shape)
    return np.minimum(suffix[:n], prefix[w - 1: w - 1 + n])        # the window of row i is x[i : i + w]


def sliding_max(a: np.ndarray, w: int) -> np.ndarray:
    return -sliding_min(-a, w)


def sliding_percentile(a: np.ndarray, w: int, q: float) -> np.ndarray:
    """The q-th percentile over a centred window of `w` rows, for a narrow (frames, few) array."""
    w = int(w) | 1
    h = w // 2
    if len(a) == 0:
        return a.copy()
    padded = np.pad(a, [(h, h)] + [(0, 0)] * (a.ndim - 1), mode="reflect" if len(a) > h else "edge")
    view = np.lib.stride_tricks.sliding_window_view(padded, w, axis=0)
    return np.percentile(view, q, axis=-1)


# ------------------------------------------------------------------ noise that changes
def tracked_noise_power(power: np.ndarray, sr: int) -> np.ndarray:
    """A noise floor (frames, bins) that follows the noise as it rises and falls over seconds: a hall filling
    up, traffic, an aircraft passing over. Each few seconds get their own estimate (dsp.estimate_noise_power's
    quiet tenth of every bin), and frames in between blend the two nearest ones. Looking a few seconds either
    way, not only back, means the floor rises with the noise instead of lagging behind it."""
    t = len(power)
    seg = frames_for(TRACK_WINDOW_S, sr)
    step = frames_for(TRACK_STEP_S, sr)
    if t <= seg + step:
        return dsp.floor_from_power(power, neighbour=dsp.neighbour_floor_fast)[None, :]
    half = seg // 2
    centres = list(range(half, t - half, step))
    if centres[-1] != t - half - 1:
        centres.append(t - half - 1)
    blurred = dsp.blur_power(power)
    estimates = np.stack([dsp.floor_from_power(power[c - half: c - half + seg], neighbour=dsp.neighbour_floor_fast,
                                               blurred=blurred[c - half: c - half + seg]) for c in centres])
    pos = np.interp(np.arange(t), centres, np.arange(len(centres), dtype=np.float64))
    i0 = np.floor(pos).astype(int)
    i1 = np.minimum(i0 + 1, len(centres) - 1)
    w = (pos - i0)[:, None]
    logs = np.log(estimates.astype(np.float64))       # blend in decibels, so a quiet floor never jumps to a loud one
    return np.exp(logs[i0] * (1.0 - w) + logs[i1] * w).astype(np.float32)


# ------------------------------------------------------------------ wind
def _freqs(sr: int) -> np.ndarray:
    return np.fft.rfftfreq(dsp.N_FFT, 1.0 / sr)


def wind_gain(specs: Sequence[np.ndarray], powers: Sequence[np.ndarray], sr: int, amount: float) -> np.ndarray:
    """A gain (frames, bins) that takes the roar of wind down and leaves everything else.

    Wind is turbulence at each microphone, so two microphones hear two different rumbles, while every real
    sound reaches both alike: low bins where the channels stop resembling each other (coherence) are wind. A
    recording with one microphone (or the same signal in both channels) cannot show that; there a gust is
    recognised by its low band drowning the voice band for longer than a drum hit lasts.
    """
    freqs = _freqs(sr)
    band = 1.0 - dsp._smoothstep((freqs - WIND_FULL_HZ) / (WIND_FREE_HZ - WIND_FULL_HZ))
    deepest = 10.0 ** (-float(amount) * WIND_MAX_DB / 20.0)
    total = np.mean(powers, axis=0)
    windy = np.zeros(total.shape, np.float32)
    if len(specs) >= 2:
        left, right = specs[0], specs[1]
        # averaged over ~0.1 s and 5 bins: unrelated rumbles then measure about 0.06 (0.18 at most, mostly), one
        # sound heard by both microphones close to 1
        cross = dsp._box(dsp._box(left * np.conj(right), 9, 0), 5, 1)
        pl = dsp._box(dsp._box(powers[0], 9, 0), 5, 1)
        pr = dsp._box(dsp._box(powers[1], 9, 0), 5, 1)
        coherence = (np.abs(cross) ** 2) / (pl * pr + 1e-20)
        windy = (1.0 - dsp._smoothstep((coherence - COHERENT_FROM) / (COHERENT_TO - COHERENT_FROM))).astype(np.float32)
    low = total[:, freqs < 200.0].sum(axis=1)
    voice = total[:, (freqs >= 300.0) & (freqs < 3000.0)].sum(axis=1)
    ratio = 10.0 * np.log10((low + 1e-12) / (voice + 1e-12))
    gust = dsp._smoothstep((ratio - GUST_FROM_DB) / (GUST_TO_DB - GUST_FROM_DB))
    n = frames_for(GUST_MIN_S, sr)
    gust = sliding_max(sliding_min(gust, n), n)       # an opening: whatever is shorter than a gust disappears
    windy = np.maximum(windy, gust[:, None].astype(np.float32))
    windy = dsp._box(windy, 5, 0)                     # no flutter from frame to frame
    return (1.0 - (1.0 - deepest) * windy * band[None, :]).astype(np.float32)


# ------------------------------------------------------------------ sudden noises
def event_gain(power: np.ndarray, sr: int, amount: float) -> np.ndarray:
    """A gain (frames, bins) that turns down short bursts far louder than everything around them: a cough, a
    sneeze, a bark, a knock, a dropped object, a slammed door.

    "Everything around" is the loud end (90th percentile) of the 3 s either side, so the loudest words and notes
    themselves set the bar, and a burst must stand clearly above them, in most of the spectrum at once, for less
    than about half a second. A sound that goes on (a chorus coming in, a crowd) raises the bar with it and is
    left alone; drums that keep a beat do the same. A single drum hit far above the music can be caught too, so
    on songs keep this low.
    """
    freqs = _freqs(sr)
    edges = [e for e in EVENT_BAND_EDGES if e < sr / 2]
    band_of = np.clip(np.searchsorted(edges, freqs, side="right") - 1, 0, len(edges) - 1)
    bands = np.stack([power[:, band_of == b].sum(axis=1) for b in range(len(edges))], axis=1)
    level = 10.0 * np.log10(bands + 1e-12)
    bar = sliding_percentile(level, frames_for(EVENT_WINDOW_S, sr), EVENT_PERCENTILE)
    excess = np.maximum(level - bar - EVENT_MARGIN_DB, 0.0)
    broad = (excess > 0.0).sum(axis=1) >= min(EVENT_MIN_BANDS, len(edges))
    cut = np.where(broad[:, None], np.minimum(excess, float(amount) * EVENT_MAX_DB), 0.0)
    cut = sliding_max(cut, frames_for(0.06, sr))     # take hold a moment before the burst and let go after it
    cut = dsp._box(cut, frames_for(0.04, sr) | 1, 0)
    gain = 10.0 ** (-cut[:, band_of] / 20.0)
    return dsp._box(gain, 9, 1).astype(np.float32)   # no hard steps at the band edges


# ------------------------------------------------------------------ all together
def clean(block: np.ndarray, sr: int, profiles: Optional[Sequence[np.ndarray]], reduction_db: float, alpha: float,
          smoothing: float, wind: float = 0.0, events: float = 0.0) -> np.ndarray:
    """Noise reduction for a block (frames, channels): against `profiles` (one fixed noise power per channel)
    or, when that is None, a noise floor that follows the noise; then wind and sudden noises (0..1 each). Each
    bin takes the strongest of the cuts that apply to it, never their sum."""
    n, ch = block.shape
    specs = [dsp.stft(block[:, c]) for c in range(ch)]
    powers = [(np.abs(s) ** 2).astype(np.float32) for s in specs]
    extra = None
    if wind > 0.0:
        extra = wind_gain(specs, powers, sr, wind)
    if events > 0.0:
        cut = event_gain(np.mean(powers, axis=0), sr, events)
        extra = cut if extra is None else np.minimum(extra, cut)
    out = np.empty((n, ch), np.float32)
    for c in range(ch):
        npow = profiles[c][None, :] if profiles is not None else tracked_noise_power(powers[c], sr)
        gain = dsp.wiener_gain(powers[c], np.asarray(npow, np.float32) * float(alpha) + 1e-14, reduction_db, smoothing)
        if extra is not None:
            gain = np.minimum(gain, extra)
        out[:, c] = dsp.istft(specs[c] * gain.astype(np.float32), n)
    return out
