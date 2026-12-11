import re
from pathlib import Path


def test_readme_links_are_absolute():
    """PyPI renders README.md as the project page, where relative links and images break."""
    text = (Path(__file__).parent.parent / "README.md").read_text()
    relative = re.findall(r"\]\(((?!https?:|#|mailto:)[^)\s]+)\)", text)
    relative += re.findall(r"""(?:src|srcset|href)=["']((?!https?:|#)[^"']+)""", text)
    assert not relative, f"README links PyPI cannot follow: {relative}"
