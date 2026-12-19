from __future__ import annotations

import json
import re
import threading

import numpy as np
import pytest

from tonewright.core import effects as fx
from tonewright.core import ffmpeg
from tonewright.core.common import Cancelled, CancelToken
from tonewright.core.document import Clip, Document
from tonewright.core.effects import dsp
from tonewright.core.source import Source

SR = 44100


def clip_of(arr: np.ndarray, sr: int = SR) -> Clip:
    return Clip.from_source(Source.from_array(arr, sr))


def run(effect_id: str, params: dict | None, arr: np.ndarray, *, a: int = 0, b: int | None = None,
        channels=None, **kw) -> np.ndarray:
    clip = clip_of(arr)
    b = clip.frames if b is None else b
    out = fx.run_effect(fx.get(effect_id), params, clip, a, b, channels=channels, **kw)
    return out.read(0, out.frames)


def sine(freq: float, seconds: float, amp: float = 0.5, channels: int = 1) -> np.ndarray:
    t = np.arange(int(seconds * SR)) / SR
    return np.repeat((amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)[:, None], channels, axis=1)


def amp_at(x: np.ndarray, freq: float) -> float:
    """Amplitude of the `freq` component of a mono signal."""
    t = np.arange(len(x)) / SR
    z = (x * np.exp(-2j * np.pi * freq * t)).sum()
    return float(2 * abs(z) / len(x))


def db(x: float) -> float:
    return 20 * np.log10(max(x, 1e-12))


# ------------------------------------------------------------------ registry
def test_registry_is_consistent():
    effects = fx.all_effects()
    assert len({e.id for e in effects}) == len(effects) >= 30
    known = set(fx.CATEGORY_ORDER)
    for e in effects:
        assert e.name and e.description and e.category in known, e.id
        keys = {p.key for p in e.params}
        assert len(keys) == len(e.params), e.id
        assert e.clean(None) == e.clean(e.defaults())
        for preset, values in e.presets.items():
            assert set(values) <= keys, (e.id, preset)
            cleaned = e.clean(values)
            for k, v in values.items():
                assert cleaned[k] == pytest.approx(v), (e.id, preset, k)
        for p in e.params:
            if p.show_if:
                assert p.show_if[0] in keys, (e.id, p.key)
            if p.kind == "choice":
                assert p.default in [c[0] for c in p.choices], (e.id, p.key)
            if p.kind in ("float", "int"):
                assert p.minimum <= p.default <= p.maximum, (e.id, p.key)


def test_clean_clamps_and_falls_back():
    amp = fx.get("amplify")
    assert amp.clean({"gain": 999})["gain"] == 60.0
    assert amp.clean({"gain": "oops"})["gain"] == amp.defaults()["gain"]
    assert fx.get("fade").clean({"shape": "nope"})["shape"] == "slow"
    env = fx.get("envelope").clean({"points": [[0.9, 50], [0.1, 300]]})
    assert env["points"] == [[0.1, 200.0], [0.9, 50.0]]


@pytest.mark.parametrize("effect", [e for e in fx.all_effects() if e.id != "custom_filter"],
                         ids=lambda e: e.id)
def test_every_effect_runs_with_defaults_and_presets(effect):
    rng = np.random.default_rng(4)
    arr = (rng.standard_normal((SR, 2)) * 0.1).astype(np.float32)
    for params in [None, *effect.presets.values()]:
        out = run(effect.id, params, arr)
        bad = np.argwhere(~np.isfinite(out))
        assert out.shape[1] == 2 and len(out) > 0 and not len(bad), (
            effect.id, params, f"{len(bad)} of {out.size} samples are not finite, at {bad[:4].tolist()} ... {bad[-2:].tolist()}",
            out[~np.isfinite(out)][:4].tolist())
        expected = effect.out_frames(len(arr), SR, effect.clean(params))
        if effect.preserves_length(effect.clean(params)):
            assert len(out) == len(arr), (effect.id, params)
        else:
            assert abs(len(out) - expected) <= max(2000, 0.03 * expected), (effect.id, len(out), expected)


def test_custom_filter_and_bad_filter():
    arr = sine(440, 0.5)
    out = run("custom_filter", {"chain": "volume=0.5"}, arr)
    assert float(np.abs(out).max()) == pytest.approx(0.25, abs=0.01)
    with pytest.raises(ffmpeg.FFmpegError):
        run("custom_filter", {"chain": "notafilter=1"}, arr)


# ------------------------------------------------------------------ volume
def test_amplify_and_clip_prevention():
    arr = sine(440, 0.5, amp=0.4)
    out = run("amplify", {"gain": 6.0, "prevent_clipping": False}, arr)
    assert float(np.abs(out).max()) == pytest.approx(0.4 * 1.9953, rel=1e-3)
    out = run("amplify", {"gain": 20.0, "prevent_clipping": True}, arr)
    assert float(np.abs(out).max()) == pytest.approx(1.0, abs=1e-3)
    out = run("amplify", {"gain": -6.0, "prevent_clipping": True}, arr)
    assert float(np.abs(out).max()) == pytest.approx(0.4 * 0.5012, rel=1e-3)


def test_normalize_peak_independent_and_silence():
    arr = np.concatenate([sine(300, 0.5, 0.2), sine(300, 0.5, 0.05)], axis=1)  # L loud, R quiet
    target = 10 ** (-1 / 20)
    out = run("normalize", {"target": -1.0}, arr)
    assert float(np.abs(out).max()) == pytest.approx(target, rel=1e-3)
    assert float(np.abs(out[:, 1]).max()) == pytest.approx(target * 0.25, rel=1e-2)      # ratio kept
    out = run("normalize", {"target": -1.0, "independent": True}, arr)
    assert float(np.abs(out[:, 1]).max()) == pytest.approx(target, rel=1e-3)
    silent = np.zeros((1000, 2), np.float32)
    assert not run("normalize", None, silent).any()


