from pathlib import Path

from applywell.graphs.application import PREPARATION

README = Path(__file__).parents[2] / "README.md"


def test_the_readme_shows_the_graph_as_it_is() -> None:
    drawn = PREPARATION.get_graph().draw_mermaid().strip()

    assert f"```mermaid\n{drawn}\n```" in README.read_text(encoding="utf-8")
