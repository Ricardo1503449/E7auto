"""Shared crystal identity and dimension-specific network text dispatch."""
import hashlib
import json

import cv2
import numpy as np
import pytest

from e7auto.bootstrap import create_network_service
from e7auto.configuration.loader import load_config
from e7auto.core.types import Rect, Size
from e7auto.resources.templates import TemplateRepository
from e7auto.vision.frames import CoordinateTransform, FrameView
from e7auto.vision.matching import TemplateMatcher
from tests.helpers.paths import ROOT


@pytest.fixture(scope="module")
def network_resources():
    config = load_config(ROOT / "config/internal.yaml")
    metadata = json.loads((ROOT / "tests/fixtures/common/network_samples.json").read_text(encoding="utf-8"))
    samples = {}
    for name, source in metadata["samples"].items():
        data = (ROOT / "tests/fixtures/common" / source["file"]).read_bytes()
        assert hashlib.sha256(data).hexdigest() == source["sha256"]
        samples[name] = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    return config, TemplateRepository(config), samples


@pytest.mark.parametrize("feature", ["shop", "penguin", "chaos"])
@pytest.mark.parametrize("size", [(2322, 1306), (1536, 864), (1152, 648)])
def test_shared_service_real_roi_and_original_text_results(network_resources, monkeypatch, feature, size):
    config, repository, samples = network_resources
    service = create_network_service(config, repository, feature)
    assert config.network.loading.color == .90 and config.network.loading.structure == .60
    scaled_strategy = "locate_all" if feature == "chaos" else "match"
    assert service.detector.scaled_text_search == scaled_strategy
    expected_strategy = "match" if size == (2322, 1306) else scaled_strategy
    calls = []
    for method in ("match", "locate_all"):
        original = getattr(service.detector.matcher, method)
        def record(*args, _original=original, _method=method, **kwargs):
            calls.append((_method, args[1]))
            return _original(*args, **kwargs)
        monkeypatch.setattr(service.detector.matcher, method, record)
    reference = TemplateMatcher(repository)
    transform = CoordinateTransform(Size(2322, 1306), Size(*size))
    expected_signals = {"loading": (True, False, False), "retry": (False, True, True),
                        "clear": (False, False, False)}
    for name, pixels in samples.items():
        # Embed the unmodified ROI in a full client before making synthetic scales.
        # Recognition keeps full-client geometry, including for the child view.
        full = np.zeros((1306, 2322, 3), np.uint8)
        full[533:880, 900:1440] = pixels
        if size != (2322, 1306):
            full = cv2.resize(full, size, interpolation=cv2.INTER_AREA)
        view = FrameView(full, transform).crop(Rect(900, 533, 540, 347))
        calls.clear()
        blockers = service.observe(view, include_retry=False)
        blocker_calls = calls.copy()
        text_calls = [(method, key) for method, key in blocker_calls
                      if key in {"network_connection_abnormal", "network_retry"}]
        assert text_calls == [(expected_strategy, "network_connection_abnormal")]
        if name == "clear":
            assert [key for _, key in blocker_calls] == [*config.network.loading.templates, "network_connection_abnormal"]
        calls.clear()
        observed = service.observe(view)
        assert calls == [*blocker_calls, (expected_strategy, "network_retry")]
        assert (blockers.loading, blockers.error, blockers.retry) == (observed.loading, observed.error, None)
        assert (observed.loading is not None, observed.error is not None,
                observed.retry is not None) == expected_signals[name]
        if observed.loading is not None:
            assert observed.loading.object_id == "network_loading"
        for key, roi, actual in (
            ("network_connection_abnormal", Rect(900, 545, 540, 105), observed.error),
            ("network_retry", Rect(1060, 760, 300, 120), observed.retry),
        ):
            if expected_strategy == "locate_all":
                found = reference.locate_all(view, key, view.region(roi, clip=True), .90, .80, limit=1)
                old = found[0] if found else None
            else:
                old = reference.match(view, key, roi, .90, structure_threshold=.80)
            assert (actual is None) == (old is None)
            if old is not None:
                assert actual.bounds == old.bounds
                assert actual.confidence == pytest.approx(old.confidence)
                assert actual.anchor == old.anchor