def test_normalize_rms_never_clips_and_removes_dc():
    arr = sine(200, 1.0, 0.3) + 0.1                   # DC offset of 0.1
    out = run("normalize", {"target": -3.0, "mode": "peak", "remove_dc": True}, arr)
    assert abs(float(out.mean())) < 1e-3
    assert float(np.abs(out).max()) == pytest.approx(10 ** (-3 / 20), rel=1e-3)
    out = run("normalize", {"target": -6.0, "mode": "rms"}, sine(200, 1.0, 0.1))
    assert float(np.sqrt((out ** 2).mean())) == pytest.approx(10 ** (-6 / 20), rel=1e-2) or float(np.abs(out).max()) <= 1.0
    peaky = np.zeros((SR, 1), np.float32)
    peaky[100] = 0.9
    assert float(np.abs(run("normalize", {"target": -6.0, "mode": "rms"}, peaky)).max()) <= 1.0 + 1e-6


def test_remove_dc_invert_reverse():
    arr = sine(200, 0.5, 0.2) + 0.15
    assert abs(float(run("dc_offset", None, arr).mean())) < 1e-4
    np.testing.assert_array_equal(run("invert", None, arr), -arr)
    rng = np.random.default_rng(1)
    noise = rng.standard_normal((SR, 2)).astype(np.float32)
    np.testing.assert_array_equal(run("reverse", None, noise), noise[::-1])


def test_reverse_across_multiple_chunks():
    n = 3 * 262144 + 12345
    arr = np.arange(n, dtype=np.float32)[:, None]
    np.testing.assert_array_equal(run("reverse", None, arr), arr[::-1])


# ------------------------------------------------------------------ fades
def test_fade_in_linear_and_out():
    arr = np.ones((1000, 1), np.float32)
    out = run("fade", {"direction": "in", "shape": "linear", "start": 0, "end": 100}, arr)[:, 0]
    np.testing.assert_allclose(out, np.linspace(0, 1, 1000), atol=1e-6)
    out = run("fade", {"direction": "out", "shape": "linear", "start": 100, "end": 0}, arr)[:, 0]
    np.testing.assert_allclose(out, np.linspace(1, 0, 1000), atol=1e-6)
    out = run("fade", {"direction": "in", "shape": "linear", "start": 50, "end": 100}, arr)[:, 0]
    assert out[0] == pytest.approx(0.5) and out[-1] == pytest.approx(1.0)


@pytest.mark.parametrize("shape", [s for s, _ in dsp.FADE_SHAPES])
def test_fade_shapes_are_monotonic_with_exact_endpoints(shape):
    x = np.linspace(0, 1, 500)
    y = dsp.fade_shape(x, shape)
    assert y[0] == pytest.approx(0.0, abs=1e-9) and y[-1] == pytest.approx(1.0, abs=1e-9)
    assert (np.diff(y) >= -1e-12).all()
    out = dsp.fade_gain(x, shape, "out", 1.0, 0.0)
    assert out[0] == pytest.approx(1.0) and out[-1] == pytest.approx(0.0, abs=1e-9)


def test_slow_fade_is_gentle_at_first_and_fast_is_the_mirror():
    x = np.array([0.5])
    assert dsp.fade_shape(x, "slow")[0] < 0.1 < 0.9 < dsp.fade_shape(x, "fast")[0]


def test_preview_window_fades_over_the_whole_selection():
    arr = np.ones((10_000, 1), np.float32)
    clip = clip_of(arr)
    whole = fx.run_effect(fx.get("fade"), {"shape": "linear"}, clip, 0, 10_000)
    part = fx.run_effect(fx.get("fade"), {"shape": "linear"}, clip, 0, 10_000, window=1_000)
    assert part.frames == 1_000
    np.testing.assert_allclose(part.read(0, 1000), whole.read(0, 1000), atol=1e-6)
    assert float(part.read(999, 1000)[0, 0]) < 0.11


def test_envelope_interpolates_points():
    arr = np.ones((1001, 1), np.float32)
    pts = [[0, 100], [0.5, 0], [1, 200]]
    out = run("envelope", {"points": pts}, arr)[:, 0]
    assert out[0] == pytest.approx(1.0) and out[500] == pytest.approx(0.0, abs=1e-6)
    assert out[-1] == pytest.approx(2.0) and out[250] == pytest.approx(0.5, abs=1e-3)


# ------------------------------------------------------------------ channels
def test_effects_can_target_one_channel():
    rng = np.random.default_rng(2)
    arr = (rng.standard_normal((5000, 2)) * 0.1).astype(np.float32)
    out = run("amplify", {"gain": 6.0, "prevent_clipping": False}, arr, channels=[0])
    np.testing.assert_allclose(out[:, 0], arr[:, 0] * 1.99526, rtol=1e-4)
    np.testing.assert_array_equal(out[:, 1], arr[:, 1])
    out = run("reverse", None, arr, channels=[1])
    np.testing.assert_array_equal(out[:, 0], arr[:, 0])
    np.testing.assert_array_equal(out[:, 1], arr[::-1, 1])


