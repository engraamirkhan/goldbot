"""geo-v1 train/serve parity of the exit templates (architecture risk 4 "Train/serve vector parity"; signed card
amendment "Template table with trail at the template's own m·ATR"). The labeller (research/geo_labels.py, inside
spec_sha) and the engine's tighten-only mover (research/geo_templates.py, read by engine/geo_serve.py) must replay
the same template bar for bar, or the model learns one exit and the engine runs another."""
from __future__ import annotations

import math

import pytest

from goldbot.research import geo_labels as GL
from goldbot.research import geo_templates as GT


@pytest.mark.parametrize("index", range(1, len(GT.TEMPLATES)))
def test_serving_template_is_the_labellers_template_in_its_own_r(index: int) -> None:
    """In R of the template's own stop: the labeller's target, break-even and trail (d0 units / its stop in d0)
    equal the mover's target_r, BE_AT_R and trail_r, for every template, the 1.5 ATR trail (G6) included."""
    serve = GT.TEMPLATES[index]
    label = GL.dense_template(GL.TEMPLATES[index], 0.8, 2.0)
    assert label is not None and label.stop_k is not None
    s = float(label.stop_k)
    assert serve.stop_atr == GL.TEMPLATES[index].stop_atr
    assert math.isclose(float(serve.target_r or 0.0), float(label.target_k or 0.0) / s)
    if label.trail_k is not None:
        assert serve.mover == "trail" and serve.trail_r is not None
        assert math.isclose(serve.trail_r, float(label.trail_k) / s)
    else:
        assert serve.trail_r is None
    if label.be_at_r is not None:
        assert serve.mover == "be" and math.isclose(GT.BE_AT_R, float(label.be_at_r) / s)


def test_the_g6_trail_sits_one_and_a_half_atr_behind_the_best_excursion() -> None:
    """G6 (1.5 ATR stop, ATR trail): after a +3 R best excursion its stop in force is +2 R (3 - 1 own R), i.e.
    1.5 ATR behind, never 1 ATR (which would be 3 - 2/3 R)."""
    assert math.isclose(GT.stop_level_r(GT.TEMPLATES[6], 3.0), 2.0)
