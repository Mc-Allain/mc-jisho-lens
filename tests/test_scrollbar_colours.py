"""Every scrollbar's track has the colour of the area it sits in, in every window (the
track is transparent; areas that set their own background give their scrollbar it too)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from app_harness import AppHarness  # noqa: E402
from scroll_audit import all_windows, audit  # noqa: E402
from test_translation_core import KEY_FREE, FakeDeepL  # noqa: E402
from test_translation_records import edit_tl, settle  # noqa: E402

from jisho_lens.ui.scrollbars import CSS, QSS  # noqa: E402


def test_every_scrollbar_matches_its_area(tmp_path):
    with AppHarness(tmp_path, key=KEY_FREE, deepl=FakeDeepL(english="Let's stop by!")) as h:
        h.lens.settings.translation.show_japanese = True
        h.capture("c1", "ルルカ", ["村長の家に寄るそ。"])
        settle(h)
        h.edit(["村長の家に寄るぞ。"])
        settle(h)
        edit_tl(h, "Let's drop by!")
        results = all_windows(h)
    names = {name.split(":")[0] for name, _c, _t in results}
    assert {"text window", "Settings", "History", "Manage OCR data",
            "Manage translation data", "Edit answers", "Edit translations"} <= names
    bad = [r for r in results if r[1] != r[2]]
    assert bad == [], bad


def test_merge_review_pack_list(tmp_path):
    from test_merge_versions import many, review

    d = review(many(tmp_path, 6))
    try:
        results = audit(d, "Merge review")
        assert any("QScrollArea" in name for name, _c, _t in results)
        assert [r for r in results if r[1] != r[2]] == []
    finally:
        d.close()


def test_the_page_and_qt_use_a_transparent_track():
    assert "background: transparent" in QSS and "background: transparent" in CSS
