"""Load the canonical English work instructions independently of the source language."""
from pathlib import Path

PROMPTS_DIR = Path(__file__).resolve().parent


def load_prompt(category: str, name: str, lang: str = "en") -> str:
    """The optional legacy locale is accepted for existing integrations."""
    path = Path(PROMPTS_DIR) / category / f"{name}.txt"
    if not path.is_file():
        raise FileNotFoundError(f"Prompt not found: {category}/{name}")
    return path.read_text(encoding="utf-8").strip()


def load_prompt_with_fallback(category: str, name: str, lang: str = "en", fallback_lang: str = "en") -> str:
    """Compatibility entry point for callers built against the locale-based loader."""
    return load_prompt(category, name)


def format_prompt(template: str, **kwargs) -> str:
    return template.format(**kwargs)