def test_channel_subset_is_ignored_for_length_changing_effects():
    arr = sine(440, 1.0, channels=2)
    out = run("tempo", {"percent": 100.0, "mode": "speed"}, arr, channels=[0])
    assert out.shape[1] == 2 and abs(len(out) - SR // 2) < 200


def test_balance_and_channel_mixer():
    arr = np.ones((100, 2), np.float32)
    out = run("balance", {"balance": 50.0}, arr)
    assert out[0, 0] == pytest.approx(0.5) and out[0, 1] == pytest.approx(1.0)
    stereo = np.stack([np.full(100, 0.2), np.full(100, 0.6)], axis=1).astype(np.float32)
    np.testing.assert_allclose(run("channel_mixer", {"mode": "swap"}, stereo)[0], [0.6, 0.2], atol=1e-6)
    np.testing.assert_allclose(run("channel_mixer", {"mode": "left"}, stereo)[0], [0.2, 0.2], atol=1e-6)
    np.testing.assert_allclose(run("channel_mixer", {"mode": "mono"}, stereo)[0], [0.4, 0.4], atol=1e-6)
    out = run("vocal_remover", {"mode": "remove"}, stereo)
    np.testing.assert_allclose(out[0], [-0.2, -0.2], atol=1e-5)
    centre = np.stack([sine(300, 1.0)[:, 0], sine(300, 1.0)[:, 0]], axis=1)
    assert float(np.abs(run("vocal_remover", {"mode": "remove"}, centre)).max()) < 1e-4


# ------------------------------------------------------------------ time & pitch
def test_tempo_changes_length_not_pitch():
    arr = sine(440, 2.0)
    out = run("tempo", {"percent": 100.0, "mode": "tempo"}, arr)[:, 0]
    assert abs(len(out) - SR) < SR * 0.03
    mid = out[len(out) // 4: len(out) * 3 // 4]
    assert amp_at(mid, 440) > 0.4 and amp_at(mid, 880) < 0.05


def test_speed_mode_shifts_pitch_with_speed():
    out = run("tempo", {"percent": 100.0, "mode": "speed"}, sine(440, 2.0))[:, 0]
    assert abs(len(out) - SR) < 50
    assert amp_at(out[2000:-2000], 880) > 0.4


def test_pitch_shift_keeps_length_and_moves_frequency():
    arr = sine(440, 2.0)
    out = run("pitch", {"semitones": 12.0}, arr)[:, 0]
    assert len(out) == len(arr)
    mid = out[SR // 2: SR + SR // 2]
    assert amp_at(mid, 880) > 0.35 and amp_at(mid, 440) < 0.1
    down = run("pitch", {"semitones": -12.0}, arr)[:, 0][SR // 2: SR + SR // 2]
    assert amp_at(down, 220) > 0.35


def test_tempo_without_rubberband_falls_back_to_atempo(monkeypatch):
    monkeypatch.setattr(ffmpeg, "has_filter", lambda name: False)
    out = run("tempo", {"percent": 50.0}, sine(440, 2.0))[:, 0]
    assert abs(len(out) - int(2 * SR / 1.5)) < SR * 0.02
    assert amp_at(out[2000:-2000], 440) > 0.4
    pitched = run("pitch", {"semitones": 12.0}, sine(440, 2.0))[:, 0]
    assert amp_at(pitched[2000:-2000], 880) > 0.35


# ------------------------------------------------------------------ equalizer & filters
def test_graphic_eq_boosts_the_chosen_band():
    arr = np.concatenate([sine(1000, 1.0, 0.1), ], axis=1)
    out = run("graphic_eq", {"b1k": 12.0}, arr)[:, 0]
    gain = db(amp_at(out[SR // 4:], 1000)) - db(amp_at(arr[SR // 4:, 0], 1000))
    assert gain == pytest.approx(12.0, abs=1.5)
    flat = run("graphic_eq", {}, arr)[:, 0]
    np.testing.assert_allclose(flat, arr[:, 0], atol=1e-6)


def test_parametric_eq_cuts():
    arr = sine(500, 1.0, 0.3)
    out = run("parametric_eq", {"g2": -12.0, "f2": 500.0, "q2": 2.0}, arr)[:, 0]
    assert db(amp_at(out[SR // 4:], 500)) - db(amp_at(arr[SR // 4:, 0], 500)) == pytest.approx(-12.0, abs=1.5)


def test_filters_attenuate_the_right_side():
    mix = sine(100, 1.0, 0.3) + sine(5000, 1.0, 0.3)
    hp = run("filter", {"type": "highpass", "freq": 1000.0, "slope": 24}, mix)[:, 0][SR // 4:]
    assert db(amp_at(hp, 100)) < db(0.3) - 30 and db(amp_at(hp, 5000)) > db(0.3) - 1.5
    lp = run("filter", {"type": "lowpass", "freq": 1000.0, "slope": 24}, mix)[:, 0][SR // 4:]
    assert db(amp_at(lp, 5000)) < db(0.3) - 30 and db(amp_at(lp, 100)) > db(0.3) - 1.5
    bp = run("filter", {"type": "bandpass", "freq": 5000.0, "bandwidth": 500.0}, mix)[:, 0][SR // 4:]
    assert db(amp_at(bp, 100)) < db(0.3) - 20
    br = run("filter", {"type": "bandreject", "freq": 5000.0, "bandwidth": 300.0, "slope": 36}, mix)[:, 0][SR // 4:]
    assert db(amp_at(br, 5000)) < db(0.3) - 25 and db(amp_at(br, 100)) > db(0.3) - 1.5


def test_bass_treble_and_hum_removal():
    low = sine(60, 1.0, 0.1)
    out = run("tone", {"bass": 12.0, "treble": 0.0, "bass_freq": 200.0}, low)[:, 0][SR // 4:]
    assert db(amp_at(out, 60)) - db(0.1) > 8
    hum = sine(50, 1.0, 0.3) + sine(440, 1.0, 0.3)
    out = run("hum", {"base": 50, "harmonics": 2}, hum)[:, 0][SR // 2:]
    assert db(amp_at(out, 50)) < db(0.3) - 25 and db(amp_at(out, 440)) > db(0.3) - 1


# ------------------------------------------------------------------ dynamics
def test_compressor_and_limiter_reduce_peaks():
    loud = sine(300, 1.0, 0.9)
    out = run("compressor", {"threshold": -20.0, "ratio": 8.0, "makeup": 0.0, "attack": 1.0}, loud)[:, 0]
    assert float(np.abs(out[SR // 2:]).max()) < 0.6
    out = run("limiter", {"ceiling": -6.0}, loud)[:, 0]
    assert float(np.abs(out).max()) <= 10 ** (-6 / 20) + 0.01


def test_noise_gate_silences_quiet_parts():
    quiet = sine(300, 1.0, 0.003)
    out = run("gate", {"threshold": -30.0, "reduction": 40.0}, quiet)[:, 0]
    assert float(np.abs(out[SR // 2:]).max()) < 0.0005


# ------------------------------------------------------------------ modulation & space
def test_modulation_effects_change_the_signal_but_keep_length():
    arr = sine(440, 1.0, 0.3)
    for effect_id in ("chorus", "flanger", "phaser", "vibrato", "tremolo"):
        out = run(effect_id, None, arr)
        assert len(out) == len(arr) and not np.allclose(out, arr, atol=1e-3), effect_id


def test_echo_repeats_an_impulse():
    arr = np.zeros((SR, 1), np.float32)
    arr[1000] = 1.0
    out = run("echo", {"delay": 100.0, "decay": 50.0, "repeats": 2}, arr)[:, 0]
    d = int(0.1 * SR)
    assert out[1000] == pytest.approx(1.0, abs=1e-3)
    assert out[1000 + d] == pytest.approx(0.5, abs=0.02)
    assert out[1000 + 2 * d] == pytest.approx(0.25, abs=0.02)
    longer = run("echo", {"delay": 100.0, "repeats": 2, "tail": True}, arr[:2000])
    assert len(longer) > 2000 + d


def test_reverb_adds_a_decaying_tail_and_respects_levels():
    impulse = np.zeros((SR, 2), np.float32)
    impulse[100] = 0.5
    out = run("reverb", {"decay": 1.0, "wet": 0.0, "dry": -60.0, "predelay": 0.0}, impulse)
    assert len(out) == SR
    early = float((out[100:100 + 4410] ** 2).sum())
    late = float((out[100 + 22050: 100 + 26460] ** 2).sum())
    assert early > 0 and late > 0 and late < early * 0.35
    dry_only = run("reverb", {"wet": -40.0, "dry": 0.0}, impulse)
    assert dry_only[100, 0] == pytest.approx(0.5, abs=0.02)
    tail = run("reverb", {"decay": 0.5, "tail": True}, impulse[:5000])
    assert len(tail) == fx.get("reverb").out_frames(5000, SR, fx.get("reverb").clean({"decay": 0.5, "tail": True}))


def test_reverb_streams_across_chunk_boundaries_seamlessly():
    rng = np.random.default_rng(8)
    arr = (rng.standard_normal((300_000, 1)) * 0.1).astype(np.float32)   # > one 262144-frame chunk
    out = run("reverb", {"decay": 0.4, "dry": -60.0, "wet": 0.0}, arr)[:, 0]
    ir = dsp.make_reverb_ir(SR, 1, 0.4, 20.0, 0.5, 1.0)[:, 0]
    ref = np.convolve(arr[:, 0].astype(np.float64), ir.astype(np.float64))[:len(arr)]
    err = np.abs(out - ref).max() / np.abs(ref).max()
    assert err < 1e-3


# ------------------------------------------------------------------ restoration
def test_noise_reduction_lowers_noise_and_keeps_the_tone():
    rng = np.random.default_rng(3)
    noise = (rng.standard_normal((SR * 3, 1)) * 0.05).astype(np.float32)
    tone = np.zeros_like(noise)
    tone[SR:] = sine(1000, 2.0, 0.3)
    noisy = noise + tone
    sample = noise[:SR]
    out = run("noise_reduction", {"reduction": 30.0, "profile": "sample", "sensitivity": 5.0}, noisy,
              extra={"noise": sample})[:, 0]
    quiet_in = float(np.sqrt((noisy[2000:SR - 2000, 0] ** 2).mean()))
    quiet_out = float(np.sqrt((out[2000:SR - 2000] ** 2).mean()))
    assert db(quiet_out) < db(quiet_in) - 12
    assert db(amp_at(out[SR + 5000:], 1000)) == pytest.approx(db(amp_at(noisy[SR + 5000:, 0], 1000)), abs=1.5)
    auto = run("noise_reduction", {"reduction": 30.0}, noisy)[:, 0]
    assert db(float(np.sqrt((auto[2000:SR - 2000] ** 2).mean()))) < db(quiet_in) - 6


def test_noise_reduction_blocks_join_without_clicks():
    rng = np.random.default_rng(6)
    n = (1 << 20) + 50_000                                   # forces two processing blocks
    arr = (rng.standard_normal((n, 1)) * 0.02).astype(np.float32) + sine(500, n / SR, 0.3)[:n]
    out = run("noise_reduction", {"reduction": 20.0}, arr)[:, 0]
    seam = out[(1 << 20) - 200:(1 << 20) + 200]
    ref = out[(1 << 19) - 200:(1 << 19) + 200]
    assert float(np.abs(np.diff(seam)).max()) < 3 * float(np.abs(np.diff(ref)).max())


def _continuous_music(seconds: float = 8.0) -> np.ndarray:
    """Notes with harmonics that overlap all the time: there is never a pause with only noise."""
    n = int(seconds * SR)
    t = np.arange(n) / SR
    x = np.zeros(n)
    for i, f0 in enumerate((220.0, 277.2, 329.6, 440.0)):
        env = 0.5 + 0.5 * np.sin(2 * np.pi * (0.35 + 0.1 * i) * t + i)
        for h in range(1, 12):
            x += env * (0.1 / h) * np.sin(2 * np.pi * f0 * h * t + h)
    return x.astype(np.float32)[:, None]


@pytest.mark.parametrize("params", [None, {"profile": "adaptive"},
                                    {"profile": "adaptive", "wind": 100.0, "events": 100.0}])
def test_noise_reduction_leaves_music_without_noise_alone(params):
    music = _continuous_music()
    out = run("noise_reduction", params, music)[:, 0]
    rms_in = float(np.sqrt((music[:, 0] ** 2).mean()))
    assert db(float(np.sqrt((out ** 2).mean()))) == pytest.approx(db(rms_in), abs=0.5)
    for f in (220.0, 440.0, 880.0, 1760.0):
        assert db(amp_at(out, f)) == pytest.approx(db(amp_at(music[:, 0], f)), abs=0.5), f


def test_noise_reduction_auto_keeps_the_music_and_takes_the_noise():
    music = _continuous_music()
    rng = np.random.default_rng(8)
    noise = (rng.standard_normal(music.shape) * 10 ** (-42 / 20)).astype(np.float32)
    out = run("noise_reduction", None, music + noise)[:, 0]
    clean, noisy = music[:, 0], (music + noise)[:, 0]
    err_in = float(np.sqrt(((noisy - clean) ** 2).mean()))
    err_out = float(np.sqrt(((out - clean) ** 2).mean()))
    assert db(err_out) < db(err_in) - 3
    for f in (220.0, 440.0, 880.0):
        assert db(amp_at(out, f)) == pytest.approx(db(amp_at(clean, f)), abs=0.5), f


@pytest.mark.parametrize("bad", [np.nan, np.inf, -np.inf, 1e30])
def test_noise_reduction_does_not_spread_a_bad_sample(bad):
    music = _continuous_music(4.0)
    music[SR, 0] = bad
    out = run("noise_reduction", None, music)[:, 0]
    assert np.isfinite(out).all()
    assert float(np.abs(out[SR + 20_000:]).max()) < 2.0                   # the music after it is still music


def test_quick_denoise_does_not_move_the_sound():
    rng = np.random.default_rng(2)
    n = SR * 4
    t = np.arange(n) / SR
    x = (0.3 * np.sin(2 * np.pi * 300 * t) * (1 + np.sin(2 * np.pi * 1.3 * t))
         + 0.2 * rng.standard_normal(n) * (np.sin(2 * np.pi * 0.7 * t) > 0)).astype(np.float32)
    out = run("denoise_fft", None, x[:, None])[:, 0]
    assert len(out) == n
    xc = np.fft.irfft(np.fft.rfft(out, 2 * n) * np.conj(np.fft.rfft(x, 2 * n)))
    k = int(np.argmax(np.concatenate([xc[:n], xc[-n:]])))
    assert (k if k < n else k - 2 * n) == 0


def _voice_in_noise(seconds: float = 4.0, channels: int = 1):
    """A voiced, speech-like sound in syllables (a 140 Hz buzz with 24 harmonics), with steady hiss under it."""
    rng = np.random.default_rng(1)
    t = np.arange(int(SR * seconds)) / SR
    phase = np.cumsum(2 * np.pi * (140 + 20 * np.sin(2 * np.pi * 0.7 * t)) / SR)
    talking = np.sin(2 * np.pi * 3 * t) > 0.2
    voice = sum(np.sin(k * phase) / k for k in range(1, 25)) * talking * 0.2
    noise = rng.standard_normal((len(t), channels)) * 0.03
    return (voice[:, None] + noise).astype(np.float32), voice.astype(np.float32), np.sin(2 * np.pi * 3 * t) < 0


def _db_of(a) -> float:
    return 10 * np.log10(float(np.mean(np.square(a))) + 1e-20)


def test_voice_denoise_takes_the_noise_and_keeps_the_voice():
    x, voice, gaps = _voice_in_noise(channels=2)
    out = run("voice_denoise", None, x)
    assert out.shape == x.shape and np.isfinite(out).all()
    assert _db_of(out[gaps]) < _db_of(x[gaps]) - 10                  # the hiss between syllables goes
    assert _db_of(out[~gaps]) == pytest.approx(_db_of(x[~gaps]), abs=1.5)    # the voice stays
    half = run("voice_denoise", {"strength": 50.0}, x)
    assert _db_of(out[gaps]) < _db_of(half[gaps]) < _db_of(x[gaps])


@pytest.mark.parametrize("model", ["bd", "sh", "cb"])
def test_voice_denoise_does_not_move_the_sound(model):
    x, voice, _ = _voice_in_noise()
    out = run("voice_denoise", {"model": model}, x)[:, 0]
    n = len(voice)
    assert len(out) == n
    xc = np.fft.irfft(np.fft.rfft(out, 2 * n) * np.conj(np.fft.rfft(voice, 2 * n)))
    k = int(np.argmax(np.concatenate([xc[:n], xc[-n:]])))
    assert abs(k if k < n else k - 2 * n) <= 1


def test_voice_denoise_refuses_a_model_that_is_not_the_shipped_one(tmp_path, monkeypatch):
    from tonewright.core.effects import fx_ffmpeg
    (tmp_path / "bd.rnnn").write_bytes((fx_ffmpeg.RNNOISE_DIR / "bd.rnnn").read_bytes() + b"1")
    monkeypatch.setattr(fx_ffmpeg, "RNNOISE_DIR", tmp_path)
    with pytest.raises(fx_ffmpeg.ModelError, match="changed or damaged"):
        fx_ffmpeg.rnnoise_model("bd")
    (tmp_path / "bd.rnnn").unlink()
    with pytest.raises(fx_ffmpeg.ModelError, match="missing"):
        fx_ffmpeg.rnnoise_model("bd")
    assert fx.get("voice_denoise").clean({"model": "../../evil"})["model"] == "bd"     # only the shipped choices


def test_voice_denoise_reads_its_model_from_any_folder_name(tmp_path, monkeypatch):
    """Characters that mean something to FFmpeg's filter syntax (: ' [ ] , ;) in the install folder can neither
    break the effect nor add a filter of their own."""
    from tonewright.core.effects import fx_ffmpeg
    import sys
    odd = tmp_path / ("Мій it's [dir], a;b=c & d" + ("" if sys.platform == "win32" else ":e"))     # no : in Windows names
    odd.mkdir()
    for name, _ in fx_ffmpeg.RNNOISE_MODELS.values():
        (odd / name).write_bytes((fx_ffmpeg.RNNOISE_DIR / name).read_bytes())
    monkeypatch.setattr(fx_ffmpeg, "RNNOISE_DIR", odd)
    x, _, gaps = _voice_in_noise(2.0)
    out = run("voice_denoise", None, x)
    assert _db_of(out[gaps]) < _db_of(x[gaps]) - 10


def test_stft_roundtrip_is_transparent():
    rng = np.random.default_rng(0)
    x = rng.standard_normal(10_000).astype(np.float32)
    np.testing.assert_allclose(dsp.istft(dsp.stft(x), len(x)), x, atol=1e-4)


def test_loudness_normalize_hits_target():
    rng = np.random.default_rng(5)
    arr = (rng.standard_normal((SR * 6, 2)) * 0.02).astype(np.float32)           # very quiet
    out = run("loudness", {"target": -16.0, "peak": -1.0}, arr)
    assert len(out) == len(arr)
    report = ffmpeg.analyze_stream([out], SR, 2, "loudnorm=I=-16:print_format=json")
    measured = float(json.loads(re.findall(r"\{[^{}]*input_i[^{}]*\}", report, re.S)[-1])["input_i"])
    assert measured == pytest.approx(-16.0, abs=1.0)


# ------------------------------------------------------------------ runner behaviour
def test_cancel_stops_an_effect_and_leaves_no_result():
    arr = np.zeros((SR * 120, 2), np.float32)
    token = CancelToken()
    threading.Timer(0.2, token.cancel).start()
    with pytest.raises(Cancelled):
        run("reverb", {"decay": 8.0}, arr, cancel=token)


def test_applying_an_effect_to_part_of_a_document_leaves_the_rest_alone():
    base = sine(440, 2.0, 0.5)
    doc = Document.from_source(Source.from_array(base, SR))
    a, b = SR // 2, SR
    clip = fx.run_effect(fx.get("invert"), None, doc.snapshot(), a, b)
    doc.replace(a, b, clip.pieces, "Invert")
    out = doc.read(0, doc.frames)
    np.testing.assert_array_equal(out[:a], base[:a])
    np.testing.assert_array_equal(out[a:b], -base[a:b])
    np.testing.assert_array_equal(out[b:], base[b:])
    doc.undo()
    np.testing.assert_array_equal(doc.read(0, doc.frames), base)


def test_progress_is_monotonic_and_ends_at_one():
    seen: list[float] = []
    run("normalize", None, sine(300, 1.0, 0.2, channels=2), progress=seen.append)
    assert seen[-1] == pytest.approx(1.0) and all(b >= a - 1e-9 for a, b in zip(seen, seen[1:]))


def test_render_preview_bypass_and_window():
    arr = sine(440, 5.0, 0.4)
    clip = clip_of(arr)
    prev = fx.render_preview(fx.get("amplify"), {"gain": 6.0, "prevent_clipping": False}, clip, 0, len(arr), seconds=1.0)
    assert len(prev) == SR and float(np.abs(prev).max()) == pytest.approx(0.4 * 1.9953, rel=1e-3)
    byp = fx.render_preview(fx.get("amplify"), None, clip, 0, len(arr), seconds=1.0, bypass=True)
    np.testing.assert_array_equal(byp, arr[:SR])


def test_render_preview_starts_where_you_are_listening():
    ramp = np.linspace(0.0, 1.0, 10 * SR, dtype=np.float32)[:, None]
    clip = clip_of(ramp)
    amp = fx.get("amplify")
    vals = {"gain": -6.0, "prevent_clipping": False}
    prev = fx.render_preview(amp, vals, clip, 0, clip.frames, seconds=2.0, start=4 * SR)
    np.testing.assert_allclose(prev, ramp[4 * SR: 6 * SR] * 10 ** (-6 / 20), atol=1e-6)
    byp = fx.render_preview(amp, vals, clip, 0, clip.frames, seconds=2.0, start=4 * SR, bypass=True)
    np.testing.assert_array_equal(byp, ramp[4 * SR: 6 * SR])               # Bypass is the very same stretch
    late = fx.render_preview(amp, vals, clip, 0, clip.frames, seconds=2.0, start=9 * SR, bypass=True)
    np.testing.assert_array_equal(late, ramp[8 * SR:])                      # near the end: a whole window still
    outside = fx.render_preview(amp, vals, clip, 2 * SR, 5 * SR, seconds=2.0, start=8 * SR, bypass=True)
    np.testing.assert_array_equal(outside, ramp[2 * SR: 4 * SR])            # not in the selection: from its start
    # 30 s asked for, 13 s left: from the cursor to the end; 1 s left: early enough to last 10 s
    assert fx.preview_range(25 * SR, SR, 30.0, 12 * SR) == (12 * SR, 13 * SR)
    assert fx.preview_range(25 * SR, SR, 30.0, 24 * SR) == (15 * SR, 10 * SR)
    assert fx.preview_range(3 * SR, SR, 30.0, 2 * SR) == (0, 3 * SR)        # shorter than that: all of it


def test_a_preview_from_the_middle_fades_as_the_whole_selection_will():
    arr = np.ones((10_000, 1), np.float32)
    clip = clip_of(arr)
    whole = fx.run_effect(fx.get("fade"), {"shape": "linear"}, clip, 0, 10_000)
    part = fx.run_effect(fx.get("fade"), {"shape": "linear"}, clip, 0, 10_000, window=1_000, offset=6_000)
    assert part.frames == 1_000
    np.testing.assert_allclose(part.read(0, 1000), whole.read(6_000, 7_000), atol=1e-6)


def test_a_preview_from_the_middle_of_one_channel():
    left, right = sine(300, 4.0, 0.4)[:, 0], sine(500, 4.0, 0.3)[:, 0]
    arr = np.stack([left, right], axis=1)
    out = fx.render_preview(fx.get("invert"), None, clip_of(arr), 0, len(arr), seconds=1.0, start=2 * SR,
                            channels=[1])
    np.testing.assert_array_equal(out[:, 0], left[2 * SR: 3 * SR])
    np.testing.assert_array_equal(out[:, 1], -right[2 * SR: 3 * SR])


# ------------------------------------------------------------------ noise reduction beyond a steady hiss
from tonewright.core.effects import denoise  # noqa: E402


def _coloured_noise(seconds: float, exponent: float, seed: int = 4, level: float = 0.05) -> np.ndarray:
    """Noise whose power falls as 1/f**exponent (2: the rumble of traffic, wind or air conditioning), with a
    microphone's 40 Hz low cut."""
    n = int(seconds * SR)
    spec = np.fft.rfft(np.random.default_rng(seed).standard_normal(n))
    f = np.fft.rfftfreq(n, 1 / SR)
    spec[1:] /= f[1:] ** (exponent / 2)
    spec[0] = 0
    spec /= np.sqrt(1 + (40.0 / np.maximum(f, 1e-3)) ** 4)
    y = np.fft.irfft(spec, n)
    return (level * y / y.std()).astype(np.float32)


def test_the_fast_noise_floor_matches_the_full_one():
    x = _coloured_noise(10.0, 1)
    power = (np.abs(dsp.stft(x)) ** 2).astype(np.float32)
    full = dsp.floor_from_power(power)
    fast = dsp.floor_from_power(power, neighbour=dsp.neighbour_floor_fast)
    assert np.abs(10 * np.log10(fast[2:] / full[2:])).max() < 1.5


def test_sliding_extremes_and_percentile_match_a_plain_loop():
    rng = np.random.default_rng(1)
    a = rng.standard_normal((57, 3)).astype(np.float32)
    for w in (1, 3, 7, 21, 101):
        h = (w | 1) // 2
        want_min = np.stack([a[max(0, i - h): i + h + 1].min(axis=0) for i in range(len(a))])
        np.testing.assert_array_equal(denoise.sliding_min(a, w), want_min)
        np.testing.assert_array_equal(denoise.sliding_max(a, w), -denoise.sliding_min(-a, w))
    p = denoise.sliding_percentile(a, 9, 50.0)
    assert p.shape == a.shape
    np.testing.assert_allclose(p[20], np.median(a[16:25], axis=0))


def _notes(seconds: float, seed: int = 2) -> tuple[np.ndarray, np.ndarray]:
    """A melody: harmonic notes with vibrato, 0.5 to 3 s each, short gaps between. Returns it and where notes sound."""
    rng = np.random.default_rng(seed)
    n = int(seconds * SR)
    out, on, t = np.zeros(n), np.zeros(n, bool), 0
    while t < n:
        dur = min(int(rng.uniform(0.5, 3.0) * SR), n - t)
        f0 = rng.choice([196.0, 247.0, 294.0, 392.0])
        tt = np.arange(dur) / SR
        ph = 2 * np.pi * np.cumsum(f0 * (1 + 0.006 * np.sin(2 * np.pi * 5.5 * tt))) / SR
        env = np.minimum(1, tt / 0.03) * np.minimum(1, (tt[-1] - tt + 1e-9) / 0.08)
        out[t:t + dur] = 0.25 * env * sum(np.sin(k * ph) / k for k in range(1, 12))
        on[t:t + dur] = env > 0.5
        t += dur + int(rng.uniform(0.1, 0.5) * SR)
    return out.astype(np.float32), on


def test_changing_noise_is_followed_and_the_notes_kept():
    """An aircraft passing over: noise swelling by 20 dB and fading again, under a melody."""
    music, on = _notes(30.0)
    swell = 10 ** ((-36 + 20 * np.sin(np.linspace(0, np.pi, len(music)))) / 20)
    noisy = (music + _coloured_noise(30.0, 1, level=1.0) * swell).astype(np.float32)[:, None]
    adaptive = run("noise_reduction", {"profile": "adaptive", "reduction": 15.0}, noisy)[:, 0]
    steady = run("noise_reduction", {"profile": "auto", "reduction": 15.0}, noisy)[:, 0]
    gaps = ~on
    assert db_rms(adaptive[gaps]) < db_rms(noisy[gaps, 0]) - 8               # measured afresh: the swell goes too
    assert db_rms(adaptive[gaps]) < db_rms(steady[gaps]) - 5
    assert db_rms(adaptive[on] - music[on]) < db_rms(noisy[on, 0] - music[on]) - 5     # cleaner under the notes
    assert db_rms(adaptive[on]) == pytest.approx(db_rms(music[on]), abs=1.0)            # and the notes as loud


def db_rms(x: np.ndarray) -> float:
    return 10 * np.log10(float(np.mean(np.asarray(x, np.float64) ** 2)) + 1e-20)


def _band_db(x: np.ndarray, lo: float, hi: float) -> float:
    spec = np.fft.rfft(np.asarray(x, np.float64))
    f = np.fft.rfftfreq(len(x), 1 / SR)
    return 10 * np.log10(float(np.sum(np.abs(spec[(f >= lo) & (f < hi)]) ** 2)) + 1e-20)


def _lowpassed(seconds: float, seed: int, cutoff: float = 150.0) -> np.ndarray:
    n = int(seconds * SR)
    spec = np.fft.rfft(np.random.default_rng(seed).standard_normal(n))
    f = np.fft.rfftfreq(n, 1 / SR)
    return np.fft.irfft(spec / (1 + (f / cutoff) ** 4), n)


def test_wind_in_two_microphones_is_taken_down_and_the_music_kept():
    music, _ = _notes(20.0)
    gusts = np.convolve(np.repeat(np.random.default_rng(5).uniform(0.2, 1.6, 21), SR)[:len(music)],
                        np.ones(4410) / 4410, mode="same")
    wl, wr = (_lowpassed(20.0, s) * gusts * 1.5 for s in (6, 7))
    windy = np.stack([music + wl, music + wr], axis=1).astype(np.float32)
    out = run("noise_reduction", {"profile": "adaptive", "reduction": 6.0, "wind": 70.0}, windy)
    assert _band_db(out[:, 0] - music, 20, 300) < _band_db(wl, 20, 300) - 10
    assert _band_db(out[:, 0], 300, 4000) == pytest.approx(_band_db(music, 300, 4000), abs=0.3)
    calm = np.stack([music, 0.9 * music], axis=1).astype(np.float32)        # no wind: nothing to take
    out = run("noise_reduction", {"profile": "adaptive", "reduction": 3.0, "wind": 100.0}, calm)
    assert db_rms(out - calm) < db_rms(calm) - 40


def test_sudden_noises_are_turned_down_and_a_steady_beat_is_not():
    rng = np.random.default_rng(9)
    n = 20 * SR
    t = np.arange(n) / SR
    syllables = np.convolve((np.sin(2 * np.pi * 4 * t) > 0).astype(float), np.ones(441) / 441, mode="same")
    voice = 0.2 * syllables * sum(np.sin(2 * np.pi * k * 140 * t) / k for k in range(1, 20))
    drums = np.zeros(n)
    for k in range(10 * SR, n - SR, SR // 2):                               # a kick every half second
        m = int(0.12 * SR)
        drums[k:k + m] += 0.6 * np.sin(2 * np.pi * 60 * np.arange(m) / SR) * np.exp(-np.arange(m) / (0.04 * SR))
    coughs, where = np.zeros(n), np.zeros(n, bool)
    for at in (3.0, 8.3, 15.7):
        i, m = int(at * SR), int(0.3 * SR)
        coughs[i:i + m] = rng.standard_normal(m) * 1.2 * np.exp(-np.arange(m) / (0.1 * SR))
        where[i:i + m] = True
    signal = voice + drums
    arr = (signal + coughs).astype(np.float32)[:, None]
    out = run("noise_reduction", {"profile": "adaptive", "reduction": 3.0, "events": 70.0}, arr)[:, 0]
    assert db_rms(out[where]) < db_rms(arr[where, 0]) - 6
    assert db_rms(out[~where] - signal[~where]) < db_rms(signal[~where]) - 20             # the rest is untouched
    beat = (drums != 0) & ~where
    assert db_rms(out[beat]) == pytest.approx(db_rms(signal[beat]), abs=0.5)


def test_noise_reduction_with_everything_on_keeps_length_and_stays_finite():
    rng = np.random.default_rng(11)
    for frames in (1000, int(0.3 * SR), int(7.3 * SR)):
        arr = (rng.standard_normal((frames, 2)) * 0.1).astype(np.float32)
        arr[frames // 2, 0] = np.nan
        out = run("noise_reduction", {"profile": "adaptive", "wind": 50.0, "events": 50.0}, arr)
        assert out.shape == arr.shape and np.isfinite(out).all()


def test_noise_reduction_presets_are_valid_settings():
    effect = fx.get("noise_reduction")
    assert {"Conference hall", "Outdoors: wind, tent, marquee", "Traffic, aircraft, helicopters"} <= set(effect.presets)
    for name, data in effect.presets.items():
        assert effect.clean({**effect.defaults(), **data}) == {**effect.defaults(), **data}, name