@pytest.mark.parametrize("size", [(2322, 1306), (1536, 864), (2322, 1200)])
def test_chaos_text_dispatch_uses_complete_client_transform(network_resources, monkeypatch, size):
    config, repository, samples = network_resources
    detector = create_network_service(config, repository, "chaos").detector
    calls = []
    for method in ("match", "locate_all"):
        original = getattr(detector.matcher, method)
        def record(*args, _original=original, _method=method, **kwargs):
            calls.append((_method, args[1]))
            return _original(*args, **kwargs)
        monkeypatch.setattr(detector.matcher, method, record)
    reference = TemplateMatcher(repository)
    transform = CoordinateTransform(config.baseline_client_size, Size(*size))
    strategy = "match" if transform.is_identity else "locate_all"
    for name in ("retry", "clear"):
        full = np.zeros((1306, 2322, 3), np.uint8)
        full[533:880, 900:1440] = samples[name]
        if not transform.is_identity:
            full = cv2.resize(full, size, interpolation=cv2.INTER_AREA)
        view = FrameView(full, transform).crop(Rect(900, 533, 540, 347))
        assert view.transform.actual == Size(*size)
        assert (view.shape[1], view.shape[0]) != size
        for target in (config.network.error, config.network.retry):
            key, = target.templates
            actual = detector._text(view, target)
            if transform.is_identity:
                expected = reference.match(view, key, target.region, .90, structure_threshold=.80)
            else:
                hits = reference.locate_all(view, key, view.region(target.region, clip=True),
                                            .90, .80, limit=1)
                expected = hits[0] if hits else None
            assert actual == expected
            assert (actual is not None) == (name == "retry")
    assert calls == [(strategy, key) for _ in range(2) for key in
                     ("network_connection_abnormal", "network_retry")]


@pytest.mark.parametrize("size", [(2322, 1306), (1152, 648)])
def test_crystal_observation_is_equal_for_cold_and_warm_cache(network_resources, size):
    config, repository, samples = network_resources
    service = create_network_service(config, repository, 'shop')
    full = np.zeros((1306, 2322, 3), np.uint8)
    full[533:880, 900:1440] = samples['loading']
    if size != (2322, 1306):
        full = cv2.resize(full, size, interpolation=cv2.INTER_AREA)
    view = FrameView(full, CoordinateTransform(Size(2322, 1306), Size(*size))).crop(Rect(900, 533, 540, 347))
    cold = service.observe(view)
    warm = service.observe(view)
    service.detector.matcher.cache.clear()
    cleared = service.observe(view)
    assert cold.loading is not None
    assert cold == warm == cleared


def test_crystal_batch_preserves_the_first_passing_later_phase(network_resources):
    config, repository, samples = network_resources
    full = np.zeros((1306, 2322, 3), np.uint8)
    full[533:880, 900:1440] = samples["loading"]
    size = Size(1536, 864)
    frame = FrameView(
        cv2.resize(full, (size.width, size.height), interpolation=cv2.INTER_AREA),
        CoordinateTransform(config.baseline_client_size, size),
    ).crop(Rect(900, 533, 540, 347))
    target = config.network.loading
    key = target.templates[2]
    # The first phase on this real sample scores 0.639 for structure. A tighter
    # test-only gate makes a later phase decisive even within the same window.
    reference = TemplateMatcher(repository)
    expected = reference.match(frame, key, target.region, target.color, structure_threshold=0.65)
    assert expected is not None and expected.candidate_id[-2:] != (0, 0)
    matcher = create_network_service(config, repository, "blacksmith").detector.matcher
    assert matcher.match(frame, key, target.region, target.color, structure_threshold=0.65) == expected
