from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
DOCUMENT_CONTROLLER = "if(typeof document!=='undefined') {"


def test_served_renderer_is_the_verified_preview_core() -> None:
    preview_source = (ROOT / "docs/dashboard/synthetic.js").read_text(encoding="utf-8")
    verified_core, separator, _ = preview_source.partition(DOCUMENT_CONTROLLER)
    assert separator

    served_source = (
        ROOT / "deploy/synthetic_research/verified_renderer.js"
    ).read_text(encoding="utf-8")
    assert served_source == verified_core


def test_served_page_exposes_optional_research_evidence_sections() -> None:
    page = (ROOT / "deploy/synthetic_research/index.html").read_text(encoding="utf-8")
    for section_id in (
        "regime-research",
        "holdout-research",
        "ranking-readiness",
    ):
        assert page.count(f'id="{section_id}"') == 1
